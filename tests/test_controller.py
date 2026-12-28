import json
import threading
import time
from pathlib import Path
import pytest
from workspace_ai.providers import environment, frame, Transport
from workspace_ai.control import Controller, Store, LockedPolicy, Candidate, Manifest, Limits
from workspace_ai.memory import Memory
from workspace_ai.adapters import execute,Request
from workspace_ai.context import MemoryItem
from datetime import datetime,timezone


def config(mode="GUIDED"):
    return Manifest(project=dict(id="p",domain="unit",name="unit"),
        objectives=dict(problem_definition="a",desired_outcome="b",acceptance_criteria=["proof"]),
        memory=dict(project_scope=True),execution=dict(autonomy=mode))


class Fixture(LockedPolicy):
    limits=Limits(free_ram_mib=0)
    def __init__(self,tmp):
        self.tmp=tmp
    def candidates(self,m):
        return [Candidate(provider="agy",model="v.1",available=True,capacity=3,capabilities=["general"])]
    def folder(self,m):
        return self.tmp
    def checks(self,m):
        from hashlib import sha256
        return {"proof":{"witness":sha256(b"test").hexdigest()}}
    def transport(self,*unused):
        def send(args,data,emit):
            assert json.loads(data)["assignment"]["role"]=="implementer"
            reply=json.dumps(dict(task="criterion-0",deliverable="Witness is present"))
            emit(json.dumps(dict(event="result",result=dict(status="SUCCESS",response=reply,usage={"input_tokens":7}))).encode())
            return 0
        return send


def wait(c,rid,timeout=5):
    for _ in range(timeout*100):
        if rid not in c.active:
            return c.store.run(rid)
        time.sleep(.01)
    pytest.fail("thread did not exit")


def test_restart_controller(tmp_path):
    store=Store(tmp_path)
    (tmp_path/"witness").write_bytes(b"test")
    with pytest.raises(PermissionError):
        Controller(store).begin(config())
    c=Controller(store,Fixture(tmp_path))
    rid=c.begin(config())
    assert wait(c,rid)[2]["stage"]=="plan"
    c=Controller(Store(tmp_path),Fixture(tmp_path))
    c.control(rid,"approve")
    assert wait(c,rid)[2]["stage"]=="accept"
    c.control(rid,"approve")
    assert wait(c,rid)[1]=="accepted"
    assert store.usage(rid)[0]["tokens"]["input_tokens"]==7
    with pytest.raises(PermissionError):
        c.control(rid,"approve")


def test_transport_session_and_secret_filter(monkeypatch,tmp_path):
    monkeypatch.setenv("PGPASSWORD","never")
    monkeypatch.setenv("ANTHROPIC_API_KEY","never")
    assert not {"PGPASSWORD","ANTHROPIC_API_KEY"}.intersection(environment())
    for p in ("codex","claude","agy"):
        req=Request(project="p",task="t",run="r",provider=p,model="model.1")
        def transport(args,data,emit):
            argv,payload=frame(p,args,data,"session-id")
            assert "session-id" in argv and not any("bypass" in v for v in argv)
            if p=="agy":
                assert json.loads(payload)["message"]["content"]=="text"
            return 1
        assert execute(req,"text",transport=transport).status=="failed"
        gated=Transport(req,tmp_path,lambda *_:False,threading.Event(),2)
        assert execute(req,"text",transport=gated).errors==["PermissionError"]


def test_semantic_grants():
    stored={}
    def driver(op,bank,value):
        if op=="retain":
            stored[bank]=[value]
            return "ref"
        return stored.get(bank,[])
    m=Memory(config(),{"project"},driver)
    item=MemoryItem(project="p",domain="unit",task_type="docs",scope="project",
         knowledge_type="claim",author="human",confidence=.9,status="human",
         validity="active",source="ref",created=datetime.now(timezone.utc),content="railroad")
    with pytest.raises(PermissionError):
        m.retain(item)
    m.retain(item,approved=True)
    assert m.search("train")[0]["source"]=="ref"
    assert not Memory(config(),set(),driver).search("train")
