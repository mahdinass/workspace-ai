import json,os,threading,time,uuid
import pytest
from datetime import datetime,timezone
from workspace_ai.adapters import Request,arguments,eligible
from workspace_ai.control import OperatorPolicy,Store,Controller,Runtime,Stop
from workspace_ai.providers import frame
from workspace_ai.graph import Task,Candidate
from workspace_ai.memory import Memory,local
from workspace_ai.context import MemoryItem
from test_controller import Fixture,config,wait


@pytest.mark.parametrize("mode",["MANUAL","GUIDED","AUTONOMOUS","HIGH_AUTONOMY"])
def test_release(mode):
    m=config(mode)
    m=m.model_copy(update={"classification":m.classification.model_copy(update={"sensitivity":"internal","agent_access":"reviewed"}),
        "resources":m.resources.model_copy(update={"models":["example"]}),
        "capabilities":m.capabilities.model_copy(update={"agents":["codex"]})})
    candidate=Candidate(model="example",provider="codex",capacity=1,available=True,capabilities=["general"])
    policy=OperatorPolicy(m,[candidate],time.time()+60,lambda req:{},{})
    req=Request(project="p",task="t",run="unit",provider="codex",model="example")
    def give(request=req,manifest=m):
        return policy.transport(request,manifest,threading.Event(),10,None)
    with pytest.raises(PermissionError):
        give()
    policy.released=frozenset({("codex","example")})
    if mode=="MANUAL":
        with pytest.raises(PermissionError):
            give()
        return
    for _ in range(2):
        assert give().authorize(req,None)
    with pytest.raises(PermissionError):
        give(req.model_copy(update={"project":"other"}))
    with pytest.raises(PermissionError):
        give(req,m.model_copy(update={"constraints":["changed"]}))
    issued=give()
    policy.expires=0
    assert not issued.authorize(req,None)


def test_contracts():
    for model in ("claude-fable-5","fast","gpt-fast","auto","priority"):
        assert not eligible(model)
    for p in ("agy","codex","claude"):
        req=Request(project="p",task="t",run="unit",provider=p,model="example")
        opts,_=frame(p,arguments(req),b"x",None)
        if p=="codex":
            assert all(x in opts for x in ['windows.sandbox="mxc"','default_permissions="workonly"','fast_mode','ultrafast_mode','shell_tool'])
        if p=="claude":
            assert "--restricted" in opts and "--safe-mode" in opts and opts[opts.index("--tools")+1]==""
        if p=="agy":
            assert "--sandbox" in opts and "--no-server" in opts
            deny=json.loads(opts[opts.index("--settings")+1])["permissions"]["deny"]
            assert all(x+"(*)" in deny for x in ("read_file","write_file","command","mcp","unsandboxed"))


def test_parallel_handoff(tmp_path,monkeypatch):
    # Both workers must reach the barrier. Low-memory serialization is tested in test_tiered_routing.
    monkeypatch.setattr("workspace_ai.control.free_mib",lambda:8192)
    barrier=threading.Barrier(2,timeout=4)
    records=[]
    class Team(Fixture):
        def candidates(self,m):
            return [Candidate(provider=p,model="unit",available=True,capacity=2,capabilities=[p,"general"] if p=="claude" else [p])
                    for p in ("claude","codex","agy")]
        def transport(self,req,*rest):
            def send(argv,raw,emit):
                payload=json.loads(raw)
                records.append((req.task,req.provider))
                if req.task=="planning":
                    text=json.dumps([dict(id=p,role="worker",capability=p,objective="fixture",
                                needs=["claude","codex"] if p=="agy" else []) for p in ("claude","codex","agy")])
                elif req.task=="agy":
                    assert payload["handoff"]=={"claude":"branch A","codex":"branch B"}
                    assert payload["handoff_provenance"]["codex"]["evidence"]==["ref.md"]
                    text=json.dumps(dict(task=req.task,deliverable="Merged both branches",links=payload["handoff"]))
                else:
                    barrier.wait()
                    text=json.dumps(dict(task=req.task,deliverable="branch A" if req.provider=="claude" else "branch B",evidence=["ref.md"]))
                if req.provider=="codex":
                    emit(json.dumps(dict(type="item.completed",item=dict(type="agent_message",text=text))).encode())
                    emit(b'{"type":"turn.completed"}')
                else:
                    emit(json.dumps(dict(type="result",result=text)).encode())
                return 0
            return send
    m=config()
    m=m.model_copy(update={"objectives":m.objectives.model_copy(update={"problem_definition":"a"*501})})
    (tmp_path/"ref.md").write_bytes(b"reference")
    (tmp_path/"witness").write_bytes(b"test")
    ctl=Controller(Store(tmp_path),Team(tmp_path))
    rid=ctl.begin(m)
    assert wait(ctl,rid)[2]["stage"]=="plan"
    ctl.control(rid,"approve")
    assert wait(ctl,rid)[2]["stage"]=="accept"
    assert len(records)==4 and records[-1]==("agy","agy")


