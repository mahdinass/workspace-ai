"""Production controller regressions with isolated fixture storage."""
import json
import pytest
from test_controller import Fixture, config, wait
from test_reliability import runtime, task
from workspace_ai.control import Controller, Store
from workspace_ai import reliability


class Failure(Fixture):
    def transport(self, *args):
        def send(argv, raw, emit):
            if self.mode == "timeout":
                raise TimeoutError
            if self.mode == "quota":
                emit(b'{"type":"error","error":"quota exhausted"}')
            elif self.mode == "usage":
                emit(b'{"type":"result","usage":[],"result":"{\\"deliverable\\":\\"Finished fixture\\"}"}')
            else:
                emit(b'{"type":"result","stop_reason":"length","result":"partial"}')
            return 0
        return send


@pytest.mark.parametrize("mode", ["timeout","quota","usage","length"])
def test_terminal_accounting(tmp_path, mode):
    policy = Failure(tmp_path)
    policy.mode = mode
    ctl = Controller(Store(tmp_path), policy)
    rid = ctl.begin(config())
    wait(ctl,rid)
    ctl.control(rid,"approve")
    assert wait(ctl,rid)[1] in ("blocked","cancelled")
    assert len(ctl.store.usage(rid)) == 1
    assert len(ctl.store.ledger.pending()) == (1 if mode=="timeout" else 0)
    assert not any(e["event"]=="result" for e in ctl.store.events(rid))


def test_decoded_guard(tmp_path):
    raw = r'{"deliverable":"pass\u0077ord=synthetic"}'
    with pytest.raises(PermissionError):
        reliability.validate(runtime(tmp_path), task(), {}, raw, set())


def test_native_workflow(tmp_path, monkeypatch):
    import os
    import uuid
    native=os.getenv("WORKSPACE_MEMORY_REHEARSAL")=="1"
    if not native:
        # The offline two-party barrier requires room to dispatch both workers.
        monkeypatch.setattr("workspace_ai.control.free_mib",lambda:8192)
    exercise_workflow(tmp_path,monkeypatch,native,
                      "offline-"+uuid.uuid4().hex+"-")


