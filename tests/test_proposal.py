import hashlib
import json
import os
import uuid
import pytest
from pydantic import ValidationError
from workspace_ai.context import Proposal
from workspace_ai.memory import Memory,local
from workspace_ai.control import Runtime,Store,Stop,Request,Task
from test_controller import config,Fixture


class Agent(Fixture):
    count=0
    def scopes(self,m):
        return {"project"}
    def transport(self,*args):
        def send(argv,raw,emit):
            self.count+=1
            payload=dict(task="t",evidence=["proof.md"],deliverable="Railway tracks observed",memory=dict(scope="project",knowledge_type="observation",
                content="A train travels on steel rails.",confidence=.8,references=["proof.md"],
                entities=[dict(kind="vehicle",name="train")]))
            emit(json.dumps(dict(event="result",result=dict(status="SUCCESS",response=json.dumps(payload)))).encode())
            return 0
        return send


def test_structured(tmp_path):
    real=os.environ.get("WORKSPACE_MEMORY_REHEARSAL")=="1"
    prefix="offline-"+uuid.uuid4().hex+"-"
    records={}
    def driver(op,bank,text):
        if real:
            return local(op,prefix+bank,text,rehearsal=True)
        if op=="retain":
            records[bank]=[text]
            return "receipt"
        return records.get(bank,[])
    proof=tmp_path/"proof.md"
    proof.write_bytes(b"observed")
    class Review:
        def request(self,details,*args):
            assert details["record"]["status"]=="claim"
            assert details["record"]["references"][0]["sha256"]==hashlib.sha256(b"observed").hexdigest()
    policy=Agent(tmp_path)
    policy.decisions=Review()
    m=config()
    rt=Runtime(Store(tmp_path),policy,"unit",m,Stop())
    from workspace_ai.governance import Governor
    Governor(rt.store.ledger,policy.limits)
    rt.memory=Memory(m,{"project"},driver)
    req=Request(project="p",task="t",provider="agy",model="v.1",run="unit")
    task=Task(id="t",role="researcher",capability="general",objective="railroad tracks")
    assert rt.worker(req,task,{}).summary=="Railway tracks observed" and policy.count==1
    item=Memory(m,{"project"},driver).search("Which vehicle rides on rails?")[0]
    assert item["entities"]==[dict(kind="vehicle",name="train")]
    assert item["source"]=="run/unit/task/t" and item["author"]=="agy/researcher"
    assert item["references"][0]["sha256"]==hashlib.sha256(b"observed").hexdigest()
    proposal=dict(scope="project",content="text",confidence=.2,references=["proof.md"],knowledge_type="unit")
    for bad in [dict(status="verified"),dict(scope="global"),dict(references=[]),dict(entities=[{"name":"a"}])]:
        with pytest.raises(ValidationError):
            Proposal.model_validate({**proposal,**bad})
    class Change:
        def request(self,*args):
            proof.write_bytes(b"changed")
    policy.decisions=Change()
    with pytest.raises(PermissionError):
        rt.submit_memory(req,task,Proposal(**proposal))
    with pytest.raises((PermissionError,ValueError)):
        rt.submit_memory(req,task,Proposal(**{**proposal,"references":["../proof.md"]}))
