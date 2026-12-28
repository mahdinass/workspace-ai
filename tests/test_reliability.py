"""Offline Q7 regression suite. No CLI process or network call."""
import json
import time
from pathlib import Path
import pytest
from test_controller import config, Fixture, wait
from workspace_ai import reliability as rules
from workspace_ai.control import Controller, Store, Runtime, Stop, Task, Request, Limits, Governor
from workspace_ai.adapters import execute

Q7=json.loads(Path(__file__).with_name("q7_sanitized.json").read_text())


def runtime(path,m=None,policy=None):
    rt=Runtime(Store(path),policy or Fixture(path),"unit",m or config(),Stop())
    Governor(rt.store.ledger,rt.policy.limits)
    return rt


def task(key="alpha",role="worker",**kw):
    return Task(id=key,role=role,objective="Check fixture",capability="general",**kw)


@pytest.mark.parametrize("key,role",[("alpha","checker"),("merge","integrator"),("verification","verifier")])
def test_replay_and_isolation(tmp_path,key,role):
    rt=runtime(tmp_path)
    rt.m=rt.m.model_copy(update={"constraints":["Planning only: return exactly three tasks as a bare JSON array.",
        "All roles: no tools.","Merge: combine findings. Reviewer: inspect evidence."],
        "objectives":rt.m.objectives.model_copy(update={"problem_definition":"Fixture. Generate a nonempty three-task plan. No research."})})
    t=task(key,role)
    text=rt.prompt(t,{})
    assert "three tasks" not in text and "three-task" not in text and "no tools" in text
    assert ("inspect evidence" in text)==(key=="verification")
    assert ("combine findings" in text)==(key=="merge")
    assert "three tasks" in rt.prompt(task("planning","planner"),{})
    with pytest.raises(rules.Invalid,match="Unexpected task array"):
        rules.validate(rt,t,{},json.dumps(Q7[key]["response"]),set())


class Replay(Fixture):
    def __init__(self,tmp,replies):
        super().__init__(tmp)
        self.replies=replies
        self.calls=[]

    def transport(self,req,m,cancel,timeout,session):
        assert session is None
        def send(argv,raw,emit):
            prompt=json.loads(raw)
            self.calls.append(prompt)
            answer=self.replies[req.task].pop(0)
            emit(json.dumps(dict(type="result",session_id="isolated",result=json.dumps(answer),
                                 usage={"input_tokens":10,"output_tokens":4})).encode())
            return 0
        return send


def test_correction_and_wait(tmp_path):
    key="criterion-0"
    (tmp_path/"witness").write_bytes(b"test")
    policy=Replay(tmp_path,{key:[Q7["alpha"]["response"],dict(task=key,deliverable="Witness available")]})
    ctl=Controller(Store(tmp_path),policy)
    rid=ctl.begin(config())
    assert wait(ctl,rid)[2]["stage"]=="plan"
    with ctl.store.ledger.transaction() as db:
        db.execute("UPDATE runs SET started=started-3600")
        db.execute("UPDATE journal SET ts=ts-3600 WHERE event='timing'")
    ctl.control(rid,"approve")
    assert wait(ctl,rid)[2]["stage"]=="accept"
    assert "task array" in policy.calls[1]["correction"]["defect"]
    report=ctl.store.report(rid)
    assert report["performance"]["corrections"]==1 and report["performance"]["first_call_passes"]==0
    assert report["history"]["approval_wait"][0]["seconds"]>=3600
    assert report["history"]["transport"][0]["confirmed"] is None
    assert report["history"]["context"][0]["estimated_input_tokens"]>0
    assert report["history"]["validation"][1]["reported_tokens"]["output_tokens"]==4
    ctl.control(rid,"approve")
    assert wait(ctl,rid)[1]=="accepted"


def test_dependency_stagnation(tmp_path):
    tasks=[task().model_dump(),task("merge","integrator",needs=["alpha"]).model_dump(),
           task("independent").model_dump()]
    policy=Replay(tmp_path,{"planning":[tasks],"alpha":[Q7["alpha"]["response"]]*3,
                        "independent":[dict(task="independent",deliverable="Found the witness")]})
    policy.limits=Limits(free_ram_mib=0,concurrency=1,task_runs=4,retries=3)
    m=config()
    m=m.model_copy(update={"execution":m.execution.model_copy(update={"task_runs":4,"retries":3}),
        "objectives":m.objectives.model_copy(update={"acceptance_criteria":["proof","more"]})})
    ctl=Controller(Store(tmp_path),policy)
    rid=ctl.begin(m)
    assert wait(ctl,rid)[2]["stage"]=="plan"
    ctl.control(rid,"approve")
    assert wait(ctl,rid)[1]=="blocked"
    assert [p["assignment"]["id"] for p in policy.calls]==["planning","alpha","alpha","independent"]
    assert ctl.store.report(rid)["history"]["dependency_block"][0]["blocked"]=={"merge":["alpha"]}
    with ctl.store.ledger.transaction() as db:
        assert not db.execute("SELECT * FROM metrics WHERE outcome IS NOT NULL").fetchall()