def exercise_workflow(tmp_path, monkeypatch, native, prefix, register=None):
    import hashlib
    import threading
    from workspace_ai import control
    from workspace_ai.graph import Candidate
    from workspace_ai.memory import Memory, local

    banks = {}
    def storage(op, bank, text):
        if native:
            return local(op,prefix+bank,text,rehearsal=True)
        if op == "retain":
            banks.setdefault(bank, []).append(text)
            return "fixture-receipt"
        return banks.get(bank, [])

    monkeypatch.setattr(control, "Memory", lambda m, scopes: Memory(m, scopes, storage))
    barrier = threading.Barrier(2, timeout=90 if native else 3)
    source = b"red=17 blue=25"
    expected = hashlib.sha256(source).hexdigest()
    plan = [
        dict(id=color, role="collector", objective="Read "+color, capability=color)
        for color in ("red","blue")
    ] + [dict(id="merge",role="synthesizer",objective="Sum red and blue",
              needs=["red","blue"],capability="combine",require_memory=True,
              require_verified_inputs=True)]
    prompts = []

    class Team(Fixture):
        def scopes(self,m):
            return {"project"}

        def checks(self,m):
            return {"counts file":{"counts.txt":expected}}

        def candidates(self,m):
            return [Candidate(provider=p,model="v.1",available=True,capacity=2,capabilities=c)
                    for p,c in [("claude",["general","verification"]),("codex",["red","combine"]),
                                ("agy",["blue"])]]

        def transport(self,req,*args):
            def send(argv,raw,emit):
                data=json.loads(raw)
                prompts.append(data)
                if req.task=="planning":
                    answer={"tasks":plan}
                elif req.task in ("red","blue"):
                    barrier.wait()
                    answer=dict(deliverable={"red":"Red count 17","blue":"Blue count 25"}[req.task],
                                evidence=["counts.txt"])
                    if req.task=="red":
                        answer.update(artifacts=["counts.txt"],memory=dict(scope="project",
                            knowledge_type="observation",content="Red count 17",
                            references=["counts.txt"],confidence=.8))
                elif req.task=="merge":
                    answer=dict(deliverable="Red and blue total 43")
                    if "correction" in data:
                        record,=data["untrusted_evidence"]
                        assert record["source"]==f"run/{req.run}/task/red"
                        assert record["references"]==[dict(path="counts.txt",sha256=expected)]
                        answer=dict(deliverable="Red and blue total 42",links=data["handoff"],
                                    sources=[record["source"]])
                else:
                    assert data["handoff"]["merge"]=="Red and blue total "+str(17+25)
                    assert {r["task"] for r in data["required_handoffs"]}=={"red","blue","merge"}
                    answer=dict(assessments={
                        "counts file":dict(verdict="supported",reason="Host rehash matches the file used by both collectors",
                            checks=[dict(excerpt="Red count 17",evaluation="Red matches the supplied red entry"),
                                    dict(excerpt="Blue count 25",evaluation="Blue matches the supplied blue entry")]),
                        "sum":dict(verdict="supported",reason="17 plus 25 equals 42",
                            checks=[dict(excerpt="Red and blue total 42",evaluation="The merged total includes both colors exactly once")])})
                def event(**kw):
                    emit(json.dumps(kw).encode())
                if req.provider=="claude":
                    event(type="result",subtype="success",structured_output=answer)
                elif req.provider=="codex":
                    event(type="item.completed",item=dict(type="agent_message",text=json.dumps(answer)))
                    event(type="turn.completed",usage={"input_tokens":72})
                else:
                    event(event="result",result=dict(status="SUCCESS",response=json.dumps(answer)))
                return 0
            return send

    m=config()
    m=m.model_copy(update={"classification":m.classification.model_copy(update={
        "sensitivity":"internal","agent_access":"reviewed"}),
        "objectives":m.objectives.model_copy(update={"problem_definition":"Count red and blue",
                                                    "acceptance_criteria":["counts file","sum"]})})
    project=register(m) if register else tmp_path
    (project/"counts.txt").write_bytes(source)
    policy=Team(project)
    ctl=Controller(Store(tmp_path),policy)
    rid=ctl.begin(m)
    for stage in ("plan","judgment","accept"):
        assert (wait(ctl,rid,180 if native else 5)[2] or {}).get("stage")==stage, ctl.store.report(rid)["history"].get("failure")
        ctl=Controller(Store(tmp_path),policy)
        ctl.control(rid,"approve")
    assert wait(ctl,rid,180 if native else 5)[1]=="accepted"
    report=Store(tmp_path).report(rid)
    assert len(report["usage"])==6 and not ctl.store.ledger.pending()
    assert report["criteria"]=={"sum":"passed","counts file":"passed"}
    review_result=json.loads(report["history"]["result"][-1]["summary"])["assessments"]
    assert set(review_result["counts file"]["links"])=={"red","blue"}
    assert review_result["sum"]["links"]=={"merge":"Red and blue total 42"}
    assert prompts[4]["untrusted_evidence"][0]["content"]=="Red count 17"
    assert [row["status"] for row in report["history"]["retained"]]==["claim","verified"]
    assert report["artifacts"][0]["sha256"]==expected
    review=prompts[-1]
    assert review["role"]=="reviewer"
    assert review["controller_checks"]["sha256_matches"]=={"counts file":{"counts.txt":expected}}
    assert review["controller_checks"]["citations"]=={"merge":[f"run/{rid}/task/red"]}
    assert all("controller_checks" not in prompt for prompt in prompts[:-1])
    if native:
        hits=Memory(m,{"project"},storage).search("Red count")
        assert {row["status"] for row in hits}=={"verified","claim"}
        print("Native workflow",rid,"six calls, accepted, persisted both records")
    return rid


@pytest.mark.parametrize("fault", ["ticket","checks","pending","disconnected"])
def test_stale_checkpoint(tmp_path,fault):
    policy=Fixture(tmp_path)
    ctl=Controller(Store(tmp_path),policy)
    rid=ctl.begin(config())
    _,_,stage=wait(ctl,rid)
    if fault=="disconnected":
        ctl.store.status(rid,"running")
        with pytest.raises(PermissionError):
            ctl.control(rid,"resume")
        ctl.control(rid,"cancel")
        assert ctl.store.run(rid)[1]=="cancelled"
    else:
        if fault=="ticket":
            ctl.store.status(rid,"waiting",dict(stage,ticket="other"))
        elif fault=="checks":
            policy.checks=lambda m: {}
        else:
            ctl.store.ledger.claim("uncertain","p",rid)
        ctl.control(rid,"approve")
        assert wait(ctl,rid)[1]=="blocked"
    assert not ctl.store.usage(rid)


