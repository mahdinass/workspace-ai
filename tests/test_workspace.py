"""Offline v0.2 journeys. All inputs, providers and banks are synthetic."""
import json
import base64
import hashlib
import time
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from workspace_ai import api, console, control, intelligence, workspace
from workspace_ai.config import Manifest, Limits
from workspace_ai.context import MemoryItem
from workspace_ai.control import Candidate, Controller, LockedPolicy, Store
from workspace_ai.memory import Memory
from test_controller import wait


def manifest(pid="fixture-demo"):
    return Manifest(project=dict(id=pid,name="Field notes (offline fixture)",domain="engineering"),
        objectives=dict(problem_definition="Review two synthetic field observations and reconcile their totals.",
                        desired_outcome="A traceable summary with evidence for both observations.",
                        acceptance_criteria=["First observation is supported","Second observation is supported"]),
        execution=dict(autonomy="GUIDED",free_ram_mib=0,project_runs=16),memory=dict(project_scope=True))


class FixturePolicy(LockedPolicy):
    limits=Limits(free_ram_mib=0)

    def __init__(self,root):
        self.root=root

    def folder(self,m):
        return self.root/"Projects"/m.project.id

    def candidates(self,m):
        if m.project.id!="fixture-demo":
            return []
        return [Candidate(provider="agy",model=name,available=True,capacity=3,capabilities=["general","verification"])
                for name in ("fixture-standard","fixture-reasoning")]

    def scopes(self,m):
        return {"project"} if m.project.id=="fixture-demo" else set()

    def transport(self,req,*args):
        def send(argv,raw,emit):
            prompt=json.loads(raw)
            if req.task=="coordinator":
                response=dict(task="coordinator",answer="The fixture observations can be reconciled with a two-task workflow and an independent review.")
                if "untrusted_history" in prompt:
                    response["answer"]+=" I have the bounded conversation context."
            elif req.task=="planning":
                response=[dict(id="collect",role="researcher",objective="Review the first synthetic observation.",capability="general"),
                          dict(id="reconcile",role="synthesizer",objective="Reconcile the second observation.",capability="general",needs=["collect"])]
            elif req.task=="collect":
                if getattr(self,"browser_delay",0):
                    time.sleep(self.browser_delay)
                response=dict(task=req.task,deliverable="First synthetic observation records 17 units.",artifacts=["notes.md"],evidence=["notes.md"])
            elif req.task=="reconcile":
                response=dict(task=req.task,deliverable="Second synthetic observation records 25 units. Combined result is 42 units.",links=prompt["handoff"])
            else:
                response=dict(task="verification",assessments={
                    "First observation is supported":dict(verdict="supported",reason="The first observation is explicit",checks=[dict(handoff="collect",excerpt="17 units",evaluation="The numeric value is explicitly recorded")]),
                    "Second observation is supported":dict(verdict="supported",reason="The second observation was combined correctly",checks=[dict(handoff="reconcile",excerpt="25 units",evaluation="The second value supports the combined result")])})
            emit(json.dumps(dict(event="result",result=dict(status="SUCCESS",response=json.dumps(response),usage={"input_tokens":124,"output_tokens":42}))).encode())
            return 0
        return send


class FixtureMemory(Memory):
    def __init__(self,m,grants):
        def driver(op,bank,text):
            data=[
                ("observation","First observation records 17 units in the synthetic field notes.","fixture/notes",[("measurement","First observation"),("dataset","Field notes"),("concept","Recorded units")]),
                ("observation","Second observation records 25 units in the same synthetic field notes.","fixture/second",[("measurement","Second observation"),("dataset","Field notes"),("concept","Recorded units")]),
                ("finding","Combined synthetic result is 42 units after reconciling both observations.","fixture/combined",[("measurement","First observation"),("measurement","Second observation"),("concept","Combined total")]),
                ("decision","The synthetic investigation keeps each source observation separate for review.","fixture/decision",[("dataset","Field notes"),("concept","Evidence review"),("concept","Recorded units")]),
                ("finding","Independent fixture review linked both source observations to the combined total.","fixture/review",[("concept","Evidence review"),("concept","Combined total"),("concept","Traceability")]),
                ("note","Traceability is demonstrated by the observed field notes and the recorded review.","fixture/trace",[("concept","Traceability"),("dataset","Field notes"),("concept","Evidence review")]),
            ]
            rows=[]
            first_ref=dict(path="notes.md",sha256=hashlib.sha256(b"Synthetic field observation: 17 units.").hexdigest())
            second_ref=dict(path="second.md",sha256=hashlib.sha256(b"Synthetic field observation: 25 units.").hexdigest())
            references={"fixture/notes":[first_ref],"fixture/second":[second_ref],"fixture/combined":[first_ref,second_ref],"fixture/review":[first_ref,second_ref]}
            for kind,content,source,entities in data:
                item=MemoryItem(scope="project",project=m.project.id,domain=m.project.domain,task_type="research",
                    knowledge_type=kind,source=source,author="fixture operator",created=datetime.now(timezone.utc),
                    confidence=1.0,status="observed",validity="active",content=content,
                    entities=[dict(kind=entity_kind,name=name) for entity_kind,name in entities],references=references.get(source,[]))
                rows.append(item.model_dump_json())
            return rows if op=="recall" else "fixture-memory"
        super().__init__(m,grants,driver)