def test_reviewer_and_integrity(tmp_path):
    rt=runtime(tmp_path)
    path=tmp_path/"ref.md"
    path.write_bytes(b"control")
    inputs={"a":dict(status="returned",validated=True,request=dict(task="a",run="unit",project="p"),
                    summary="Observed fragment",hashes=rules.digests(rt,["ref.md"]))}
    t=task("merge","integrator",needs=["a"])
    for data in (dict(task="merge",deliverable="Unlinked claim"),
                 dict(task="merge",deliverable="Observed fragment",links={"a":"Observed fragment"}),
                 dict(task="merge",deliverable="Combined findings",links={"a":"invented observation"}),
                 dict(task="other",deliverable="Combined findings",links={"a":"Observed fragment"})):
        with pytest.raises(ValueError):
            rules.validate(rt,t,inputs,json.dumps(data),set())
    with pytest.raises(ValueError):
        rules.validate(rt,task("verification","verifier"),inputs,
                       json.dumps(dict(task="verification",assessments={})),set())
    path.write_bytes(b"altered")
    with pytest.raises(rules.Invalid):
        rules.dependencies(rt,inputs)


def test_review_resolves_only_explicit_checks(tmp_path):
    rt=runtime(tmp_path)
    inputs={"left":dict(summary="Shared finding, left count 17"),
            "right":dict(summary="Shared finding, right count 25"),
            "combined":dict(summary="Both bins total 42")}
    checks=[dict(excerpt="Shared finding",handoff="left",evaluation="The left source lacks a row ID"),
            dict(excerpt="right count 25",evaluation="The right count agrees with the rows"),
            dict(excerpt="Both bins total 42",evaluation="The sum agrees but inherits the missing ID")]
    def validate():
        raw=dict(assessments={"proof":dict(verdict="insufficient",reason="One ID cannot be verified",
                                          checks=checks)})
        return rules.validate(rt,task("verification","verifier"),inputs,json.dumps(raw),set())[0]
    judgment=validate().assessments["proof"]
    assert judgment.verdict=="insufficient" and set(judgment.links)==set(inputs)
    assert judgment.links["left"]=="Shared finding"
    checks[0].pop("handoff")
    with pytest.raises(rules.ReviewReferenceError,match="unique") as err:
        validate()
    assert err.value.code=="ambiguous_review_quote"
    checks[0].update(handoff="left",excerpt="right count 25")
    with pytest.raises(rules.ReviewReferenceError) as err:
        validate()
    assert err.value.code=="wrong_review_source"
    checks[0].update(excerpt="digest from provenance")
    with pytest.raises(rules.ReviewReferenceError) as err:
        validate()
    assert err.value.code=="absent_review_quote"
    assert "digest from provenance" not in str(err.value)
    assert err.value.criterion_index==0 and err.value.path.endswith("checks[0]")
    checks[0].update(excerpt="left count 17")
    checks.append(checks[0])
    with pytest.raises(rules.ReviewReferenceError,match="Duplicate") as err:
        validate()
    assert err.value.code=="duplicate_review_source" and err.value.path.endswith("checks[3]")


@pytest.mark.parametrize("bad",[
    {"excerpt":"absent witness","evaluation":"No matching rows"},
    {"excerpt":"witness","evaluation":"The witness agrees"},
    {"excerpt":"witness report","evaluation":"witness report"},
    {"excerpt":"witness report","evaluation":"ok"},
    {"excerpt":"witness report"},
])
def test_reviewer_requires_grounded_evaluation(tmp_path,bad):
    rt=runtime(tmp_path)
    inputs={"a":dict(summary="The witness report")}
    raw=dict(assessments={"proof":dict(verdict="supported",reason="The row counts match",checks=[bad])})
    with pytest.raises(ValueError):
        rules.validate(rt,task("verification","verifier"),inputs,json.dumps(raw),set())


