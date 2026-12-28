"""Deterministic provider frames only. No captured Q8 body is available."""
import json
import os
import time
from types import SimpleNamespace
from pathlib import Path

import pytest
import win32crypt
from workspace_ai import diagnostics as diag, reliability as rules
from workspace_ai.adapters import Request, execute, arguments
from workspace_ai.context import relevant
from workspace_ai.control import Task
from test_reliability import runtime, Replay, task


def request(provider="agy",key="planning"):
    return Request(project="p",run="unit",provider=provider,task=key,model="v.1")


def frames(provider,body):
    if provider=="claude":
        return [{"type":"assistant","message":{"model":"v.1","content":[{"type":"text","text":"interim"}]}},
                {"type":"result","subtype":"success","result":body}]
    if provider=="codex":
        return [{"type":"thread.started","thread_id":"unit"},
                {"type":"item.completed","item":{"type":"agent_message","text":"interim"}},
                {"type":"item.completed","item":{"type":"agent_message","text":body}},
                {"type":"turn.completed","usage":{"input_tokens":50,"cached_input_tokens":20}}]
    return [{"event":"result","result":{"status":"SUCCESS","response":body}}]


def replay(provider,events):
    trace={}
    def send(argv,raw,emit):
        for item in events:
            emit(json.dumps(item).encode())
        return 0
    result=execute(request(provider),"controlled",transport=send,raw_response=True,trace=trace)
    return result,trace


def plan():
    return dict(tasks=[task("left").model_dump(), task("right").model_dump(),
                       task("combine","synthesizer",needs=["left","right"]).model_dump()])


@pytest.mark.parametrize("provider",["codex","claude","agy"])
def test_native(provider,tmp_path):
    payload=plan()
    for value in ({"deliverable":"A meaningful observation"},payload):
        body=json.dumps(value)
        result,trace=replay(provider,frames(provider,body))
        assert result.status=="returned" and diag.parse(result.summary)==value
        assert trace["content"]==body and trace["native"][-1]["sha256"]
    tasks,_=rules.validate(runtime(tmp_path),task("planning","planner"),{},result.summary,set())
    assert [t.model_dump() for t in tasks]==payload["tasks"]
    args=arguments(request(provider))
    if provider=="codex":
        assert Path(args[args.index("--output-schema")+1]).is_file() and args[-1]=="-"
    if provider=="agy":
        assert json.loads(args[args.index("--json-schema")+1])["required"]==["tasks"]
    for bad,code in [([{}],"invalid_native_envelope"),([], "truncated_response"),
                     (frames(provider,""),"missing_content")]:
        result,trace=replay(provider,bad)
        assert result.status=="failed" and trace["fault"].info["code"]==code


def test_claude_structured_and_cache():
    result,_=replay("claude",[dict(type="result",result="",structured_output=plan())])
    assert diag.parse(result.summary)==plan()
    assert diag.tokens("claude",dict(input_tokens=2,cache_creation_input_tokens=3979,
                       cache_read_input_tokens=649))["input_total"]==4630
    assert diag.tokens("claude",dict(input_tokens=2))["input_total"] is None
    assert diag.tokens("codex",dict(input_tokens=50,cached_input_tokens=20))["uncached"]==30
    assert diag.tokens("agy",dict(input_tokens=50))["input_total"] is None


@pytest.mark.parametrize("bad,code,path",[
    ({"id":"a"},"missing_required_field","$.tasks[0].role"),
    (dict(task().model_dump(),needs="x"),"incorrect_field_type","$.tasks[0].needs"),
    (dict(task().model_dump(),complexity=8),"unsupported_field_value","$.tasks[0].complexity"),
    (dict(task().model_dump(),needs=["missing"]),"invalid_task_dependency","$.tasks[0].needs[0]"),
    (dict(task().model_dump(),id="planning"),"invalid_task_identity","$.tasks[0].id"),
    (dict(task().model_dump(),needs=["alpha"]),"cyclic_dependency","$.tasks[0].needs"),
    (dict(task().model_dump(),role="planner"),"semantic_task_mismatch","$.tasks[0]")])
def test_specific(bad,code,path):
    with pytest.raises(diag.Fault) as error:
        rules.validate_plan({"tasks":[bad]})
    assert error.value.info["code"]==code and error.value.info["path"]==path