def provider_fixture(name):
    result=intelligence.blank(name)
    result.update(signed_in=name!="claude",version="Offline fixture",plan="Fixture subscription" if name!="claude" else None,
                  retrieved=time.time(),source="Synthetic metadata fixture",health="available" if name!="claude" else "signed out",
                  note="Offline fixture observation. No live provider was contacted.")
    if name=="agy":
        result["models"]=[dict(id="fixture-standard",name="Fixture Standard",efforts=["low","medium"],included=None),dict(id="fixture-reasoning",name="Fixture Reasoning",efforts=["high"],included=None)]
        result["windows"]=[intelligence.window("Gemini models","Five hour",27,None,300,time.time()+3600,"Fixture"),intelligence.window("Claude and GPT models","Weekly",61,None,10080,time.time()+86400,"Fixture")]
    if name=="codex":
        result["models"]=[dict(id="fixture-codex",name="Fixture Codex",efforts=["medium","high"],included=None)]
        result["windows"]=[intelligence.window("Codex","Primary",42,None,300,time.time()+3600,"Fixture"),intelligence.window("Codex","Secondary",None,None,10080,None,"Fixture")]
    return result


def prepare(root,patch):
    system=root/"_system"
    template=system/"templates/project"
    template.mkdir(parents=True)
    (root/"Projects").mkdir()
    for name in ("AGENTS.md","README.md","OBJECTIVES.md"):
        (template/name).write_text("Synthetic offline fixture",encoding="utf8")
    (template/"PROJECT.yaml").write_text(manifest().model_dump_json(),encoding="utf8")
    (system/"PROJECT_REGISTRY.yaml").write_text('{"projects":{}}',encoding="utf8")
    (system/"TOOL_REGISTRY.yaml").write_text('{"tools":{}}',encoding="utf8")
    patch(api,"ROOT",root);patch(api,"STATE",root)
    original=console.status
    patch(console,"status",lambda:original(root,root))
    patch(control,"Memory",FixtureMemory);patch(api,"Memory",FixtureMemory)
    store=Store(root)
    control.create_project(root,root,manifest())
    (root/"Projects/fixture-demo/notes.md").write_text("Synthetic field observation: 17 units.",encoding="utf8")
    (root/"Projects/fixture-demo/second.md").write_text("Synthetic field observation: 25 units.",encoding="utf8")
    return Controller(store,FixturePolicy(root))