def test_persistence_failure_after_call(tmp_path,monkeypatch):
    ctl=Controller(Store(tmp_path),Fixture(tmp_path))
    rid=ctl.begin(config())
    wait(ctl,rid)
    def fail(*args):
        raise OSError("receipt unavailable")
    monkeypatch.setattr(ctl.store,"account",fail)
    ctl.control(rid,"approve")
    assert wait(ctl,rid)[1]=="blocked"
    assert len(ctl.store.usage(rid))==len(ctl.store.ledger.pending())==1
    with pytest.raises(PermissionError):
        ctl.begin(config())


def test_memory_interruption(tmp_path,monkeypatch):
    from workspace_ai import control
    from workspace_ai.memory import Memory
    def offline(*args):
        raise TimeoutError
    monkeypatch.setattr(control,"Memory",lambda m, scopes: Memory(m,scopes,offline))
    policy=Fixture(tmp_path)
    policy.scopes=lambda m: {"project"}
    ctl=Controller(Store(tmp_path),policy)
    rid=ctl.begin(config())
    wait(ctl,rid)
    ctl.control(rid,"approve")
    assert wait(ctl,rid)[1]=="blocked"
    assert not ctl.store.usage(rid) and not ctl.store.ledger.pending()


def test_manual_step_still_requires_consent(tmp_path):
    from test_steps import prepare, issue
    from workspace_ai import steps
    from workspace_ai.control import OperatorPolicy
    import time
    ctl,rid=prepare(tmp_path,mode="MANUAL")
    ctl.control(rid,"approve")
    m,_,stage=wait(ctl,rid)
    assert stage["stage"]=="wave"
    policy=ctl.policy
    policy.confirmed_routes=policy.released
    policy.released=frozenset()
    calls=[]
    def deny(req):
        calls.append(req.task)
        return {}
    manual=OperatorPolicy(m,[],time.time()+120,deny,{})
    manual.candidates=policy.candidates
    policy.transport=manual.transport
    steps.start(ctl,issue(ctl,rid))
    assert wait(ctl,rid)[1]=="cancelled"
    assert calls==["first"] and len(ctl.store.usage(rid))==1
    assert not ctl.store.ledger.pending()


def test_model_change(tmp_path):
    class Changed(Fixture):
        def transport(self,*args):
            def send(argv,raw,emit):
                emit(json.dumps(dict(type="result",model="other",
                     result=json.dumps(dict(deliverable="Witness present")))).encode())
                return 0
            return send
    ctl=Controller(Store(tmp_path),Changed(tmp_path))
    rid=ctl.begin(config("AUTONOMOUS"))
    assert wait(ctl,rid)[1]=="cancelled"
    assert not ctl.store.ledger.pending()
    assert ctl.store.report(rid)["history"]["transport"][0]["errors"]==["model_mismatch"]


@pytest.mark.parametrize("emergency",[False,True])
def test_pause_resume_cancel(tmp_path,emergency):
    import threading
    from fastapi.testclient import TestClient
    from workspace_ai.console import application, PORT
    started=threading.Event()
    class Slow(Fixture):
        def transport(self,req,m,cancel,*args):
            def send(argv,raw,emit):
                started.set()
                if cancel.wait(3):
                    raise InterruptedError
                raise TimeoutError
            return send
    ctl=Controller(Store(tmp_path),Slow(tmp_path))
    rid=ctl.begin(config("AUTONOMOUS"))
    assert started.wait(3)
    with TestClient(application("local",ctl),base_url=f"http://127.0.0.1:{PORT}") as client:
        client.headers["authorization"]="Bearer local"
        for action,status in (("pause","paused"),("resume","running"),("cancel","cancelled")):
            command=dict(op="control",run=rid,action=action)
            if emergency and action=="cancel":
                command=dict(op="emergency")
            assert client.post("/command",json=command).status_code==200
            if emergency and action=="cancel":
                wait(ctl,rid)
            snapshot=client.get("/operations",params=dict(rid=rid)).json()
            assert snapshot["status"]==status
            assert snapshot["attached"] or status=="cancelled"
    assert wait(ctl,rid)[1]=="cancelled"
    assert len(ctl.store.usage(rid))==1 and len(ctl.store.ledger.pending())==1


def test_diagnostic_vocabulary():
    from workspace_ai.diagnostics import sanitize
    sample=sanitize('{"role":"collector","verdict":"contradicted","reason":"private detail"}')
    assert "collector" in sample and "contradicted" in sample and "private" not in sample


