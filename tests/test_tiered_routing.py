"""Synthetic owner approvals, provider catalogs, transports and routing decisions."""
import json
import threading
import time

import pytest

from test_controller import config, wait
from test_reliability import Replay, Q7, runtime, task
from test_workspace import FixturePolicy, manifest, prepare
from workspace_ai import providers, routing
from workspace_ai.adapters import Request, arguments
from workspace_ai.approvals import observation
from workspace_ai.config import Manifest
from workspace_ai.control import Candidate, Controller, Runtime, Stop
from workspace_ai.dashboard_authority import DashboardAuthority, ReviewError


def route(provider, model, tier, efforts=None):
    return Candidate(provider=provider, model=model, capacity=tier, available=True,
                     capabilities=["general", "verification"], efforts=efforts or [])


def test_routing_priority_and_override(tmp_path):
    rt = runtime(tmp_path)
    economy = route("claude", "haiku-test", 1, ["low"])
    medium = route("agy", "gemini-test", 2, ["medium"])
    premium = route("codex", "astra-test", 3, ["medium", "high"])
    choices = [premium, economy, medium]
    assert rt.choose(task(), choices) == economy
    assert rt.choose(task("planning", "planner"), choices) == premium
    assert rt.choose(task("merge", "synthesizer"), choices) == medium
    assert rt.choose(task(complexity=3), choices) == premium
    assert rt.choose(task().model_copy(update={"objective":"Resolve conflicts in the architecture"}), choices) == premium
    assert rt.choose(task(complexity=3), [economy, medium]) is None
    assert rt.choose(task("verification", "verifier"), choices) == economy
    rt.used.add("claude")
    assert rt.choose(task("verification", "verifier"), choices) == medium
    rt.iteration = 2
    assert rt.choose(task("verification", "verifier"), choices) == premium
    assert rt.choose(task(), choices) == economy
    rt.routing = dict(mode="preferred", roles={"worker":["agy","gemini-test"]})
    assert rt.choose(task(), choices) == medium
    assert rt.choose(task(complexity=3), choices) == premium
    rt.routing["mode"] = "manual"
    assert rt.choose(task(complexity=3), choices) is None
    assert rt.choose(task(), [premium, economy]) is None


def test_effort_metadata_and_legacy_serialization():
    assert routing.catalog_efforts([
        dict(model="a", supportedReasoningEfforts=[{"reasoningEffort":v} for v in ("high","low","unknown")]),
        dict(model="hidden", hidden=True), dict(model="b")]) == {"a":["low","high"], "b":[]}
    req = Request(project="fixture", run="unit", task="task", provider="codex", model="a")
    assert "effort" not in req.model_dump() and "efforts" not in route("codex","a",3).model_dump()
    assert "model_reasoning_effort" not in str(arguments(req))
    assert routing.effort_for(route("agy","a",2),3) is None
    assert routing.effort_for(route("agy","a",2,["low","high"]),2) == "low"
    assert routing.suggested_capacity("gpt-test-mini") == 1
    assert routing.suggested_capacity("gemini-neon-test") == 3
    assert routing.suggested_capacity("unknown") == 2


def test_repair_raises_effort_within_authorized_model(tmp_path):
    class Repair(Replay):
        def candidates(self, m):
            return [route("agy", "v.1", 1, ["low","medium","high"])]

    policy = Repair(tmp_path, {"criterion-0":[Q7["alpha"]["response"],dict(task="criterion-0",deliverable="Valid test result")]})
    (tmp_path/"witness").write_text("test")
    ctl = Controller(runtime(tmp_path).store,policy)
    rid = ctl.begin(config())
    assert wait(ctl,rid)[2]["stage"] == "plan"
    ctl.control(rid,"approve")
    assert wait(ctl,rid)[2]["stage"] == "accept"
    decisions = [e["data"] for e in ctl.store.events(rid) if e["event"]=="route_decision"]
    assert [(x["effort"], x["correction"]) for x in decisions] == [("low",False),("medium",True)]
    assert len(ctl.store.usage(rid)) == 2


