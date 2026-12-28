"""Offline learning and automatic subscription enrollment."""
import time

from test_reliability import task
from test_tiered_routing import route
from test_workspace import manifest, prepare
from workspace_ai import performance, workspace
from workspace_ai.config import Manifest
from workspace_ai.control import Controller, Runtime, Stop, Store
from workspace_ai.dashboard_authority import DashboardAuthority


def add(store, run, *, project="fixture-demo", status="accepted", **changes):
    with store.ledger.transaction() as db:
        db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)",
                   (run,project,manifest(project).model_dump_json(),"running",time.time(),"null"))
    sample = dict(role="worker",capability="general",task="alpha",attempt=1,iteration=1,
                  complexity=1,target=1,provider="codex",requested_model="a",requested_effort="low",
                  reported_tokens=dict(input_tokens=90,output_tokens=10),response_hash="fixture",
                  outcome="validated")
    store.event(run,"validation",{**sample,**changes})
    store.status(run,status)


def history(store):
    with store.ledger.transaction() as db:
        return performance.summary(db,"fixture-demo")


def runtime(store,root):
    from test_workspace import FixturePolicy
    return Runtime(store,FixturePolicy(root),"fresh",manifest(),Stop())


def test_accepted_results_only_and_project_isolation(tmp_path):
    store=Store(tmp_path)
    for s in ("cancelled","unverified","blocked","waiting","answered"):
        add(store,s,status=s)
    add(store,"other",project="other")
    add(store,"mismatch",confirmed_model="different")
    add(store,"quota",status="blocked",outcome="invalid",diagnostic={"stage":"transport"})
    add(store,"validator",status="blocked",outcome="invalid",diagnostic={"stage":"validator"})
    add(store,"lookup",outcome="intermediate")
    add(store,"uncertain",status="running")
    assert store.ledger.claim("operation","fixture-demo","uncertain")
    store.status("uncertain","accepted")
    assert history(store)==[]
    add(store,"accepted")
    store.status("accepted","accepted")
    assert history(store)[0]["attempts"]==1
    assert history(store)[0]["tokens_per_success"]==100
    assert performance.token_count("claude",{"input_tokens":42,"output_tokens":10}) is None
    assert performance.token_count("agy",{"total_tokens":59})==59
    assert performance.token_count("codex",{}) is None


def test_learns_cost_quality_and_effort_after_restart(tmp_path):
    store=Store(tmp_path)
    a=route("codex","a",1,["low","medium"])
    b=route("codex","b",1,["low","medium"])
    for i in range(5):
        add(store,"expensive"+str(i),reported_tokens=dict(input_tokens=990,output_tokens=10))
        add(store,"efficient"+str(i),requested_model="b")
    rt=runtime(Store(tmp_path),tmp_path)
    assert rt.choose(task(),[a,b])==b
    assert rt.choose(task("other","researcher"),[a,b])==a
    for i in range(6):
        add(store,"miss"+str(i),requested_model="b",outcome="invalid",status="blocked",
            diagnostic={"stage":"schema"})
        add(store,"repair"+str(i),requested_model="b",requested_effort="medium")
    rt=runtime(Store(tmp_path),tmp_path)
    assert rt.history.estimate(task(),"worker",1,b,True)[0]=="medium"
    assert rt.history.estimate(task(),"worker",1,b,False)[0]=="low"
    assert rt.choose(task(),[a,b])==b
    rt.routing=dict(mode="manual",roles={"worker":["codex","a"]})
    assert rt.choose(task(),[a,b])==a
    assert rt.choose(task(complexity=3),[a,b]) is None
    assert rt.choose(task(),[b]) is None


def test_comparison_has_no_extra_dispatch_or_premium_downgrade(tmp_path):
    store=Store(tmp_path)
    for i in range(6):
        add(store,"run"+str(i))
    rt=runtime(store,tmp_path)
    a=route("codex","a",1,["low"])
    b=route("codex","b",1,["low"])
    premium=route("codex","premium",3,["low","high"])
    assert rt.choose(task(),[a,b,premium])==b
    assert rt.choose(task("planning","planner"),[a,b,premium])==premium
    assert rt.history.estimate(task("planning","planner"),"planner",3,premium,True)[0]=="high"
    assert not store.usage("fresh")
    for i in range(42):
        add(store,"new"+str(i))
    assert history(store)[0]["attempts"]==40


def test_effort_variants_and_fresh_recommendations(tmp_path):
    store=Store(tmp_path)
    rt=runtime(store,tmp_path)
    variants=[route("agy","gemini-demo-"+level,3) for level in ("low","medium","high")]
    assert rt.choose(task(),variants).model.endswith("-low")
    assert rt.choose(task("planning","planner"),variants).model.endswith("-high")
    assert rt.choose(task("merge","synthesis"),variants).model.endswith("-medium")
    for i in range(4):
        add(store,"low"+str(i),requested_effort="low",target=2,complexity=2)
        add(store,"medium"+str(i),requested_effort="medium",target=2,complexity=2,
            reported_tokens=dict(input_tokens=400,output_tokens=600))
    rt=runtime(Store(tmp_path),tmp_path)
    model=route("codex","a",2,["low","medium","high"])
    assert rt.history.estimate(task(complexity=2),"worker",2,model,True)[0]=="low"
    assert rt.history.estimate(task(complexity=2),"worker",2,model,False)[0]=="medium"


def test_auto_discovery_and_default_continuation(tmp_path,monkeypatch):
    ctl=Controller(prepare(tmp_path,monkeypatch.setattr).store)
    account=["synthetic"]
    def inspect(name,*,binding):
        assert binding
        models={"codex":["gpt-mini","gpt-astra","gpt-fast","gpt-mini"],
                "agy":["gemini-flash","gemini-neon","other"],"claude":["claude-haiku-test"] if account[0]=="synthetic" else []}
        return dict(signed_in=True,version="fixture",account=account[0],models=models[name],
                    quota=(70,time.time()+3600),efforts={"gpt-astra":["high","unsupported"]})
    auth=DashboardAuthority(ctl,tmp_path,inspect)
    m=manifest()
    routes=[r for p in ("agy","codex","claude") for r in auth.discover(m,p)["suggestions"]]
    assert [(r["model"],r["capacity"]) for r in routes]==[
        ("gemini-flash",1),("gemini-neon",3),("gpt-astra",3),("gpt-mini",1),("claude-haiku-test",1)]
    assert routes[2]["efforts"]==["high"]
    workspace.save_routing(ctl.store,m.project.id,dict(mode="preferred",roles={}),[])
    draft=auth.prepare(m,dict(routes=routes,sensitivity="internal",adaptive=True))
    assert draft["unlimited_project"] and draft["continuous_workflow"]
    auth.unlock(m,dict(token=draft["token"],approved=True))
    updated=Manifest.model_validate_json(auth.path(m).read_bytes())
    assert workspace.project_view(ctl.store,updated,[])["routing"]["mode"]=="adaptive"
    auth.lock()
    pool=auth.discover(updated,"claude")
    assert pool["suggestions"][0]["model"]=="claude-haiku-test" and pool["quota"][0]==70
    draft=auth.prepare(updated,dict(routes=routes[:-1],sensitivity="internal",adaptive=True))
    auth.unlock(updated,dict(token=draft["token"],approved=True))
    auth.lock()
    updated=Manifest.model_validate_json(auth.path(m).read_bytes())
    assert auth.discover(updated,"claude")["suggestions"]==pool["suggestions"]
    account[0]="other"
    assert not auth.discover(updated,"claude")["suggestions"]
