import hashlib
import pytest
from test_controller import config,Fixture
from workspace_ai.context import Proposal
from workspace_ai.control import Runtime,Store,Request,Task,Stop
from workspace_ai.memory import Memory


def test_scoped_retention(tmp_path):
    m=config()
    m=m.model_copy(update={"classification":m.classification.model_copy(
        update={"sensitivity":"internal","agent_access":"reviewed"})})
    file=tmp_path/"proof.md"
    file.write_bytes(b"measured")
    class Policy(Fixture):
        def scopes(self,m):
            return {"project"}
        def checks(self,m):
            return {"proof":{"proof.md":hashlib.sha256(b"measured").hexdigest()}}
        @property
        def decisions(self):
            return self
        def request(self,detail,*args):
            raise PermissionError("review")
    saved=[]
    policy=Policy(tmp_path)
    rt=Runtime(Store(tmp_path),policy,"a"*32,m,Stop())
    rt.memory=Memory(m,{"project"},lambda op,bank,data:saved.append(data))
    req=Request(project="p",task="t",provider="agy",model="v.1",run=rt.rid)
    task=Task(id="t",role="researcher",capability="general",objective="test")
    def submit(kind,content,flag=False):
        rt.submit_memory(req,task,Proposal(scope="project",knowledge_type=kind,content=content,
            confidence=.9,references=["proof.md"],sensitive=flag))
    submit("hypothesis","test hypothesis")
    submit("verified","claimed outcome")
    assert '"status":"hypothesis"' in saved[0] and '"status":"claim"' in saved[1]
    for body,flag in [("patient identifier",False),("test",True)]:
        with pytest.raises(PermissionError,match="review"):
            submit("note",body,flag)
    rt.retain_verified()
    assert len(saved)==3 and '"status":"verified"' in saved[-1] and "claimed outcome" not in saved[-1]
    file.write_bytes(b"changed")
    rt.retain_verified()
    assert len(saved)==3
