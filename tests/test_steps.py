"""No CLI or network. Simulate two independent supervised authorizations."""
import json
import time
import hashlib
from concurrent.futures import ThreadPoolExecutor
import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from workspace_ai import steps
from workspace_ai.control import Controller,Store,Limits
from test_reliability import Replay,task
from test_controller import config,wait


def prepare(path,invalid=False,mode="GUIDED",low=False):
    tasks=[task("first").model_dump(),task("second",needs=["first"]).model_dump()]
    m=config(mode)
    m=m.model_copy(update={"role_instructions":{"planner":["Create a directed graph."]},
        "execution":m.execution.model_copy(update={"provider_runs":{"agy":1},"retries":0,"task_runs":1})})
    p=Replay(path,{"planning":[tasks],"first":[tasks if invalid else dict(deliverable="First output confirmed")],
        "second":[dict(deliverable="Second output confirmed",links={"first":"First output confirmed"})]})
    p.limits=Limits(free_ram_mib=0,provider_runs={"agy":1},retries=0)
    p.expires=time.time()+120
    p.profile_hash=hashlib.sha256(m.model_dump_json().encode()).hexdigest()
    p.released={("agy","v.1")}
    c=Controller(Store(path),p)
    rid=c.begin(m)
    wait(c,rid)
    return c,rid


def check(c,rid):
    with SqliteSaver.from_conn_string(str(c.store.home/"databases/graph.sqlite")) as cp:
        return steps.snapshot(c.store,rid,cp)


def issue(c,rid,name="first",**kw):
    return steps.issue(c,rid,check(c,rid)[1],name,expires=time.time()+60,**kw)


@pytest.mark.parametrize("mode",["GUIDED","MANUAL","AUTONOMOUS","HIGH_AUTONOMY"])
def test_two_boundaries(tmp_path,mode):
    c,r=prepare(tmp_path,mode=mode)
    if mode=="MANUAL":
        c.control(r,"approve")
        assert wait(c,r)[2]["stage"]=="wave"
    m,prior,_,_=check(c,r)
    key=issue(c,r)
    steps.start(c,key)
    assert wait(c,r)[2]["stage"]=="step",c.store.events(r)[-3:]
    _,cid,state,gate=check(c,r)
    assert cid!=prior and gate["ready"]==["second"]
    assert state["outputs"]["1:first"]["validated"] and len(c.policy.calls)==2
    assert not c.store.ledger.pending()
    with pytest.raises(PermissionError):
        steps.start(c,key)
    with pytest.raises(PermissionError):
        c.control(r,"approve")
    c=Controller(Store(tmp_path),c.policy)
    with pytest.raises(PermissionError):
        issue(c,r)
    steps.start(c,issue(c,r,"second"))
    assert wait(c,r)[2]["stage"]=="step"
    original,_,after,gate=check(c,r)
    assert original==m and gate["ready"]==[] and len(c.policy.calls)==3
    assert after["outputs"]["1:first"]==state["outputs"]["1:first"]
    assert c.policy.calls[-1]["handoff"]=={"first":"First output confirmed"}


def test_reject_scope(tmp_path):
    c,r=prepare(tmp_path)
    with pytest.raises(PermissionError):
        issue(c,r,"second")
    with pytest.raises(PermissionError):
        issue(c,r,retries=1)
    with pytest.raises(PermissionError):
        steps.issue(c,r,"other","first",expires=time.time()+60)
    with pytest.raises(PermissionError):
        steps.issue(c,r,check(c,r)[1],"first",expires=time.time()-1)
    k=issue(c,r)
    with pytest.raises(PermissionError):
        issue(c,r)
    steps.revoke(c,k)
    with pytest.raises(PermissionError):
        steps.start(c,k)
    c.policy.released=set()
    with pytest.raises(PermissionError):
        issue(c,r)
    assert len(c.policy.calls)==1


def test_failed_worker(tmp_path):
    c,r=prepare(tmp_path,invalid=True)
    steps.start(c,issue(c,r))
    assert wait(c,r)[1]=="blocked"
    assert not c.store.ledger.pending() and len(c.policy.calls)==2
    with pytest.raises(PermissionError):
        issue(c,r,"second")


def test_atomic_allowance(tmp_path):
    c,r=prepare(tmp_path)
    k=issue(c,r)
    spec=json.loads(c.steps[k])
    with SqliteSaver.from_conn_string(str(tmp_path/"databases/graph.sqlite")) as cp:
        steps.activate(c,cp,spec)
    def attempt(i,name="first",model="v.1"):
        return c.store.charge(r,name,"agy",c.policy.limits,model=model,step=spec,
                              ops=[str(i)],project="p")
    with pytest.raises(PermissionError):
        attempt(30,"second")
    with pytest.raises(PermissionError):
        attempt(40,model="other")
    def race(i):
        try:
            return attempt(i)
        except PermissionError:
            return None
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(bool(x) for x in pool.map(race,range(8)))==1
    assert len(c.store.usage(r))==2 and len(c.store.ledger.pending())==1
    with pytest.raises(PermissionError):
        check(c,r)