def test_passage_selection_is_source_bound(tmp_path):
    rt=runtime(tmp_path)
    rt.passage_attempt=1
    inputs={"a":dict(summary="First observation. Second observation."),
            "b":dict(summary="An independent comparison.")}
    checks={k:dict(passage=ref,evaluation="Both rows were included exactly once in the sum")
            for k,ref in [("a","h1p2"),("b","h2p1")]}
    def submit():
        return rules.validate(rt,task("verification","verifier"),inputs,json.dumps(
            dict(assessments={"proof":dict(verdict="contradicted",reason="The proposed sum is off",checks=checks)})),set())[0]
    result=submit().assessments["proof"]
    assert result.links=={"a":"Second observation.","b":"An independent comparison."}
    assert result.verdict=="contradicted"
    checks["a"]["passage"]="h2p1"
    with pytest.raises(rules.Invalid,match="outside"):
        submit()
    checks["a"].update(passage="h1p1",evaluation="looks correct")
    with pytest.raises(ValueError):
        submit()


def test_reserve(tmp_path):
    s=Store(tmp_path)
    with s.ledger.transaction() as db:
        for key in ("old","new"):
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)",(key,"p",config().model_dump_json(),"created",time.time(),"null"))
    s.event("old","owner_rejection",dict(unused_reserved=4))
    with pytest.raises(BlockingIOError):
        s.charge("new","t","agy",Limits(project_runs=4))


def test_approval_clock(monkeypatch):
    now=[10.]
    monkeypatch.setattr(time,"monotonic",lambda:now[0])
    stop=Stop()
    with stop.interval(True):
        now[0]+=100
        assert stop.elapsed()==0
        with stop.interval(False):
            now[0]+=3
            assert stop.elapsed()==3
    assert stop.elapsed()==3 and stop.waited==100


def test_provider_signals():
    events=[]
    def stream(argv,data,emit):
        emit(b'{"type":"tool_use"}')
        emit(b'{"type":"result","result":"claim","permission_denials":[{"input":"hidden"}]}')
        return 0
    req=Request(project="p",task="t",run="unit",provider="claude",model="requested")
    assert execute(req,"fixture",transport=stream,progress=events.append).actual_model is None
    assert "native_denial_reported" in events and "native_tool_event" in events and "hidden" not in str(events)


def test_mandatory_context(tmp_path):
    rt=runtime(tmp_path)
    rt.policy.limits=Limits(role_context_chars={"worker":100})
    with pytest.raises(rules.Invalid,match="mandatory"):
        rt.prompt(task(),{})
    with pytest.raises(PermissionError):
        rules.guard('password=synthetic')


def test_cross_provider_memory(tmp_path):
    import os
    import uuid
    from workspace_ai.memory import Memory, local
    from workspace_ai.graph import Candidate
    banks={}
    prefix="offline-"+uuid.uuid4().hex+"-"
    def driver(op,bank,text):
        if os.getenv("WORKSPACE_MEMORY_REHEARSAL")=="1":
            return local(op,prefix+bank,text,rehearsal=True)
        if op=="retain":
            banks[bank]=[text]
            return "receipt"
        return banks.get(bank,[])

    class Team(Replay):
        def candidates(self,m):
            return [Candidate(provider=p,model="v.1",available=True,capacity=2,capabilities=["general"])
                    for p in ("claude","agy")]
        def scopes(self,m):
            return {"project"}

    m=config()
    m=m.model_copy(update={"classification":m.classification.model_copy(update={
        "sensitivity":"internal","agent_access":"reviewed"})})
    (tmp_path/"ref.md").write_text("railway observation")
    policy=Team(tmp_path,{"alpha":[dict(task="alpha",deliverable="Railway observation recorded",
        memory=dict(scope="project",knowledge_type="observation",content="Railway checkpoint cobalt",
                    references=["ref.md"],confidence=.75))],
        "merge":[dict(lookup="Railway checkpoint cobalt"),
                 dict(task="merge",deliverable="Railway link matches cobalt checkpoint",
                      links={"alpha":"Railway observation"},sources=["run/unit/task/alpha"])]})
    rt=runtime(tmp_path,m,policy)
    rt.memory=Memory(m,{"project"},driver)
    a=Request(project="p",run="unit",task="alpha",provider="claude",model="v.1")
    result=rt.worker(a,task(),{})
    b=a.model_copy(update={"task":"merge","provider":"agy"})
    merged=rt.worker(b,task("merge","integrator",needs=["alpha"],require_memory=True),{"alpha":result.model_dump()})
    assert merged.validated and merged.sources==["run/unit/task/alpha"]
    row=policy.calls[-1]["untrusted_tool_response"][0]
    assert row["status"]=="claim" and row["author"]=="claude/worker" and "cobalt" in row["content"]


