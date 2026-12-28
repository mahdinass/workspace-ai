"""End-to-end planner, handoff, review and stale HTTP approvals with synthetic streams."""
import json
from fastapi.testclient import TestClient
from test_controller import Fixture,config,wait
from workspace_ai.console import application,PORT
from workspace_ai.control import Controller,Store


class Team(Fixture):
    def checks(self,m):
        return {}

    def candidates(self,m):
        return [super().candidates(m)[0].model_copy(update={"capabilities":["general","verification"]})]

    def transport(self,req,*args):
        def send(argv,raw,emit):
            data=json.loads(raw)
            if req.task=="planning":
                response=json.dumps([dict(id="one",role="researcher",objective="collect",capability="general"),
                    dict(id="two",role="analyst",objective="combine",capability="general",needs=["one"])])
            elif req.task=="verification":
                assert data["handoff"]=={"one":"first observation","two":"second observation"}
                response=json.dumps(dict(task="verification",assessments={
                    c:dict(verdict="supported",reason="Both observations agree",
                           checks=[dict(excerpt=q,evaluation="Observation agrees with the witness")])
                    for c,q in (("a","first observation"),("b","second observation"))}))
            elif req.task=="one":
                response=json.dumps(dict(task=req.task,deliverable="first observation",artifacts=["ref.md"],evidence=["ref.md"]))
            else:
                assert data["handoff"]=={"one":"first observation"}
                response=json.dumps(dict(task=req.task,deliverable="second observation",links=data["handoff"]))
            emit(json.dumps({"event":"result","result":{"status":"SUCCESS","response":response}}).encode())
            return 0
        return send


def test_team(tmp_path):
    (tmp_path/"ref.md").write_text("evidence")
    m=config()
    m=m.model_copy(update={"objectives":m.objectives.model_copy(update={"acceptance_criteria":["a","b"]})})
    ctl=Controller(Store(tmp_path),Team(tmp_path))
    rid=ctl.begin(m)
    stage=wait(ctl,rid)[2]
    assert stage["stage"]=="plan"
    with TestClient(application("local",ctl),base_url=f"http://127.0.0.1:{PORT}") as client:
        client.headers["authorization"]="Bearer local"
        payload=dict(op="control",run=rid,action="approve",ticket=stage["ticket"])
        assert client.post("/command",json=payload).status_code==200
        assert wait(ctl,rid)[2]["stage"]=="judgment"
        assert client.post("/command",json=payload).status_code==403
        for expected in ("judgment","accept"):
            stage=wait(ctl,rid)[2]
            assert stage["stage"]==expected
            payload["ticket"]=stage["ticket"]
            assert client.post("/command",json=payload).status_code==200
        assert wait(ctl,rid)[1]=="accepted"
        report=client.post("/command",json={"op":"report","run":rid}).json()
        assert len(report["usage"])==4
        assert report["history"]["result"][1]["artifacts"]==["ref.md"]
        assert report["criteria"]=={"a":"passed","b":"passed"}
