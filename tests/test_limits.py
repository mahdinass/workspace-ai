"""Negative and failure-path tests using exclusively temporary ledgers."""
import asyncio
import json
import threading
import time
import pytest
from fastapi.testclient import TestClient
from workspace_ai.console import application,PORT
from workspace_ai.control import Controller,Store,Stop,OperatorPolicy,Runtime
from workspace_ai.broker import Decisions,resolve
from workspace_ai.resources import heavy,backup
from workspace_ai.adapters import execute,Request
from workspace_ai.graph import Candidate
from workspace_ai.config import Limits,Manifest
from workspace_ai.state import Ledger
from workspace_ai.governance import Governor


def test_budget_and_history(tmp_path):
    store=Store(tmp_path)
    limits=Limits(project_runs=4,task_runs=1,provider_runs={"agy":1})
    store.charge("r","a","agy",limits)
    with pytest.raises(BlockingIOError):
        store.charge("r","a","codex",limits)
    with pytest.raises(BlockingIOError):
        store.charge("r","b","agy",limits)
    with heavy(tmp_path,1):
        with pytest.raises(BlockingIOError):
            with heavy(tmp_path,1):
                pytest.fail()
    reg=Governor(store.ledger,limits)
    for i in range(10):
        assert not store.propose("lab","data")
        store.ledger.claim(str(i),"project","r")
        with store.ledger.transaction() as db:
            db.execute("INSERT INTO metrics(operation,domain,category,complexity,role,provider,actual,duration) VALUES(?,?,?,?,?,?,?,?)",
                       (str(i),"lab","data",2,"researcher","agy","fixture",1.2))
        reg.assess(str(i),i>0)
    choice=store.propose("lab","data")[0]
    assert choice["quality"]==.9 and not store.propose("finance","data")
    store.promote("lab",choice,"reviewed")
    assert store.preference("lab")==choice
    store.promote("lab",{},"withdrawn")
    assert not store.preference("lab")
    store.rollback("lab",1,"verified rollback")
    assert store.preference("lab")==choice and len(store.history("lab"))==3
    with pytest.raises(ValueError):
        store.rollback("other",1,"unrelated")
    assert len(Ledger(backup(tmp_path)/"operations.sqlite").pending())==10


def test_decision_cancel():
    q=Decisions()
    stop=Stop()
    cancelled=threading.Event()
    def wait():
        with pytest.raises(InterruptedError):
            q.request({"test":True},stop,2)
        cancelled.set()
    t=threading.Thread(target=wait)
    t.start()
    stop.change("cancel")
    t.join(1)
    assert cancelled.is_set() and q.pending()=={}


def test_quota():
    def fail(args,data,emit):
        emit(b'{"type":"error","error":{"message":"usage limit reached"}}')
    out=execute(Request(provider="codex",project="p",run="r",task="t"),"unit",transport=fail)
    assert out.status=="blocked" and out.errors==["quota_exhausted"] and out.usage is None


def test_access(tmp_path):
    for name in [".env.txt","secrets/x.md","other/x.md"]:
        with pytest.raises(PermissionError):
            resolve(tmp_path,name,["approved"])
    with pytest.raises(PermissionError):
        resolve(tmp_path,"secrets/test.txt",["."])


def test_console_negative(tmp_path,monkeypatch):
    from workspace_ai import api
    template=tmp_path/"_system/templates/project/PROJECT.yaml"
    template.parent.mkdir(parents=True)
    template.write_bytes((api.ROOT/"_system/templates/project/PROJECT.yaml").read_bytes())
    (tmp_path/"_system/PROJECT_REGISTRY.yaml").write_text('{"projects":{}}')
    monkeypatch.setattr(api,"ROOT",tmp_path)
    store=Store(tmp_path)
    app=application("pass",Controller(store))
    with TestClient(app,base_url=f"http://127.0.0.1:{PORT}") as client:
        assert client.get("/operations").status_code==401
        client.headers["authorization"]="Bearer pass"
        assert client.get("/operations").json()["runs"]==[]
        assert client.get("/template").json()["schema_version"]==2
        assert client.post("/command",json={"op":"start","project":"absent-fixture"}).status_code==403
        assert client.post("/command",json={"op":"emergency"}).json()["signal"]=="cancel"
        assert store.summary()==[]


def test_scoped_policy(tmp_path):
    m=Manifest(project={"id":"p","name":"test","domain":"unit"},
        objectives={"problem_definition":"x","desired_outcome":"y","acceptance_criteria":["q"]},
        classification={"agent_access":"reviewed","sensitivity":"internal"},
        resources={"models":["a"]},capabilities={"agents":["codex"]})
    c=Candidate(provider="codex",available=True,capacity=2,model="a",capabilities=["data"])
    policy=OperatorPolicy(m,[c],time.time()+30,lambda req:{},{})
    req=Request(project="p",run="r",task="t",model="a",provider="codex")
    assert policy.candidates(m)==[c]
    with pytest.raises(PermissionError):
        policy.transport(req,m,threading.Event(),2,"not-owned")
    with pytest.raises(PermissionError):
        policy.transport(req,m,threading.Event(),2,None)
    policy.expires=0
    assert not policy.candidates(m)
