import asyncio
from types import SimpleNamespace
from contextlib import asynccontextmanager
import pytest
from workspace_ai import tools
from workspace_ai.broker import Broker
from workspace_ai.control import Stop,LockedPolicy
from test_controller import config


@pytest.mark.parametrize("name,args",[
    ("browser_snapshot",{"filename":"out.txt"}),("Snapshot",{"save_path":"out.txt"}),
    ("ControlStatus",{"release":True}),("Type",{"text":"x\n"}),
    ("browser_type",{"target":"t","text":"x","submit":True})])
def test_hidden_effects(name,args):
    with pytest.raises(PermissionError):
        tools.check_args(name,args)


def test_cancel_inflight(monkeypatch,tmp_path):
    started=asyncio.Event()
    @asynccontextmanager
    async def session(kind):
        async def call(name,arguments):
            started.set()
            await asyncio.sleep(30)
        yield SimpleNamespace(call_tool=call)
    monkeypatch.setattr(tools,"HOME",tmp_path)
    monkeypatch.setattr(tools,"session",session)
    async def exercise():
        worker=tools.Supervised()
        worker.stopped=False
        async def approved(*args):
            return True
        m=SimpleNamespace(permissions=SimpleNamespace(desktop=True),
                          capabilities=SimpleNamespace(tools=["desktop"],mcp_servers=["windows-mcp"]))
        job=asyncio.create_task(worker.action(m,"desktop","Move",{},approved))
        await asyncio.wait_for(started.wait(),1)
        worker.stop()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(job,1)
        with tools.lease(tmp_path/"desktop.lock"):
            assert worker.active is None
    asyncio.run(exercise())


def test_sequence(monkeypatch,tmp_path):
    from workspace_ai import broker
    called=[]
    @asynccontextmanager
    async def session(kind):
        async def call(name,arguments):
            called.append(name)
            return SimpleNamespace(is_error=False,content=[SimpleNamespace(type="text",text="fixture")])
        yield SimpleNamespace(call_tool=call)
    class Queue:
        def request(self,data,stop,timeout):
            called.append("approved")
    monkeypatch.setattr(broker,"HOME",tmp_path)
    monkeypatch.setattr(broker,"session",session)
    m=config()
    m=m.model_copy(update={"permissions":m.permissions.model_copy(update={"browser":True,"external_services":["unit.example"]})})
    policy=LockedPolicy()
    policy.origins={"unit.example"}
    rt=SimpleNamespace(m=m,rid="unit",policy=policy,stop=Stop())
    req=dict(kind="browser",name="sequence",args=dict(steps=[
        dict(name="browser_navigate",args={"url":"https://unit.example/"}),dict(name="browser_snapshot",args={})]))
    with pytest.raises(PermissionError):
        Broker(Queue(),rt).invoke("t",req)
    rt.m=m.model_copy(update={"capabilities":m.capabilities.model_copy(update={"tools":["browser"],"mcp_servers":["windows-mcp"]})})
    with pytest.raises(PermissionError):
        Broker(Queue(),rt).invoke("t",req)
    assert not called
    rt.m=m.model_copy(update={"capabilities":m.capabilities.model_copy(update={"tools":["browser"],"mcp_servers":["playwright"]})})
    assert Broker(Queue(),rt).invoke("t",req)=="fixture"
    assert called==["approved","browser_navigate","approved","browser_snapshot","approved"]