def test_single_fence_and_negatives(tmp_path):
    raw='\ufeff```json\n'+json.dumps(plan())+'\n```'
    assert diag.parse(raw)==plan()
    for bad in ("prefix "+raw,raw+"\n{}",'{"id":1,"id":2}','[NaN]','[1e999]',"{}{}"):
        with pytest.raises(diag.Fault):
            diag.parse(bad)
    rt=runtime(tmp_path)
    with pytest.raises(diag.Fault,match="invalid_task_identity"):
        rules.validate(rt,task(),{},'{"task":"other","deliverable":"A long observation"}',set())
    item,_=rules.validate(rt,task(),{},'{"deliverable":"A long observation"}',set())
    assert item.task=="alpha"


def test_encrypted_failure_and_retry(tmp_path):
    p=Replay(tmp_path,{"planning":[{"tasks":[dict(task().model_dump(),needs=42,objective="Jane Doe test@example.invalid")]},plan()]})
    # Secrets are rejected at the boundary. Test masked storage separately.
    p.replies["planning"][0]["tasks"][0]["objective"]="Jane Doe"
    rt=runtime(tmp_path,policy=p)
    result=rt.checked(request(),task("planning","planner"),{})
    assert result.validated and len(json.loads(result.summary))==3
    feedback=p.calls[1]["correction"]["defect"]
    assert "$.tasks[0].needs" in feedback and "expected array, received int" in feedback
    event=next(x["data"] for x in rt.store.events("unit") if x["event"]=="failure")
    file=tmp_path/"response-diagnostics"/(event["diagnostic_ref"]+".dpapi")
    data=json.loads(win32crypt.CryptUnprotectData(file.read_bytes(),None,None,None,1)[1])
    assert data["native"] and data["prompt_sha256"] and data["contract"]==diag.VERSION
    assert data["diagnostic"]["code"]=="incorrect_field_type"
    assert "Jane" not in str(data) and "Jane" not in feedback
    assert "example" not in diag.sanitize('{"secret":"test@example.com", "key":"sk-example"}')
    os.utime(file,(time.time()-diag.MAX_AGE-10,)*2)
    diag.purge(file.parent)
    assert not file.exists()


def test_local_defect_never_retries(tmp_path,monkeypatch):
    p=Replay(tmp_path,{"planning":[plan()]})
    rt=runtime(tmp_path,policy=p)
    def broken(*args):
        raise TypeError("sensitive test data")
    monkeypatch.setattr(rules,"validate",broken)
    with pytest.raises(rules.Invalid,match="validator_implementation_error"):
        rt.checked(request(),task("planning","planner"),{})
    assert len(p.calls)==1 and "sensitive test data" not in str(rt.store.events("unit"))


def test_case_filter():
    def hit(**fields):
        values=dict(knowledge_type="finding",scope="project",content="Q7 ledger trial",entities=[],
                    task="alpha",status="verified",source="run/old/task/alpha")
        values.update(fields)
        return relevant(SimpleNamespace(**values),"Q8 ledger","planning","new",None,{"old":"rejected"})
    assert not hit()
    assert not hit(source="file")
    assert not hit(source="file",content="Q8 ledger",status="claim")
    assert not hit(source="file",content="Q8 ledger",knowledge_type="diagnostic")
    assert hit(source="file",content="Q8 ledger",scope="domain")
    assert not hit(source="file",content="unrelated travel")


@pytest.mark.parametrize("provider",["claude","codex","agy"])
def test_full_planning_boundary(provider,tmp_path):
    from workspace_ai.graph import Candidate
    class Policy(Replay):
        def candidates(self,m):
            return [Candidate(provider=provider,model="v.1",available=True,capacity=2,
                              capabilities=["general","receipt-audit","dispatch-audit","reconciliation"])]
        def transport(self,req,*args):
            def send(argv,raw,emit):
                self.calls.append(json.loads(raw))
                for f in frames(provider,self.replies[req.task].pop(0)):
                    emit(json.dumps(f).encode())
                return 0
            return send
    body=plan()
    for t,cap,objective in zip(body["tasks"],["receipt-audit","dispatch-audit","reconciliation"],
                               ["Check unique receipt events","Inspect dispatch status","Compare both ledger totals"]):
        t.update(capability=cap,objective=objective,require_evidence=True,require_memory=bool(t["needs"]))
    policy=Policy(tmp_path,{"planning":['{"tasks":',json.dumps(body)]})
    rt=runtime(tmp_path,policy=policy)
    rt.m=rt.m.model_copy(update={"role_instructions":{"planner":["Interpret qualification objective."]}})
    assert rt.plan(rt.m,{})==body["tasks"]
    assert len(policy.calls)==2
    assert "invalid_json" in policy.calls[-1]["correction"]["defect"]
    record=next(e["data"] for e in rt.store.events("unit") if e["event"]=="failure")
    assert record["diagnostic"]["stage"]=="json"
    assert (tmp_path/"response-diagnostics"/(record["diagnostic_ref"]+".dpapi")).exists()