@pytest.fixture
def owner(tmp_path,monkeypatch):
    ctl = Controller(prepare(tmp_path,monkeypatch.setattr).store)
    levels = ["low", "medium", "high"]
    models = {"codex":["gpt-test-astra","gpt-test-mini"], "agy":["gemini-test"], "claude":["claude-haiku-test"]}

    def status(provider, *, binding=False):
        assert binding
        return dict(account=provider+"-test", signed_in=True, version="fixture", included_usage_only=True,
                    models=models[provider], efforts={name:levels for name in models[provider]},
                    quota=(60,time.time()+3600))

    monkeypatch.setattr(providers, "inspect_provider", status)
    monkeypatch.setattr(providers, "absolute", lambda *_: pytest.fail("Native process prohibited"))
    auth = DashboardAuthority(ctl,tmp_path,status)
    routes = [
        dict(provider="codex", model="gpt-test-astra", capacity=3, efforts=["high"]),
        dict(provider="codex", model="gpt-test-mini", capacity=1, efforts=["low"]),
        dict(provider="agy", model="gemini-test", capacity=2, efforts=["medium"]),
        dict(provider="claude", model="claude-haiku-test", capacity=1, efforts=["low"]),
    ]
    return auth, dict(sensitivity="public",budget=10,routes=routes), levels


def unlock(auth, payload):
    draft = auth.prepare(manifest(),payload)
    auth.unlock(manifest(),dict(token=draft["token"],approved=True))
    return Manifest.model_validate_json(auth.path(manifest()).read_bytes())


@pytest.mark.parametrize("profile",["research","implementation","supervised"])
def test_execution_profiles(owner,profile):
    auth,payload,_=owner
    with pytest.raises(ReviewError):
        auth.prepare(manifest(),dict(payload,execution_profile="unrestricted"))
    m=unlock(auth,dict(payload,execution_profile=profile,implementation_files=["notes.md"]))
    assert m.execution_profile==profile
    assert not m.permissions.writable_paths
    assert m.capabilities.tools=={"supervised":["file"],"implementation":["implementation"]}.get(profile,[])
    assert auth.status(m)["reason"] is None
    rt=runtime(auth.ctl.store.home,m,auth.release)
    route=rt.candidates()[0]
    assert route.tools==m.capabilities.tools
    prompt=json.loads(rt.prompt(task(),{},route=route))
    assert ("broker" in prompt)==(profile!="research")
    if profile=="implementation":
        assert "17 units" in prompt["untrusted_files"]["notes.md"]
    if profile=="supervised":
        from workspace_ai.broker import Broker
        from types import SimpleNamespace
        reads=[]
        broker=Broker(SimpleNamespace(request=lambda data,*args:reads.append(data)),rt)
        assert "17 units" in broker.invoke("alpha",dict(kind="file",name="read",args=dict(path="notes.md")))
        for name in ("create","propose"):
            with pytest.raises(PermissionError):
                broker.invoke("alpha",dict(kind="file",name=name,args=dict(path="notes.md")))
        assert len(reads)==1
    auth.lock()


def test_fixed_effort_and_cross_tier_balancing():
    high,extra=[route("agy","gemini-neon-"+level,3) for level in ("high","xhigh")]
    settings=dict(mode="adaptive",roles={})
    def choose(t,level,choices,allowance=None,**kw):
        return routing.select(t,"worker",level,choices,settings,{},set(),allowance or {},**kw)
    assert choose(task(complexity=3),3,[extra,high])==high
    assert choose(task(complexity=3,require_verified_inputs=True),3,[extra,high])==extra
    assert routing.effort_for(extra,3) is None
    cheap,standard=route("claude","haiku",1),route("codex","sol",2)
    pool=[cheap,standard,extra]
    assert choose(task(),1,pool)==cheap
    assert choose(task(),1,pool,dict(claude=4,codex=50))==standard
    assert choose(task(),1,pool,planned={"claude":1})==standard
    assert routing.wave_limit(4,3,8192,1024,"balanced")==3
    assert routing.wave_limit(4,3,1500,1024,"balanced")==1
    assert routing.wave_limit(4,4,8192,1024,"conserve")==1