def test_workspace_journey(tmp_path,monkeypatch):
    ctl=prepare(tmp_path,monkeypatch.setattr)
    base=f"http://127.0.0.1:{console.PORT}"
    with TestClient(console.application("fixture",ctl,provider_reader=provider_fixture),base_url=base) as client:
        assert client.get("/workspace?pid=fixture-demo").status_code==401
        assert client.get("/advanced").status_code==200
        client.headers["Authorization"]="Bearer fixture"
        def call(op,**kw):
            response=client.post("/command",json=dict(op=op,**kw))
            assert response.status_code==200,(response.text,[ctl.store.events(r["id"]) for r in ctl.store.summary()])
            return response.json()
        project="fixture-demo"
        first=call("new_conversation",project=project,title="First chat")["id"]
        second=call("new_conversation",project=project,title="Second chat")["id"]
        call("routing",project=project,routing={"mode":"preferred","roles":{"coordinator":["agy","fixture-reasoning"]}})
        chat=call("chat",project=project,conversation=first,message="Review these notes",attachments=["README.md"])
        assert ctl.store.events(chat["run"])[-1]["event"]=="result"
        assert ctl.store.report(chat["run"])["history"]["result"][0]["request"]["model"]=="fixture-reasoning"
        assert len(client.get(f"/workspace?pid={project}&cid={first}").json()["conversation"]["messages"])==2
        assert client.get(f"/workspace?pid={project}&cid={second}").json()["conversation"]["messages"]==[]
        manual={role:["agy","fixture-standard"] for role in workspace.ROLES}
        call("routing",project=project,routing={"mode":"manual","roles":manual})
        other_chat=call("chat",project=project,conversation=second,message="Inspect a separate conversation")
        assert ctl.store.report(other_chat["run"])["history"]["result"][0]["request"]["model"]=="fixture-standard"
        call("routing",project=project,routing={"mode":"adaptive","roles":{}})
        call("create",manifest=manifest("other").model_dump(),confirm="other")
        assert client.get(f"/workspace?pid=other&cid={first}").status_code==404
        assert client.post("/command",json=dict(op="routing",project=project,routing={"mode":"manual","roles":{}})).status_code==422
        assert client.post("/command",json=dict(op="routing",project=project,routing={"mode":"preferred","roles":{"coordinator":["codex","unapproved"]}})).status_code==403
        assert client.post("/command",json=dict(op="chat",project=project,conversation=first,message="Read",attachments=["../other/README.md"])).status_code==403
        assert call("file_preview",project=project,path="README.md")["text"]=="Synthetic offline fixture"
        image=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+T9ZkAAAAASUVORK5CYII=")
        (tmp_path/"Projects/fixture-demo/figure.png").write_bytes(image)
        assert call("file_preview",project=project,path="figure.png")["mime"]=="image/png"
        assert call("file_lookup",project=project,path="figure.png")["attachable"] is False
        run=call("start",project=project,conversation=first)["run"]
        stage=wait(ctl,run)[2];assert stage["stage"]=="plan"
        old=manifest().model_dump()
        revision=dict(op="revise_project",project=project,confirm=project,expected=old,
                      objectives=old["objectives"],constraints=["Use only synthetic evidence"],autonomy="MANUAL")
        assert client.post("/command",json=revision).status_code==403
        for expected in ("plan","judgment","accept"):
            stage=wait(ctl,run)[2];assert stage["stage"]==expected
            call("control",run=run,action="approve",ticket=stage["ticket"])
        assert wait(ctl,run)[1]=="accepted"
        assert client.get(f"/workspace?pid=other&rid={run}").status_code==404
        assert call("file_preview",project=project,path="notes.md",run=run)["text"].startswith("Synthetic")
        assert call("recall",project=project,query="observation")[0]["entities"]
        call("refresh_providers")
        data=client.get(f"/provider-intelligence?pid={project}").json()
        assert data[0]["windows"][1]["remaining_percent"] is None
        assert data[1]["authorized"] and data[1]["freshness"]=="fresh"
        assert data[1]["estimated_context_tokens"]>0
        assert client.post("/command",json=revision).json()["execution"]["autonomy"]=="MANUAL"
        assert ctl.store.run(run)[0].execution.autonomy=="GUIDED"
        assert client.post("/command",json=revision).status_code==403
    reopened=Controller(Store(tmp_path),FixturePolicy(tmp_path))
    assert len(workspace.conversation(reopened.store,"fixture-demo",first)["messages"])==2
    assert reopened.store.run(run)[1]=="accepted"
    assert workspace.run_routing(reopened.store,chat["run"])["mode"]=="preferred"


def test_quota_normalization_and_staleness(tmp_path):
    assert intelligence.agy_json(json.dumps({"response":"Gemini Models\tWeekly Limit Remaining\t0%\t2026-12-23T00:00:00+00:00\nClaude and GPT models\tFive Hour Limit Remaining\t65%"}))[1]["reset"] is None
    assert intelligence.claude_windows({"utilization":0.2,"rateLimitType":"five_hour","resetsAt":time.time()+60})[0]["remaining_percent"]==80
    item=intelligence.blank("codex")
    intelligence.codex({"models":[{"model":"example","supportedReasoningEfforts":[{"reasoningEffort":"high"}]}],"limits":{"rateLimits":{"credits":{"hasCredits":False},"primary":{"usedPercent":0,"windowDurationMins":300,"resetsAt":time.time()+60}},"rateLimitsByLimitId":{"codex":{"primary":{"usedPercent":0}},"other":{"primary":{"usedPercent":100}}}}},item)
    assert [w["remaining_percent"] for w in item["windows"]]==[100,0]
    assert item["models"][0]["included"] is None
    store=Store(tmp_path)
    def earlier(name):
        data=provider_fixture(name);data["retrieved"]=time.time()-3600;return data
    intelligence.refresh(store,["codex"],reader=earlier)
    assert intelligence.status(store)[0]["freshness"]=="stale"
    with store.ledger.transaction() as db:
        db.execute("UPDATE provider_observations SET attempted=0")
    def missing(name):
        raise TimeoutError
    intelligence.refresh(store,["codex"],reader=missing)
    updated=intelligence.status(store)[0]
    assert updated["error"]=="TimeoutError" and updated["windows"][0]["remaining_percent"]==58


def test_provider_cli(tmp_path,monkeypatch,capsys):
    store=Store(tmp_path)
    monkeypatch.setattr(control,"Store",lambda **kwargs:store)
    refresh=intelligence.refresh
    monkeypatch.setattr(intelligence,"refresh",lambda ledger,names:refresh(ledger,names,reader=provider_fixture))
    for command in ("refresh","status","models","usage","doctor"):
        monkeypatch.setattr(sys,"argv",["providers",command,"--provider","codex","--json"])
        intelligence.main()
        result=json.loads(capsys.readouterr().out)
        assert len(result)==1 and result[0]["provider"]=="codex"
    assert result[0]["health"]=="available"
