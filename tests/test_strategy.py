"""Offline decisions and isolated dashboard workflows."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from test_controller import wait
from test_workspace import manifest, prepare, FixturePolicy
from test_performance import add
from test_tiered_routing import route
from test_reliability import task
from workspace_ai import console, providers, strategy, workspace, routing
from workspace_ai.control import Controller, Runtime, Stop, Store


def test_forecast_scoped_and_reset(tmp_path):
    store=Store(tmp_path)
    with store.ledger.transaction() as db:
        def sample(at,left,reset=5000):
            strategy.observe(db,"agy","account",left,reset,at)
        sample(100,60)
        assert not strategy.forecast(db,"agy","other",100)
        assert strategy.forecast(db,"agy","account",101)["hourly"] is None
        sample(700,40)
        estimate=strategy.forecast(db,"agy","account",701)
        assert estimate["hourly"]==120 and estimate["depletion"]==1900 and estimate["pressure"]
        sample(1100,90)
        assert strategy.forecast(db,"agy","account",1100)["hourly"] is None
        sample(1500,80,9000)
        assert strategy.forecast(db,"agy","account",1500)["hourly"] is None
        assert not strategy.forecast(db,"agy","account",2500)


def test_scarcity_and_distribution_respect_pins():
    a,b=route("agy","a",1),route("codex","b",1)
    def choose(mode,**extra):
        return routing.select(task(),"worker",1,[a,b],dict(mode=mode,roles={"worker":["agy","a"]}),
            {},set(),dict(agy=80,codex=50),**extra)
    assert choose("adaptive")==a
    assert choose("adaptive",forecasts={"agy":{"pressure":True}})==b
    assert choose("adaptive",planned={"agy":1})==b
    assert choose("manual",forecasts={"agy":{"pressure":True}})==a


def test_rank_and_branch():
    rows=[dict(content="unrelated",status="source"),dict(content="review totals",status="source"),
          dict(content="review totals",status="verified")]
    assert strategy.rank_memory(rows,task().model_copy(update={"objective":"Review totals"}))==rows[::-1]
    a,b,c,d=[dict(id=k,needs=needs) for k,needs in (("a",[]),("b",[]),("c",["b"]),("d",["c"]))]
    assert strategy.critical_order([a,b],[a,b,c,d],None)==[b,a]
    assert strategy.critical_order([b,a],[a,b,c,d],"a")==[a,b]


def test_work_styles_change_optional_context_and_targets(tmp_path,monkeypatch):
    ctl=prepare(tmp_path,monkeypatch.setattr)
    rt=Runtime(ctl.store,ctl.policy,"synthetic",manifest(),Stop())
    data=[dict(source=str(i),content="x"*800,references=[],status="verified",author="local",
               scope="project",created="fixture") for i in range(7)]
    monkeypatch.setattr(rt,"retrieve",lambda *args:data)
    rt.strategy={"mode":"balanced"}
    original=json.loads(rt.prompt(task(),{}))
    rt.strategy={"mode":"conserve"}
    small=json.loads(rt.prompt(task(),{}))
    assert len(small["untrusted_evidence"])<len(original["untrusted_evidence"])
    for key in ("assignment","objectives","constraints","response_contract"):
        assert small[key]==original[key]
    assert rt.demand(task())[0]==1
    rt.strategy={"mode":"thorough"}
    assert rt.demand(task())[0]==2
    assert rt.demand(task(complexity=3))[0]==3
    rt.routing={"mode":"manual","roles":{}}
    assert rt.demand(task())[0]==1


def test_historical_comparison(tmp_path):
    store=Store(tmp_path)
    for i in range(6):
        for name in ("a","b"):
            add(store,name+str(i),requested_model=name,reported_tokens=dict(input_tokens=100 if name=="a" else 400,output_tokens=10))
    with store.ledger.transaction() as db:
        assert not strategy.benchmark(db,"other")
        row,=strategy.benchmark(db,"fixture-demo")
        assert row["model"]=="a" and row["confirmed"] and row["recent"]["tokens"]==110
        db.execute("UPDATE routing_samples SET passed=0 WHERE run='a5'")
        assert not strategy.benchmark(db,"fixture-demo")[0]["confirmed"]


@pytest.fixture
def dashboard(tmp_path,monkeypatch):
    ctl=Controller(prepare(tmp_path,monkeypatch.setattr).store)
    def status(provider,*,binding):
        assert provider=="agy" and binding
        return dict(account="fixture",version="test",signed_in=True,models=["gemini-flash","gemini-pro"],
                    quota=(78,time.time()+3600))
    def transport(self,args,data,event):
        assert self.authorize(self.req,self.session)
        return FixturePolicy(tmp_path).transport(self.req)(args,data,event)
    monkeypatch.setattr(providers,"inspect_provider",status)
    monkeypatch.setattr(providers.Transport,"__call__",transport)
    monkeypatch.setattr(providers,"absolute",lambda *_:pytest.fail("native access"))
    app=console.application("fixture",ctl,operator_reader=status)
    with TestClient(app,base_url=f"http://127.0.0.1:{console.PORT}",headers={"Authorization":"Bearer fixture"}) as client:
        def call(op,code=200,**body):
            response=client.post("/command",json=dict(op=op,project="fixture-demo",**body))
            assert response.status_code==code,response.text
            return response.json()
        pool=call("operator_discover",provider="agy")
        draft=call("operator_prepare",routes=pool["suggestions"],sensitivity="public",adaptive=True)
        call("operator_unlock",token=draft["token"],approved=True)
        yield ctl,client,call
        app.state.operator.lock()


def finish(ctl,rid):
    for stage in ("plan","judgment","accept"):
        assert wait(ctl,rid)[2]["stage"]==stage
        ctl.control(rid,"approve")
    assert wait(ctl,rid)[1]=="accepted"


def test_template_reuse_strategy_freeze_and_challenge(dashboard):
    ctl,c,call=dashboard
    rid=call("start")["run"]
    finish(ctl,rid)
    m=ctl.store.run(rid)[0]
    result=workspace.project_view(ctl.store,m,[])
    template,=result["templates"]
    assert template["uses"]==1 and len(template["tasks"])==2
    call("strategy",422,mode="invalid")
    call("strategy",403,mode="balanced",template="bogus")
    call("strategy",422,mode="balanced",template=template["key"],priority="unknown")
    call("strategy",mode="conserve",template=template["key"],priority="collect")
    second=call("start")["run"]
    assert wait(ctl,second)[2]["stage"]=="plan"
    assert ctl.store.usage(second)==[]
    call("strategy",mode="thorough")
    assert workspace.run_routing(ctl.store,second)["strategy"]["mode"]=="conserve"
    for name in ("plan","judgment"):
        assert wait(ctl,second)[2]["stage"]==name
        ctl.control(second,"approve")
    gate=wait(ctl,second)[2]
    assert gate["stage"]=="accept"
    call("control",403,run=second,action="challenge",ticket="wrong")
    call("control",run=second,action="challenge",ticket=gate["ticket"])
    assert wait(ctl,second)[2]["stage"]=="plan"
    assert ctl.store.usage(second)[-1]["task"]=="planning"
    assert not ctl.store.ledger.pending()
    ctl.control(second,"cancel")
    with ctl.store.ledger.transaction() as db:
        other=m.model_copy(update={"constraints":["Changed"]})
        assert not strategy.library(db,other)
        with pytest.raises(PermissionError):strategy.validated_template(db,other,template["key"])


def test_proven_workflow_uses_trials_and_still_waits_for_review(dashboard):
    ctl,c,call=dashboard
    assert c.get("/workspace?pid=fixture-demo").json()["strategy"]==dict(mode="balanced",template="recommended",priority=None)
    for i in range(2):
        rid=call("start")["run"]
        finish(ctl,rid)
        ctl.store.status(rid,"accepted")
        assert ctl.store.usage(rid)[0]["task"]=="planning"
        m=ctl.store.run(rid)[0]
        with ctl.store.ledger.transaction() as db:
            assert bool(strategy.recommended(db,m))==bool(i)
            assert strategy.library(db,m)[0]["trials"]==i+1
    with ctl.store.ledger.transaction() as db:
        for n in range(13):
            key=f"alternative-{n}"
            db.execute("INSERT INTO templates SELECT project,manifest,?,run,3 FROM templates WHERE uses=2",(key,))
            db.execute("INSERT INTO workflow_trials SELECT ?,project,manifest,?,0,10,1 FROM templates WHERE uses=2",(key,key))
    view=c.get("/workspace?pid=fixture-demo").json()
    assert "strategic-planning" in {item["skill"] for item in view["registry"]["learning"]}
    call("share_procedure",403,skill="strategic-planning",variant="compact")
    assert len(view["templates"])==12
    assert view["templates"][0]["key"]==view["recommended"]
    rid=call("start")["run"]
    assert wait(ctl,rid)[2]["stage"]=="plan"
    assert not ctl.store.usage(rid)
    ctl.control(rid,"cancel")


def test_legacy_defaults_opt_out_and_autonomy(tmp_path):
    store=Store(tmp_path)
    m=manifest()
    with store.ledger.transaction() as db:
        db.execute("INSERT INTO strategies VALUES(?,?,NULL,NULL)",(m.project.id,"conserve"))
        assert strategy.options(db,m)==dict(mode="conserve",template="recommended",priority=None)
        auto=m.model_copy(update={"execution":m.execution.model_copy(update={"autonomy":"AUTONOMOUS"})})
        assert strategy.options(db,auto)["template"] is None
    strategy.configure(store,m,"balanced","fresh",None)
    with store.ledger.transaction() as db:
        strategy.reset_plan(db,m.project.id)
        assert strategy.options(db,m)["template"] is None
        db.execute("UPDATE strategies SET template='fixed',priority='collect'")
        strategy.reset_plan(db,m.project.id)
        assert strategy.options(db,m)==dict(mode="balanced",template="recommended",priority=None)


def test_checkpoint_restoration_and_replay_guard(dashboard):
    ctl,c,call=dashboard
    rid=call("start")["run"]
    gate=wait(ctl,rid)[2]
    before=ctl.store.usage(rid)
    ctl.store.event(rid,"resume_origin",dict(gate=gate,calls=len(before)))
    ctl.store.status(rid,"running")
    call("control",run=rid,action="recover")
    restored=ctl.store.run(rid)[2]
    assert restored["ticket"]!=gate["ticket"] and ctl.store.usage(rid)==before
    ctl.store.event(rid,"resume_origin",dict(gate=restored,calls=0))
    ctl.store.status(rid,"running")
    call("control",403,run=rid,action="recover")
    assert ctl.store.usage(rid)==before
    ctl.control(rid,"cancel")


def test_plan_intervention_requires_ticket_and_known_task(dashboard):
    ctl,c,call=dashboard
    rid=call("start")["run"]
    ticket=wait(ctl,rid)[2]["ticket"]
    call("control",run=rid,action="challenge",ticket=ticket)
    second=wait(ctl,rid)[2]["ticket"]
    assert second!=ticket and len(ctl.store.usage(rid))==2
    call("control",403,run=rid,action="prioritize",priority="collect",ticket=ticket)
    call("control",403,run=rid,action="prioritize",priority="invented",ticket=second)
    call("control",run=rid,action="prioritize",priority="reconcile",ticket=second)
    assert wait(ctl,rid)[2]["stage"]=="judgment"
    ctl.control(rid,"cancel")


def test_stronger_worker_after_contract_fault(dashboard,monkeypatch):
    ctl,c,call=dashboard
    normal=providers.Transport.__call__
    seen=[]
    def fail_once(self,args,data,event):
        if self.req.task=="collect":
            seen.append(self.req.model)
            if len(seen)==1:
                event(json.dumps(dict(event="result",result=dict(status="SUCCESS",response="{}"))).encode())
                return 0
        return normal(self,args,data,event)
    monkeypatch.setattr(providers.Transport,"__call__",fail_once)
    rid=call("start")["run"]
    finish(ctl,rid)
    assert seen==["gemini-flash","gemini-pro"]
    assert any(e["event"]=="escalation" for e in ctl.store.events(rid))


def test_review_stall_interrupt_survives_resume(dashboard,monkeypatch):
    ctl,c,call=dashboard
    normal=providers.Transport.__call__
    def dispute(self,args,data,event):
        def emit(raw):
            if self.req.task=="verification":
                record=json.loads(raw)
                response=json.loads(record["result"]["response"])
                response["assessments"]["First observation is supported"]["verdict"]="contradicted"
                record["result"]["response"]=json.dumps(response)
                raw=json.dumps(record).encode()
            event(raw)
        return normal(self,args,data,emit)
    monkeypatch.setattr(providers.Transport,"__call__",dispute)
    rid=call("start")["run"]
    for _ in range(3):
        assert wait(ctl,rid)[2]["stage"]=="plan"
        ctl.control(rid,"approve")
    assert wait(ctl,rid)[2]["stage"]=="stalled"
    count=len(ctl.store.usage(rid))
    ctl.control(rid,"reject")
    assert wait(ctl,rid)[1]=="unverified"
    assert len(ctl.store.usage(rid))==count


def test_lesson_isolation_and_no_model_instructions(tmp_path):
    store=Store(tmp_path)
    for i in range(2):
        add(store,str(i),status="blocked",outcome="invalid",diagnostic={"stage":"identity","reason":"unsafe text"})
    with store.ledger.transaction() as db:
        assert strategy.repair_lessons(db,"other")==[]
        assert strategy.repair_lessons(db,"fixture-demo")==[
            dict(role="worker",capability="general",stage="identity",occurrences=2)]


def test_quota_switch_after_explicit_rejection(dashboard,monkeypatch):
    ctl,c,call=dashboard
    normal=providers.Transport.__call__
    def status(provider,*,binding):
        models={"agy":["gemini-flash","gemini-pro"],"claude":["claude-haiku-4-5"]}
        return dict(account="fixture",version="test",signed_in=True,models=models[provider],
                    quota=(80 if provider=="agy" else 60,time.time()+3600))
    monkeypatch.setattr(providers,"inspect_provider",status)
    monkeypatch.setattr(c.app.state.operator,"reader",status)
    routes=[r for p in ("agy","claude") for r in call("operator_discover",provider=p)["suggestions"]]
    draft=call("operator_prepare",routes=routes,sensitivity="public",adaptive=True)
    call("operator_unlock",token=draft["token"],approved=True)
    seen=[]
    def intercept(self,args,data,event):
        if self.req.task=="collect":
            seen.append(self.req.provider)
            if self.req.provider=="agy":
                event(json.dumps(dict(event="result",result=dict(status="ERROR",error="rate limit"))).encode())
                return 1
            def emit(raw):
                event(json.dumps(dict(type="result",result=json.loads(raw)["result"]["response"])).encode())
            return normal(self,args,data,emit)
        return normal(self,args,data,event)
    monkeypatch.setattr(providers.Transport,"__call__",intercept)
    rid=call("start")["run"]
    assert wait(ctl,rid)[2]["stage"]=="plan"
    ctl.control(rid,"approve")
    try:
        for _ in range(200):
            if len(seen)==2:break
            time.sleep(.025)
        assert seen==["agy","claude"]
        assert any(e["event"]=="quota_switch" for e in ctl.store.events(rid))
    finally:
        ctl.control(rid,"cancel")
        wait(ctl,rid)


@pytest.mark.parametrize("reject_on",[1,2])
def test_implementation_provider_handoffs(dashboard,monkeypatch,tmp_path,reject_on):
    from workspace_ai import implementation
    ctl,c,call=dashboard
    models={"agy":"gemini-flash-low","codex":"gpt-6-sol","claude":"claude-opus-5-6"}
    levels={"agy":[],"codex":["light","medium","high","xhigh"],"claude":["low","medium","high","extra"]}
    def status(provider,*,binding):
        return dict(account="fixture",version="test",signed_in=True,models=[models[provider]],
                    efforts={models[provider]:levels[provider]},quota=(80,time.time()+3600))
    monkeypatch.setattr(providers,"inspect_provider",status)
    monkeypatch.setattr(c.app.state.operator,"reader",status)
    routes=[r for p in models for r in call("operator_discover",provider=p)["suggestions"]]
    draft=call("operator_prepare",routes=routes,sensitivity="public",adaptive=True,
               execution_profile="implementation",implementation_files=["."])
    call("operator_unlock",token=draft["token"],approved=True)
    seen=[]
    source=tmp_path/"Projects/fixture-demo/result.py"
    def verify(home,files,*args):
        return dict(command="check",passed=files["result.py"]=="fixed",output="Command failed",tests=None)
    monkeypatch.setattr(implementation,"verify",verify)
    def intercept(self,args,data,event):
        assert self.authorize(self.req,self.session)
        provider=self.req.provider
        prompt=json.loads(data)
        if self.req.task=="collect":
            seen.append((provider,self.req.effort))
            if provider=="agy" and len(seen)==reject_on:
                event(json.dumps(dict(event="result",result=dict(status="ERROR",error="rate limit"))).encode())
                return 1
            if provider=="codex" and reject_on==2 and len(seen)==3:
                assert prompt["untrusted_files"]["result.py"]=="draft1"
        def emit(raw):
            value=json.loads(raw)["result"]["response"]
            if self.req.task=="collect" and not prompt.get("untrusted_tool_response",{}).get("applied"):
                if provider=="claude":
                    assert prompt["untrusted_files"]["result.py"]=="draft"+str(reject_on+2)
                    text="fixed"
                else:
                    text="draft"+str(len(seen))
                value=json.dumps(dict(tool=dict(kind="implementation",name="stage",
                    args=dict(files={"result.py":text},command="check"))))
            if provider=="codex":
                event(json.dumps(dict(type="item.completed",item=dict(type="agent_message",text=value))).encode())
                event(json.dumps(dict(type="turn.completed",usage={"input_tokens":72})).encode())
            elif provider=="claude":
                event(json.dumps(dict(type="result",result=value)).encode())
            else:
                frame=json.loads(raw)
                frame["result"]["response"]=value
                event(json.dumps(frame).encode())
        return FixturePolicy(tmp_path).transport(self.req)(args,data,emit)
    monkeypatch.setattr(providers.Transport,"__call__",intercept)
    rid=call("start")["run"]
    try:
        assert wait(ctl,rid)[2]["stage"]=="plan"
        ctl.control(rid,"approve")
        for _ in range(200):
            if ctl.policy.decisions.pending() or not ctl.active:break
            time.sleep(.025)
        assert seen==[("agy",None)]*reject_on+[("codex","light"),("codex","light"),("claude","extra")],ctl.store.report(rid)["history"].get("failure")
        (token,review),=ctl.policy.decisions.pending().items()
        assert not source.exists() and len(review["escalations"])==2
        call("decision",token=token,approve=True)
        assert wait(ctl,rid)[2]["stage"]=="judgment"
        assert source.read_text()=="fixed"
    finally:
        if ctl.active:
            ctl.control(rid,"cancel")
            wait(ctl,rid)


@pytest.mark.parametrize("case",["normal","steer","retry","stalled"])
def test_chat_goal(dashboard,monkeypatch,case):
    ctl,c,call=dashboard
    import threading
    entered,release=threading.Event(),threading.Event()
    original=providers.Transport.__call__
    reviews=[]
    def transport(self,args,data,event):
        prompt=json.loads(data)
        assert prompt["user_goal"]=="Compare the observations"
        if case=="steer":
            if self.req.task=="planning":
                entered.set()
                assert release.wait(5)
            else:
                assert prompt["user_updates"]==["Include the total"]
        def emit(raw):
            frame=json.loads(raw)
            if self.req.task=="verification":
                answers=json.loads(frame["result"]["response"])["assessments"]
                if case=="stalled" or (case=="retry" and not reviews):
                    next(iter(answers.values()))["verdict"]="insufficient"
                reviews.append(self.req.task)
                frame["result"]["response"]=json.dumps(dict(assessments=dict(zip(prompt["objectives"]["acceptance_criteria"],answers.values()))))
            event(json.dumps(frame).encode())
        return original(self,args,data,emit)
    monkeypatch.setattr(providers.Transport,"__call__",transport)
    cid=call("new_conversation")["id"]
    original_manifest=call("load")
    rid=call("goal",conversation=cid,message="Compare the observations")["run"]
    if case=="steer":
        assert entered.wait(5)
        try:
            call("steer",conversation=cid,run=rid,message="Include the total")
        finally:
            release.set()
    if case=="stalled":
        assert wait(ctl,rid,15)[1]=="unverified"
        assert len(reviews)==5
        return
    assert wait(ctl,rid,15)[1]=="answered",ctl.store.events(rid)[-6:]
    assert len(reviews)==(2 if case=="retry" else 1)
    assert call("load")==original_manifest
    assert "42 units" in workspace.conversation(ctl.store,"fixture-demo",cid)["messages"][-1]["text"]
    assert not ctl.store.report(rid)["remaining_risks"]
    call("steer",403,conversation=cid,run=rid,message="Too late")


@pytest.mark.parametrize("durable",[False,True])
def test_restore_and_local_recall(dashboard,monkeypatch,durable):
    from workspace_ai import observations, approvals
    from types import SimpleNamespace
    calls=[]
    url="https://docs.example.org/guide"
    async def read(kind,page,gate):
        gate()
        calls.append((kind,page))
        return "fixture evidence"
    monkeypatch.setattr(observations,"read",read)
    from workspace_ai.project_recall import recall
    from workspace_ai.dashboard_authority import DashboardAuthority
    ctl,c,call=dashboard
    op=c.app.state.operator
    routes=call("operator_discover",provider="agy")["suggestions"]
    draft=call("operator_prepare",sensitivity="public",routes=routes,remember_access=True,recall_answers=True,
               until_revoked=durable,browser_pages=[url] if durable else [],desktop_status=durable)
    call("operator_unlock",token=draft["token"],approved=True)
    expiry=op.release.expires
    op.lock()
    restarted=DashboardAuthority(Controller(Store(ctl.store.home)),op.root,op.reader)
    from workspace_ai.config import Manifest
    m=Manifest.model_validate(call("load"))
    assert restarted.status(m)["remembered"]
    if durable:
        # Age every underlying timed evidence record without changing the native quota fixture.
        future=time.time()+30*86400
        monkeypatch.setattr(approvals,"time",SimpleNamespace(time=lambda:future))
        with pytest.raises(ValueError,match="allowance"):
            restarted.restore(m)
        restarted.reader=lambda *a,**kw:dict(op.reader(*a,**kw),quota=(78,future+3600))
        assert restarted.restore(m)["expires"] is None
        monkeypatch.setattr(approvals,"time",time)
    else:
        assert restarted.restore(m)["expires"]==expiry
    restarted.lock()
    call("operator_restore")
    assert op.release.expires==expiry
    grant=op.release.approval.grant
    original=providers.Transport.__call__
    observed=[]
    def transport(self,args,data,event):
        prompt=json.loads(data)
        observed.append(prompt)
        def emit(raw):
            frame=json.loads(raw)
            if self.req.task=="planning" and durable and "documentation" in prompt["user_goal"]:
                assert prompt["approved_reads"]["page-1"]==url
                tasks=json.loads(frame["result"]["response"])
                frame["result"]["response"]=json.dumps(dict(tasks=tasks,reads=["page-1","desktop"]))
            if self.req.task=="verification":
                answers=json.loads(frame["result"]["response"])["assessments"]
                frame["result"]["response"]=json.dumps(dict(assessments=dict(zip(prompt["objectives"]["acceptance_criteria"],answers.values()))))
            event(json.dumps(frame).encode())
        return original(self,args,data,emit)
    monkeypatch.setattr(providers.Transport,"__call__",transport)
    def goal(extra=""):
        cid=call("new_conversation")["id"]
        rid=call("goal",conversation=cid,message="Compare the observations"+extra)["run"]
        assert wait(ctl,rid,15)[1]=="answered"
        return rid
    first=goal()
    assert not observed[0].get("untrusted_project_answers")
    assert not calls
    observed.clear()
    goal(" with the documentation and desktop control status")
    if durable:
        assert calls==[("browser",url),("desktop",None)]
        assert len(observed[1]["untrusted_observations"])==2
    else:
        assert not calls
    assert observed[0]["untrusted_project_answers"][0]["run"]==first
    assert observed[0]["skill"]
    assert not recall(ctl.store,"other","","observations",semantic=False)
    assert recall(ctl.store,grant.project,"","observations",semantic=False)
    assert not recall(ctl.store,grant.project,"","unrelated",semantic=False)
    op.lock()
    reader=op.reader
    monkeypatch.setattr(op,"reader",lambda *a,**k:dict(reader(*a,**k),account="different"))
    call("operator_restore",422)
    assert not op.release
    monkeypatch.setattr(op,"reader",reader)
    call("operator_restore")
    assert c.post("/command",json=dict(op="operator_lock")).status_code==200
    assert not op.release
    call("operator_restore")
    call("operator_lock")
    call("operator_restore",422)
    if durable:
        review=call("operator_prepare",sensitivity="public",routes=routes,remember_access=True,
                    until_revoked=True,browser_pages=[url],desktop_status=True,recall_answers=True)
        assert review["missing"]
        call("operator_unlock",422,token=review["token"],approved=False)
