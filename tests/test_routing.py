import socket
import pytest
from test_controller import config,Fixture,wait
from workspace_ai.control import Store,Controller,Runtime,Stop
from workspace_ai.graph import Task,Candidate
from workspace_ai.data import validate,fetch
from workspace_ai.broker import Broker
from workspace_ai.routing import repair_upgrade


def repair_route(provider,model,tier,efforts):
    return Candidate(provider=provider,model=model,capacity=tier,efforts=efforts,
                     capabilities=["general"],available=True,tools=["implementation"])


@pytest.mark.parametrize("provider",["claude","codex","agy"])
def test_repair_escalation(provider):
    current=repair_route(provider,"worker",1,["low","high"])
    medium=repair_route(provider,"mid",2,["medium"])
    high=repair_route(provider,"strong",3,["low","high"])
    choices=[current,medium,high]
    first=lambda options:options[0]
    assert repair_upgrade(current,"low",choices,first)==(high,"high")
    assert repair_upgrade(high,"high",choices,first) is None
    assert repair_upgrade(current,"low",choices,lambda rows:None if high in rows else rows[0])==(medium,"medium")
    assert repair_upgrade(current,"low",[current],first)==(current,"high")
    assert repair_upgrade(current,"high",[medium],first) is None


def test_repair_fixed_effort_and_boundaries():
    current=repair_route("agy","gemini-flash-low",1,[])
    fixed=repair_route("agy","gemini-pro-xhigh",3,[])
    excluded=[fixed.model_copy(update=update) for update in (
        {"provider":"codex"},{"tools":[]},{"context_chars":100})]
    assert repair_upgrade(current,None,excluded,lambda options:pytest.fail("Outside scope")) is None
    assert repair_upgrade(current,None,[fixed],lambda options:options[0])==(fixed,None)
    assert repair_upgrade(fixed,None,[current],lambda options:options[0]) is None


def test_native_effort_names():
    from workspace_ai.routing import catalog_efforts,fixed_effort
    from workspace_ai.adapters import arguments,Request
    levels=["light","medium","high","xhigh"]
    assert catalog_efforts([dict(model="gpt-6-sol",supportedReasoningEfforts=[
        dict(reasoningEffort=level) for level in levels])])=={"gpt-6-sol":levels}
    for family in ("gemini-helium","gemini-4-neon"):
        for level in ("low","medium","high"):
            assert fixed_effort(family+"-"+level)==level
    for provider,model,effort,native in [("codex","gpt-6-sol","xhigh","xhigh"),("claude","claude-sonnet-5-6","extra","xhigh"),
                                         ("claude","claude-sonnet-5-6","high","high")]:
        args=arguments(Request(project="unit",run="run",task="collect",provider=provider,model=model,effort=effort))
        assert (f'model_reasoning_effort="{effort}"' in args if provider=="codex" else args[args.index("--effort")+1]==native)


def test_private_source(monkeypatch):
    origins={"data.example"}
    for url in ("http://data.example/p","https://data.example@localhost/x","https://data.example/x?y=1"):
        with pytest.raises(PermissionError):
            validate(url,origins)
    monkeypatch.setattr(socket,"getaddrinfo",lambda *a,**kw:[(0,0,0,None,("127.0.0.1",443))])
    with pytest.raises(PermissionError):
        fetch("https://data.example/p",origins)


def test_route_and_action(tmp_path):
    m=config()
    m=m.model_copy(update={"capabilities":m.capabilities.model_copy(update={"tools":["file"]})})
    rt=Runtime(Store(tmp_path),Fixture(tmp_path),"unit",m,Stop())
    task=Task(id="task",role="reviewer",objective="verify",capability="general",
              required_tools=["file"],context_chars=900)
    route=rt.policy.candidates(m)[0]
    assert rt.choose(task,[route]) is None
    route=route.model_copy(update={"tools":["file"]})
    assert rt.choose(task,[route])==route
    assert rt.choose(task,[route.model_copy(update={"context_chars":899})]) is None
    with pytest.raises(PermissionError):
        Broker(None,rt).invoke("task",dict(kind="browser",name="sequence",args={"steps":[]}))


def test_stale_evidence(tmp_path):
    witness=tmp_path/"witness"
    witness.write_bytes(b"test")
    ctl=Controller(Store(tmp_path),Fixture(tmp_path))
    rid=ctl.begin(config("AUTONOMOUS"))
    assert wait(ctl,rid)[2]["stage"]=="accept"
    witness.write_bytes(b"changed")
    with pytest.raises(PermissionError):
        ctl.control(rid,"approve")
    assert ctl.store.run(rid)[1]=="waiting"