def test_quota(tmp_path):
    c,r=prepare(tmp_path)
    steps.observe(c.store,"agy",3,time.time()+1000)
    with c.store.ledger.transaction() as db:
        assert steps.quota(db,"agy",True)["hold"]
        assert not steps.quota(db,"agy",False)["hold"]
    with pytest.raises(BlockingIOError):
        c.store.charge(r,"first","agy",Limits(),ops=["quota"],project="p",heavy=True)
    assert not c.store.ledger.pending()
    assert not steps.observe(c.store,"agy",80,time.time()+1000)["hold"]


def test_regular_budget_no_orphan(tmp_path):
    c,r=prepare(tmp_path)
    c.control(r,"approve")
    assert wait(c,r)[2]["stage"]=="budget"
    assert not c.store.ledger.pending() and len(c.policy.calls)==1


def test_interrupted_release(tmp_path):
    c,r=prepare(tmp_path)
    key=issue(c,r)
    spec=json.loads(c.steps[key])
    with SqliteSaver.from_conn_string(str(tmp_path/"databases/graph.sqlite")) as cp:
        steps.activate(c,cp,spec)
    c.store.charge(r,"first","agy",c.policy.limits,step=spec,model="v.1",project="p",ops=["work","provider"])
    c.store.status(r,"running")
    restarted=Controller(Store(tmp_path),c.policy)
    assert steps.recover(restarted,r)=="blocked"
    assert len(restarted.store.ledger.pending())==2 and len(c.policy.calls)==1
    with pytest.raises(PermissionError):
        issue(restarted,r)


def test_checkpoint_before_close(tmp_path,monkeypatch):
    c,r=prepare(tmp_path)
    key=issue(c,r)
    monkeypatch.setattr(steps,"close",lambda *_:None)
    steps.start(c,key)
    assert wait(c,r)[1]=="waiting"
    c.store.status(r,"running")
    c=Controller(Store(tmp_path),c.policy)
    assert steps.recover(c,r)=="waiting"
    assert check(c,r)[3]["ready"]==["second"]
    assert len(c.policy.calls)==2


def test_operator_binding_changed(tmp_path):
    c,r=prepare(tmp_path)
    key=issue(c,r)
    prior=check(c,r)[1]
    c.policy.profile_hash="0"*64
    steps.start(c,key)
    assert wait(c,r)[1]=="waiting"
    assert check(c,r)[1]==prior and len(c.policy.calls)==1
    steps.revoke(c,key)


def test_heavy_quota_before_dispatch(tmp_path):
    c,r=prepare(tmp_path)
    # Current run is non-intensive, so a fully exhausted window blocks even its small task.
    steps.observe(c.store,"agy",0,time.time()+500)
    steps.start(c,issue(c,r))
    assert wait(c,r)[2]["stage"]=="budget"
    assert len(c.policy.calls)==1 and not c.store.ledger.pending()
    steps.observe(c.store,"agy",81,time.time()+500)
    steps.start(c,issue(c,r))
    assert wait(c,r)[2]["stage"]=="step"
    assert len(c.policy.calls)==2


def test_release_expiry(tmp_path,monkeypatch):
    c,r=prepare(tmp_path)
    key=issue(c,r)
    now=time.time()
    monkeypatch.setattr(time,"time",lambda:now+61)
    with pytest.raises(PermissionError):
        steps.start(c,key)
    assert len(c.policy.calls)==1


def test_three_percent(tmp_path):
    c,r=prepare(tmp_path)
    ctl=c
    steps.observe(c.store,"agy",3,time.time()+300)
    from workspace_ai.control import Runtime,Stop
    m=c.store.run(r)[0]
    rt=Runtime(ctl.store,ctl.policy,r,m,Stop())
    ready=[task("compute",complexity=3).model_dump()]
    assert rt.prepare(ready,1)==([],"Subscription window low or stale")
    assert len(c.policy.calls)==1 and not c.store.ledger.pending()


def test_one_unspent_replacement(tmp_path,monkeypatch):
    from workspace_ai.control import Runtime
    ctl,rid=prepare(tmp_path)
    key=issue(ctl,rid)
    def abort(*_args,**_kw):
        raise KeyError("missing optional observer field")
    with monkeypatch.context() as patch:
        patch.setattr(Runtime,"prompt",abort)
        steps.start(ctl,key)
        assert wait(ctl,rid)[1]=="blocked"
    assert len(ctl.policy.calls)==1 and not ctl.store.ledger.pending()
    assert check(ctl,rid)[3]["stage"]=="predispatch"
    with pytest.raises(PermissionError):
        issue(ctl,rid,criteria=["proof"])
    with pytest.raises(PermissionError):
        steps.start(ctl,key)
    replacement=issue(ctl,rid)
    steps.start(ctl,replacement)
    assert wait(ctl,rid)[2]["stage"]=="step"
    assert len(ctl.policy.calls)==2
    assert [x["data"]["used"] for x in ctl.store.events(rid) if x["event"]=="step_closed"]==[0,1]