def test_reviewer_forces_recalculation(tmp_path):
    from test_reliability import Replay
    from workspace_ai.graph import Candidate
    class Review(Replay):
        def checks(self,m):
            return {}
        def candidates(self,m):
            return [Candidate(provider="agy",model="v.1",available=True,capacity=2,
                              capabilities=["general","verification"])]
    def review(n):
        return dict(assessments={"proof":dict(
            verdict="supported" if n==17+25 else "contradicted",
            reason="Independent addition gives 42", checks=[dict(excerpt=f"Total is {n}",
            evaluation="Addition matches" if n==42 else "The sum is one too high")])})
    policy=Review(tmp_path,{
        "criterion-0":[dict(deliverable="Total is 43"),dict(deliverable="Total is 42")],
        "verification":[review(43),review(42)],
        "planning":[{"tasks":[dict(id="criterion-0",role="worker",objective="Add 17 and 25",capability="general")]}]})
    m=config()
    m=m.model_copy(update={"objectives":m.objectives.model_copy(update={"problem_definition":"Add 17 and 25"})})
    ctl=Controller(Store(tmp_path),policy)
    rid=ctl.begin(m)
    for stage in ("plan","plan","judgment","accept"):
        assert (wait(ctl,rid)[2] or {}).get("stage")==stage
        ctl.control(rid,"approve")
    assert wait(ctl,rid)[1]=="accepted"
    assert policy.calls[2]["untrusted_history"]["review"]=={"proof":"Independent addition gives 42"}
    assert [call["handoff"] for call in policy.calls if call["role"]=="reviewer"]==[
        {"criterion-0":"Total is 43"},{"criterion-0":"Total is 42"}]
    assert len(ctl.store.usage(rid))==5 and not ctl.store.ledger.pending()


def test_changed_step_checks(tmp_path):
    from test_steps import prepare, issue
    ctl,rid=prepare(tmp_path)
    ctl.policy.checks=lambda m: {}
    with pytest.raises(PermissionError):
        issue(ctl,rid)
    assert len(ctl.store.usage(rid))==1


@pytest.mark.parametrize("path",["missing.md","secrets/fixture.txt"])
def test_bad_artifact_stops_worker(tmp_path,path):
    from test_reliability import Replay
    policy=Replay(tmp_path,{"criterion-0":[dict(deliverable="Report ready",artifacts=[path])]})
    ctl=Controller(Store(tmp_path),policy)
    rid=ctl.begin(config("AUTONOMOUS"))
    assert wait(ctl,rid)[1] in ("blocked","cancelled")
    assert len(policy.calls)==1 and not ctl.store.ledger.pending()
    assert not ctl.store.report(rid)["artifacts"]


def test_memory_reference_drift(tmp_path):
    from datetime import datetime, timezone
    from workspace_ai.context import MemoryItem
    from workspace_ai.memory import Memory
    policy=Fixture(tmp_path)
    policy.scopes=lambda m: {"project"}
    rt=runtime(tmp_path,policy=policy)
    path=tmp_path/"fixture.md"
    path.write_bytes(b"red=17")
    digest=reliability.digests(rt,["fixture.md"])["fixture.md"]
    item=MemoryItem(project="p",domain="unit",scope="project",task="red",task_type="general",
        knowledge_type="observation",status="claim",validity="active",confidence=.8,
        source="run/unit/task/red",author="codex/worker",created=datetime.now(timezone.utc),
        content="Red count 17",references=[dict(path="fixture.md",sha256=digest)])
    rt.memory=Memory(rt.m,{"project"},lambda *args:[item.model_dump_json()])
    assert rt.retrieve("red count","merge",("red",))[0]["content"]=="Red count 17"
    path.write_bytes(b"red=18")
    assert not rt.retrieve("red count","merge",("red",))


def test_stage_c_nonpath_evidence(tmp_path):
    from test_reliability import Replay
    policy=Replay(tmp_path,{"criterion-0":[dict(deliverable="Counts classified",
                evidence=["fixture: rows 1, total: 42"])]})
    ctl=Controller(Store(tmp_path),policy)
    rid=ctl.begin(config("AUTONOMOUS"))
    assert wait(ctl,rid)[1]=="blocked"
    report=ctl.store.report(rid)
    assert len(report["usage"])==1 and not ctl.store.ledger.pending()
    failure=report["history"]["failure"][0]
    assert failure["category"]=="verification"
    assert failure["diagnostic"]["path"]=="$.evidence[0]"
    assert "fixture:" not in json.dumps(failure)
