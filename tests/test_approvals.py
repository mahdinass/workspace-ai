"""Temporary ledgers and provider status fixtures only."""
import hashlib
import threading
import time
import pytest
from workspace_ai import authority, providers
from workspace_ai.approvals import Approval, observation, revoke
from workspace_ai.control import Store, OperatorPolicy
from workspace_ai.config import Manifest, Limits
from workspace_ai.graph import Candidate
from workspace_ai.adapters import Request


def status():
    return dict(account="test",version="1",signed_in=True,models=["model-a","model-b"],
                quota=(60,time.time()+3600),included_usage_only=None)


def grant(model="model-a",project="p",**kw):
    return authority.Grant(project=project,manifest_sha256="0"*64,minutes=45,
        routes=[Candidate(provider="codex",model=model,capabilities=["general"],capacity=2,
                          available=True)],**kw)


def test_revoked_subscription_cannot_resurrect_permanent_consent(tmp_path):
    ledger=Store(tmp_path).ledger
    scoped=grant(remember_access=True,until_revoked=True)
    def release(g):
        return Approval(ledger,g,{"codex":status()},native_claude=True)
    first=release(scoped)
    first.authorize(lambda _:True,source="owner-dashboard")
    assert first.active()
    revoke(ledger,"subscription/codex")
    assert not first.active()
    release(grant(project="elsewhere")).authorize(lambda _:True)
    with pytest.raises(PermissionError):
        release(scoped).authorize(lambda _:False,source="owner-dashboard")
    assert not first.active()


def test_scopes_and_revocation(tmp_path):
    ledger=Store(tmp_path).ledger
    seen=[]
    def approve(scope):
        seen.append(scope)
        return True
    def open_session(g,info=None):
        approval=Approval(ledger,g,{"codex":info or status()})
        approval.authorize(approve)
        return approval
    first=open_session(grant())
    assert len(seen)==1 and len(seen[0])==3
    assert open_session(grant()).ids==first.ids and len(seen)==1
    open_session(grant(project="second"))
    assert seen[-1]==("project/second",)
    open_session(grant(limits=Limits(project_runs=3)))
    assert not first.active() and seen[-1]==("project/p",)
    second=open_session(grant("model-b"))
    assert set(seen[-1])=={"model/codex/model-b","project/p"}
    revoke(ledger,"subscription/codex")
    assert not second.active()
    open_session(grant("model-b"))
    assert seen[-1]==("subscription/codex",) and not second.active()
    open_session(grant("model-b"),dict(status(),account="other"))
    assert set(seen[-1])=={"subscription/codex","model/codex/model-b"}


@pytest.mark.parametrize("change",[dict(signed_in=False),dict(account=None),
                                    dict(included_usage_only=False),dict(models=[])])
def test_unavailable(tmp_path,change):
    with pytest.raises(PermissionError):
        Approval(Store(tmp_path).ledger,grant(),{"codex":dict(status(),**change)})


def test_quota_and_expiry(tmp_path,monkeypatch):
    now=time.time()
    monkeypatch.setattr(time,"time",lambda:now)
    ledger=Store(tmp_path).ledger
    a=Approval(ledger,grant(evidence_minutes=1),{"codex":status()})
    with pytest.raises(PermissionError):
        a.authorize(lambda _:False)
    a.authorize(lambda _:True)
    def allowed():
        with ledger.transaction() as db:
            return a.check(db,"codex")
    with pytest.raises(PermissionError):
        allowed()
    for remaining in (0,45):
        observation(ledger,"codex",status(),remaining,now+10,"fixture")
        if remaining:
            assert allowed()["source"]=="fixture"
        else:
            with pytest.raises(PermissionError):
                allowed()
    now+=11
    with pytest.raises(PermissionError):
        allowed()
    assert a.active()
    now+=50
    assert not a.active()


def test_single_correction(tmp_path):
    store=Store(tmp_path)
    a=Approval(store.ledger,grant(correction_only=True),{"codex":status()})
    a.authorize(lambda _:True)
    observation(store.ledger,"codex",status(),80,time.time()+300,"fixture")
    with store.ledger.transaction() as db:
        db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)",("r","p","{}","running",time.time(),"null"))
    def debit(task,correction=False):
        return store.charge("r",task,"codex",Limits(project_runs=6),project="p",model="model-a",
                            approval=a,correction=correction)
    for t in ("planning","north","south","merge","verification"):
        debit(t)
    with pytest.raises(PermissionError):
        debit("extra")
    debit("merge",True)
    with pytest.raises(PermissionError):
        debit("north",True)
    assert len(store.usage("r"))==6


def test_restart_and_live_revocation(tmp_path,monkeypatch):
    m=Manifest(project=dict(id="p",domain="test",name="unit"),
               objectives=dict(problem_definition="test",desired_outcome="answer",acceptance_criteria=["ok"]),
               resources=dict(models=["model-a"]),capabilities=dict(agents=["codex"]),
               classification=dict(agent_access="reviewed",sensitivity="public"))
    folder=tmp_path/"Projects/p"
    folder.mkdir(parents=True)
    path=folder/"PROJECT.yaml"
    path.write_text(m.model_dump_json())
    g=grant().model_copy(update={"manifest_sha256":hashlib.sha256(path.read_bytes()).hexdigest()})
    (tmp_path/"configuration").mkdir()
    profile=tmp_path/"configuration/test.json"
    profile.write_text(g.model_dump_json())
    store=Store(tmp_path)
    monkeypatch.setattr(authority,"Store",lambda:store)
    monkeypatch.setattr(authority,"ROOT",tmp_path)
    monkeypatch.setattr(authority,"STATE",tmp_path)
    monkeypatch.setattr(OperatorPolicy,"folder",lambda self,m:folder)
    for module in (authority,providers):
        monkeypatch.setattr(module,"inspect_provider",lambda *a,**k:status())
    replies=iter(["AUTHORIZE p"])
    monkeypatch.setattr("builtins.input",lambda prompt:next(replies))
    authority.session("test")
    p=authority.session("test").policy
    req=Request(project="p",run="r",task="alpha",provider="codex",model="model-a")
    transport=p.transport(req,m,threading.Event(),10,None)
    assert transport.authorize(req,None)
    path.write_bytes(b"changed")
    assert not p.candidates(m)
    path.write_text(m.model_dump_json())
    revoke(store.ledger,"project/p")
    assert not p.candidates(m)
    with pytest.raises(PermissionError):
        transport.authorize(req,None)