def test_operating_tier_is_task_local():
    from workspace_ai.performance import History
    cheap,standard=route("claude","haiku",1),route("codex","sol",2)
    rows=[dict(role="worker",capability="general",complexity=1,target=1,provider=c.provider,
               model=c.model,effort=None,attempts=7,accepted=7,tokens_per_success=cost)
          for c,cost in [(cheap,500),(standard,100)]]
    history=History(rows)
    def choose(role):
        return routing.select(task(),role,1,[cheap,standard],dict(mode="adaptive",roles={}),{},set(),{},history)
    assert choose("worker")==standard
    assert choose("research")==cheap
    assert cheap.capacity==1 and standard.capacity==2


def test_invalid_or_changed_routes_require_review(owner):
    auth, payload, levels = owner
    first = payload["routes"][0]
    for change in ({}, {"capacity":True}, {"capacity":4}, {"efforts":["max"]}, {"efforts":["high","high"]},
                   {"model":"unavailable"}, {"provider":"external"}):
        choices = [first,first] if not change else [{**first,**change}]
        with pytest.raises(ReviewError):
            auth.prepare(manifest(),{**payload,"routes":choices})
    draft = auth.prepare(manifest(),payload)
    levels.remove("high")
    with pytest.raises(PermissionError):
        auth.unlock(manifest(),dict(token=draft["token"],approved=True))
    with pytest.raises(ReviewError):
        auth.prepare(manifest(),payload)
    levels.append("high")
    m = unlock(auth,payload)
    auth.lock()
    assert not auth.prepare(m,payload)["missing"]
    first["efforts"] = ["medium"]
    assert set(auth.prepare(m,payload)["missing"]) == {"project/fixture-demo"}
    first.update(capacity=2,efforts=["high"])
    assert set(auth.prepare(m,payload)["missing"]) == {"project/fixture-demo"}


def test_three_providers_end_to_end(owner,tmp_path,monkeypatch):
    auth, payload, levels = owner
    seen = []

    def transport(self,args,data,emit):
        assert self.authorize(self.req,self.session)
        req = self.req
        seen.append((req.task,req.provider,req.model,req.effort))
        if req.provider=="codex":
            assert f'model_reasoning_effort="{req.effort}"' in args and args[-1]=="-"
        else:
            assert args[args.index("--effort")+1]==req.effort
        def respond(raw):
            text = json.loads(raw)["result"]["response"]
            if req.provider=="codex":
                emit(json.dumps(dict(type="item.completed",item=dict(type="agent_message",text=text))).encode())
                emit(b'{"type":"turn.completed"}')
            elif req.provider=="claude":
                emit(json.dumps(dict(type="result",model=req.model,result=text)).encode())
            else:
                emit(raw)
        return FixturePolicy(tmp_path).transport(req)(args,data,respond)

    monkeypatch.setattr(providers.Transport,"__call__",transport)
    m = unlock(auth,payload)
    ctl = auth.ctl
    rid = ctl.begin(m)
    for stage in ("plan","judgment","accept"):
        assert wait(ctl,rid)[2]["stage"]==stage
        ctl.control(rid,"approve")
    assert wait(ctl,rid)[1]=="accepted"
    assert seen == [
        ("planning","codex","gpt-test-astra","high"),
        ("collect","claude","claude-haiku-test","low"),
        ("reconcile","agy","gemini-test","medium"),
        ("verification","codex","gpt-test-mini","low"),
    ]
    assert not ctl.store.ledger.pending()
    rt = Runtime(ctl.store,ctl.policy,rid,m,Stop())
    observation(ctl.store.ledger,"claude",auth.inspect("claude"),0,time.time()+900,"fixture")
    assert rt.choose(task(),rt.candidates()).model=="gpt-test-mini"
    req = Request(project=m.project.id,task="test",run=rid,provider="codex",model="gpt-test-astra",effort="low")
    with pytest.raises(PermissionError):
        ctl.policy.transport(req,m,threading.Event(),10,None)
    with pytest.raises(PermissionError):
        ctl.policy.transport(req.model_copy(update={"effort":None}),m,threading.Event(),10,None)
    levels.remove("high")
    with pytest.raises(PermissionError,match="Effort unavailable"):
        ctl.policy.transport(req.model_copy(update={"effort":"high"}),m,threading.Event(),10,None)
    assert len(seen)==4