def test_targeted_memory(tmp_path):
    prefix="offline-"+uuid.uuid4().hex+"-"
    data={}
    def driver(op,bank,text):
        if os.getenv("WORKSPACE_MEMORY_REHEARSAL")=="1":
            return local(op,prefix+bank,text,rehearsal=True)
        if op=="retain":
            data.setdefault(bank,[]).append(text)
            return "ref"
        return data.get(bank,[])
    m=config()
    m=m.model_copy(update={"memory":m.memory.model_copy(update={"domain_scope":True,"retrieval_budget":3})})
    scopes={"project","domain"}
    for scope,status,kind in [("project","claim","decision"),("project","observed","finding"),("domain","verified","convention")]:
        record=MemoryItem(scope=scope,project="p",domain="unit",task_type="test",knowledge_type=kind,
              source="fixture/"+kind,author="fixture",created=datetime.now(timezone.utc),confidence=.8,
              status=status,validity="active",content="Railway observations "+kind)
        Memory(m,scopes,driver).retain(record,approved=True,promotion=scope=="domain")
    rows=Memory(m,scopes,driver).search("Railway observations")
    assert {x["source"] for x in rows}=={"fixture/decision","fixture/finding","fixture/convention"}
    assert all(x["scope"]=="project" for x in Memory(m,{"project"},driver).search("Railway observations"))
    assert not Memory(m,set(),driver).search("Railway observations")
    def other(project,domain):
        identity=m.project.model_copy(update={"id":project,"domain":domain})
        client=Memory(m.model_copy(update={"project":identity}),scopes,driver)
        return {row["scope"] for row in client.search("Railway observations")}
    assert other("different","unit")=={"domain"}
    assert other("different","other")==set()


def test_shared(tmp_path):
    from workspace_ai.broker import shared_text
    from workspace_ai.authority import Resource
    import hashlib
    f=tmp_path/"read.md"
    f.write_bytes(b"approved")
    ref=Resource(path="read.md",sha256=hashlib.sha256(b"approved").hexdigest())
    assert shared_text(tmp_path,ref)=="approved"
    f.write_bytes(b"changed")
    with pytest.raises(PermissionError):
        shared_text(tmp_path,ref)
    with pytest.raises(ValueError):
        shared_text(tmp_path,ref.model_copy(update={"path":"../other.md"}))


def test_context_and_quota(tmp_path):
    m=config()
    rt=Runtime(Store(tmp_path),Fixture(tmp_path),"r",m,Stop())
    task=Task(id="test",objective="scope",role="worker",capability="general")
    base=Candidate(model="a",provider="codex",available=True,capacity=1,capabilities=["general"],remaining=0)
    ok=base.model_copy(update={"model":"b","remaining":4})
    assert rt.choose(task,[base,ok])==ok
    assert rt.choose(task,[ok,ok.model_copy(update={"model":"c","context_chars":5000})]).model=="c"
    prompt=rt.prompt(task,{"dep":dict(summary="summary",evidence=["file"],private_history="not injected")})
    assert "not injected" not in prompt and "file" in prompt and len(prompt)<m.execution.context_chars
    with pytest.raises(ValueError):
        rt.prompt(task,{"dep":dict(summary="x"*m.execution.context_chars)})
