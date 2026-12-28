"""Run read-only smoke calls through the same approval path used by the controller."""
from workspace_ai.broker import Broker
from workspace_ai.config import Manifest
from workspace_ai.control import LockedPolicy,Stop
from types import SimpleNamespace


class ReadOnly:
    calls=0
    def request(self,details,stop,timeout):
        if "forward" not in details:
            if (details["kind"],details["name"],details["args"]) not in (
                ("desktop","ControlStatus",{}),("browser","browser_snapshot",{})):
                raise PermissionError
        self.calls+=1


m=Manifest(project=dict(id="unit",domain="testing",name="fixture"),
    objectives=dict(problem_definition="test",desired_outcome="test",acceptance_criteria=["status"]),
    permissions=dict(browser=True,desktop=True,external_services=["invalid.example"]))
queue=ReadOnly()
rt=SimpleNamespace(m=m,rid="unit",policy=LockedPolicy(),stop=Stop())
for kind,name in [("desktop","ControlStatus"),("browser","browser_snapshot")]:
    output=Broker(queue,rt).invoke("check",dict(kind=kind,name=name,args={}))
    assert isinstance(output,str) and output.strip()
    print(kind,"supervised read-only broker passed")
assert queue.calls==4
