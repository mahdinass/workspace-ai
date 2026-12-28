import pytest
from workspace_ai.governance import Governor
from workspace_ai.control import Store,Limits,Runtime,Stop
from workspace_ai.broker import Broker
from test_controller import Fixture,config


def test_observations(tmp_path):
    s=Store(tmp_path)
    gov=Governor(s.ledger,Limits())
    for i in range(10):
        assert not s.lessons("lab","general")
        rid=str(i)
        assert s.ledger.claim(rid,"p",rid)
        with s.ledger.transaction() as db:
            db.execute("INSERT INTO metrics(operation,domain,category,complexity,role,provider,actual,duration) VALUES(?,?,?,?,?,?,?,?)",
                       (rid,"lab","general",1,"researcher","agy","unit",1.2))
        gov.assess(rid,i>1)
        s.ledger.finish(rid,"completed","1:a")
        for key,detail in [("tool",dict(kind="file",name="read",outcome="returned")),
                           ("assignment",dict(workflow="GUIDED")),("retrieval",dict(chars=100))]:
            s.event(rid,key,dict(sample=rid,task="a",iteration=1,**detail))
    assert not s.lessons("other","general")
    proposal=s.propose("lab","general")[0]
    assert len(proposal["observations"])==3
    assert all(r["quality"]==.8 for r in proposal["observations"])
    s.promote("lab",proposal,"reviewed")
    with pytest.raises(PermissionError):
        s.promote("lab",{**proposal,"quality":1.0},"inflated")


def test_broker_limits(tmp_path):
    class Approvals:
        def request(self,details,stop,timeout):
            assert details["run"]=="r"
    m=config()
    grants=m.permissions.model_copy(update={"terminal":["python-version"],"writable_paths":["."]})
    rt=Runtime(Store(tmp_path),Fixture(tmp_path),"r",m.model_copy(update={"permissions":grants}),Stop())
    broker=Broker(Approvals(),rt)
    assert "Python 3.12" in broker.invoke("task",dict(kind="terminal",name="python-version",args={}))
    request=dict(kind="file",name="create",args=dict(path="output.md",content="review"))
    receipt=broker.invoke("task",request)
    assert receipt["path"]=="output.md"
    with pytest.raises(PermissionError):
        broker.invoke("task",request)
    with pytest.raises(PermissionError):
        broker.invoke("task",{**request,"run":"spoof"})
    assert broker.invoke("task",dict(kind="file",name="read",args=dict(path="output.md")))=="review"
