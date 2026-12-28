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
