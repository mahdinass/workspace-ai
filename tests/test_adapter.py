import sys
import threading
import pytest
from workspace_ai.adapters import execute, Request
from workspace_ai.process import run


@pytest.mark.parametrize("provider", ["claude", "codex", "agy"])
def test_contract(provider):
    req = Request(project="p", run="r", task="t", provider=provider)
    prompt = "a & $(secret)"
    def transport(args, data, send):
        assert prompt not in args and data == prompt.encode()
        if provider == "codex":
            send(b'{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}')
            send(b'{"type":"turn.completed"}')
        else:
            send(b'{"type":"result","result":"ok"}')
        return 0
    assert execute(req, prompt).status == "blocked"
    output = execute(req, prompt, transport=transport)
    assert output.summary == "ok" and output.usage is None and output.actual_model is None
    assert execute(req, prompt, transport=lambda *a: 1).status == "failed"


def test_pipe(tmp_path):
    data = b"hello & exit 9"
    assert run([sys.executable, "-c", "import sys;print(sys.stdin.read())"],
               data, tmp_path, 5)[1].strip() == data


def test_timeout_cancel(tmp_path):
    cmd = [sys.executable, "-c", "import time;time.sleep(30)"]
    with pytest.raises(TimeoutError):
        run(cmd, b"", tmp_path, .2)
    event = threading.Event()
    threading.Timer(.2, event.set).start()
    with pytest.raises(InterruptedError):
        run(cmd, b"", tmp_path, 5, event)


def test_status_commands_run_side_by_side_and_none_is_skipped(monkeypatch):
    import threading
    from types import SimpleNamespace
    import pytest
    from workspace_ai import adapters, providers
    both=threading.Barrier(2,timeout=10)            # Breaks if one command waits for the other.
    asked=[]
    def run(args,**kw):
        asked.append(args[1:])
        both.wait()
        return SimpleNamespace(returncode=0,stdout=b"1.2" if args[1]=="--version" else b"someone@example.com")
    monkeypatch.setattr(adapters.subprocess,"run",run)
    info=adapters.probe("cli","agy",binding=True)
    assert info["version"]=="1.2" and info["signed_in"] and info["account"] and sorted(asked)==[["--version"],["login","--status"]]
    monkeypatch.setattr(providers,"absolute",lambda name:"cli")
    monkeypatch.setattr(providers,"probe",lambda *a,**k:dict(signed_in=True,account="a",version="1.2"))
    def output(args,**kw):
        both.wait()
        if args[1]=="usage":
            raise providers.subprocess.TimeoutExpired("cli",45)
        return b"gemini-helium-low\tx\n"
    monkeypatch.setattr(providers.subprocess,"check_output",output)
    with pytest.raises(providers.subprocess.TimeoutExpired):     # A missing usage reading still stops the call.
        providers.inspect_provider("agy",binding=True)
    monkeypatch.setattr(providers,"probe",lambda *a,**k:dict(signed_in=False))
    monkeypatch.setattr(providers.subprocess,"check_output",lambda *a,**k:pytest.fail("asked while signed out"))
    assert providers.inspect_provider("agy",binding=True)["models"]==[]