@pytest.mark.parametrize("case",["contradicted","invalid","missing"])
def test_review_cannot_approve(tmp_path,case):
    class ReviewTeam(Replay):
        def checks(self,m):
            return {}
        def candidates(self,m):
            return [super().candidates(m)[0].model_copy(update={"capabilities":["general","verification"]})]
    review=dict(task="verification",assessments={"proof":dict(verdict="contradicted",
                reason="Witness disagrees with claim",checks=[dict(
                    excerpt="witness claim",evaluation="The file reports a different result")])})
    if case=="invalid":
        review=Q7["verification"]["response"]
    if case=="missing":
        review["assessments"]={}
    team=ReviewTeam(tmp_path,{"criterion-0":[dict(task="criterion-0",deliverable="A witness claim")],
                             "verification":[review,review]})
    team.limits=Limits(iterations=1)
    ctl=Controller(Store(tmp_path),team)
    rid=ctl.begin(config())
    assert wait(ctl,rid)[2]["stage"]=="plan"
    ctl.control(rid,"approve")
    assert wait(ctl,rid)[1] in ("blocked","unverified")
    assert ctl.store.report(rid)["criteria"]["proof"]!="passed"


def test_sensitive_context_no_dispatch(tmp_path):
    team=Replay(tmp_path,{})
    rt=runtime(tmp_path,policy=team)
    with pytest.raises(PermissionError):
        rt.prompt(task(),{},facts="api_key=synthetic")
    assert team.calls==[]


def test_tamper_before_acceptance(tmp_path):
    (tmp_path/"ref.md").write_text("first")
    (tmp_path/"witness").write_bytes(b"test")
    policy=Replay(tmp_path,{"criterion-0":[dict(task="criterion-0",deliverable="Witness and reference",
                                                 evidence=["ref.md"])]})
    ctl=Controller(Store(tmp_path),policy)
    rid=ctl.begin(config())
    assert wait(ctl,rid)[2]["stage"]=="plan"
    ctl.control(rid,"approve")
    assert wait(ctl,rid)[2]["stage"]=="accept"
    (tmp_path/"ref.md").write_text("changed")
    ctl.control(rid,"approve")
    assert wait(ctl,rid)[1]=="blocked"
    with ctl.store.ledger.transaction() as db:
        assert not db.execute("SELECT * FROM metrics WHERE outcome='passed'").fetchall()


def test_no_repeat_after_checkpoint(tmp_path):
    policy=Replay(tmp_path,{"alpha":[dict(task="alpha",deliverable="A witness claim")]})
    rt=runtime(tmp_path,policy=policy)
    req=Request(project="p",run="unit",task="alpha",provider="agy",model="v.1")
    assert rt.worker(req,task(),{}).validated
    restored=runtime(tmp_path,policy=policy)
    with pytest.raises(BlockingIOError,match="Duplicate"):
        restored.worker(req,task(),{})
    assert len(policy.calls)==1


def test_unexpected_native_execution(tmp_path):
    class Native(Fixture):
        def transport(self,*args):
            def send(argv,raw,emit):
                emit(b'{"type":"item.completed","item":{"type":"command_execution","status":"completed"}}')
                pytest.fail("Must stop")
            return send
    rt=runtime(tmp_path,policy=Native(tmp_path))
    req=Request(project="p",run="unit",task="alpha",provider="agy",model="v.1")
    with pytest.raises(PermissionError):
        rt.worker(req,task(),{})
    assert rt.stop.cancel.is_set()


def test_fail_closed_evidence_contract(tmp_path):
    rt=runtime(tmp_path)
    a=task("alpha","researcher",require_memory=True,required_terms=["rail"])
    for bad in (dict(task="alpha",deliverable="Rail line exists",sources=["invented"]),
                dict(task="alpha",deliverable="Unexpected delivery",sources=["known"]),
                dict(task="alpha",deliverable="Plan: rail task",sources=["known"])):
        with pytest.raises(rules.Invalid):
            rules.validate(rt,a,{},json.dumps(bad),{"known"})
    with pytest.raises(ValueError):
        rules.validate_plan([task("a",needs=["b"]).model_dump(),task("b",needs=["a"]).model_dump()])