def test_native_error_no_retry(tmp_path):
    class Broken(Replay):
        def transport(self,*args):
            def send(argv,raw,emit):
                self.calls.append(raw)
                emit(b'{"event":"result","result":{"status":"SUCCESS"}}')
                return 0
            return send
    p=Broken(tmp_path,{})
    rt=runtime(tmp_path,policy=p)
    with pytest.raises(rules.Invalid,match="missing_content"):
        rt.checked(request(),task("planning","planner"),{})
    assert len(p.calls)==1
    assert len(list((tmp_path/"response-diagnostics").glob("*.dpapi")))==1


def test_storage_rotation(tmp_path,monkeypatch):
    monkeypatch.setattr(diag,"MAX_FILES",2)
    for _ in range(3):
        diag.save(tmp_path,{},dict(content="untrusted"),{})
    records=list((tmp_path/"response-diagnostics").glob("*.dpapi"))
    assert len(records)==2 and sum(x.stat().st_size for x in records)<=diag.MAX_BYTES


def test_missing_content_and_identity(tmp_path):
    p=Replay(tmp_path,{"alpha":[{},dict(deliverable="Observation complete")]})
    rt=runtime(tmp_path,policy=p)
    assert rt.worker(request(key="alpha"),task(),{}).validated
    assert "missing_deliverable" in p.calls[1]["correction"]["defect"]
    assert "$.deliverable" in p.calls[1]["correction"]["defect"]


def test_planner_context_rejected_history(tmp_path):
    from workspace_ai.memory import Memory
    from workspace_ai.context import MemoryItem
    from datetime import datetime, timezone
    p=Replay(tmp_path,{})
    p.scopes=lambda m:{"project"}
    rt=runtime(tmp_path,policy=p)
    item=MemoryItem(scope="project",project="p",domain="unit",task_type="general",
                    knowledge_type="observation",source="run/q7/task/beta",author="fixture",
                    created=datetime.now(timezone.utc),confidence=.6,status="claim",validity="active",
                    content="Q7 ledger unrelated")
    with rt.store.ledger.transaction() as db:
        db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)",("q7","p",rt.m.model_dump_json(),"rejected",0,"null"))
    rt.memory=Memory(rt.m,{"project"},lambda *args:[item.model_dump_json()])
    prompt=json.loads(rt.prompt(task("planning","planner"),{}))
    assert prompt["untrusted_evidence"]==[]
    assert rt.memory.search("Q7")[0]["content"]==item.content


def test_plain_token_counts_mean_the_same_for_every_provider():
    claude=dict(input_tokens=100,cache_creation_input_tokens=400,cache_read_input_tokens=9000,output_tokens=50)
    assert diag.plain_count("claude",claude)==dict(read=500,written=50,reused=9000)
    codex=dict(input_tokens=5000,cached_input_tokens=4000,output_tokens=70)
    assert diag.plain_count("codex",codex)==dict(read=1000,written=70,reused=4000)
    # Antigravity reports cached text beside its input instead of inside it.
    agy=dict(input_tokens=600,output_tokens=80,cache_read_tokens=3000,total_tokens=680)
    assert diag.plain_count("agy",agy)==dict(read=600,written=80,reused=3000)
    for provider in ("claude","codex","agy"):
        assert diag.plain_count(provider,None) is None
        assert diag.plain_count(provider,dict(output_tokens=5)) is None
    assert diag.plain_count("agy",dict(input_tokens=True,output_tokens=5)) is None
