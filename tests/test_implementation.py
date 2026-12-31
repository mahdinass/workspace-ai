"""No native provider or real project access."""
from types import SimpleNamespace
import pytest

from test_workspace import manifest
from workspace_ai import implementation as edits
from workspace_ai.control import Stop

FILES={"calc.py":"def add(a,b):\n    return a+b\n",
       "test_calc.py":"from calc import add\n\ndef test_sum():\n    assert add(2,3)==5\n"}


@pytest.fixture
def runtime(tmp_path):
    root=tmp_path/"fixture"
    root.mkdir()
    (root/"calc.py").write_text("def add(a,b): return a-b")
    m=manifest().model_copy(update=dict(execution_profile="implementation",implementation_files=list(FILES)))
    reviews=[]
    policy=SimpleNamespace(folder=lambda m:root,candidates=lambda m:[True],
                           decisions=SimpleNamespace(request=lambda data,*a:reviews.append(data)))
    return SimpleNamespace(policy=policy,stop=Stop(),store=SimpleNamespace(home=tmp_path),m=m,
                           rid="run",log=lambda *a:None,patience=lambda:600,reviews=reviews,root=root)


def submit(rt,files=FILES,command="test"):
    return edits.stage(rt,"worker",dict(files=files,command=command),edits.snapshot(rt.root,rt.m))


def test_approved(runtime):
    result=submit(runtime)
    assert result["applied"] and result["checks"]["tests"]==1
    assert "-def add" in runtime.reviews[0]["diffs"]["calc.py"]
    assert "/dev/null" in runtime.reviews[0]["diffs"]["test_calc.py"]
    assert edits.snapshot(runtime.root,runtime.m)==FILES
    assert not list(runtime.store.home.glob("staged-*"))


@pytest.mark.parametrize("content",["def add(a,b): return 0","invalid text",
    "def add(a,b): return open('notes.md')"])
def test_no_apply_on_failure(runtime,content):
    base=edits.snapshot(runtime.root,runtime.m)
    assert not submit(runtime,{**FILES,"calc.py":content})["applied"]
    assert edits.snapshot(runtime.root,runtime.m)==base and not runtime.reviews


def test_reject_conflict_and_expiry(runtime):
    def reject(*args):
        raise PermissionError
    runtime.policy.decisions.request=reject
    assert submit(runtime,command="check")["rejected"]
    path=runtime.root/"calc.py"
    assert "a-b" in path.read_text()
    runtime.policy.decisions.request=lambda *a:path.write_text("owner edit")
    with pytest.raises(PermissionError):
        submit(runtime)
    assert path.read_text()=="owner edit"
    runtime.policy.candidates=lambda m:[]
    with pytest.raises(PermissionError):
        submit(runtime)
    assert not (runtime.root/"test_calc.py").exists()


def test_invalid_scope(runtime):
    with pytest.raises(PermissionError):
        submit(runtime,command="shell")
    with pytest.raises(PermissionError):
        submit(runtime,{"third.py":"pass"})
    for name in ("../x.py","AGENTS.md",".git/config","PROJECT.yaml","secrets/key.txt","c:/x.py","x.py:stream"):
        with pytest.raises((PermissionError,ValueError)):
            edits.target(runtime.root,runtime.m,name)


def test_selected_tests_cannot_be_skipped(runtime):
    result=submit(runtime,{**FILES,"calc.py":"def add(a,b): return 0"},command="check")
    assert not result["applied"] and result["checks"]["exit_code"]==1
    assert not runtime.reviews


def test_syntax_checks(runtime):
    assert edits.verify(runtime.store.home,{"fixture.json":"{}"},"check",runtime.stop)["passed"]
    assert not edits.verify(runtime.store.home,{"fixture.json":"{"},"check",runtime.stop)["passed"]


def test_preserve_required_scripts(runtime):
    runtime.m=runtime.m.model_copy(update=dict(implementation_files=[*FILES,"package.json"]))
    (runtime.root/"package.json").write_text('{"scripts":{"test":"node --test"}}')
    result=submit(runtime,{"package.json":"{}"})
    assert not result["applied"] and not runtime.reviews
    assert "Restore required scripts: test" in result["checks"]["output"]


def test_command_repair(runtime):
    runtime.m=runtime.m.model_copy(update=dict(implementation_command=["python","calc.py"]))
    base=edits.snapshot(runtime.root,runtime.m)
    state={}
    def run(files):
        return edits.stage(runtime,"worker",dict(files=files,command="check"),base,repair=state)
    first=run({**FILES,"calc.py":"raise SystemExit(7)"})
    assert "Command failed" in first["checks"]["diagnosis"]
    assert not runtime.reviews and edits.snapshot(runtime.root,runtime.m)==base
    second=run({"calc.py":[{"old":"raise SystemExit(7)","new":FILES["calc.py"]}]})
    assert second["applied"] and len(runtime.reviews)==1
    assert runtime.reviews[0]["contents"]==FILES
    assert len(runtime.reviews[0]["repairs"])==1


def test_repair_snapshot_conflict(runtime):
    base=edits.snapshot(runtime.root,runtime.m)
    state={}
    first=edits.stage(runtime,"worker",dict(files={"test_calc.py":FILES["test_calc.py"]},command="test"),base,repair=state)
    assert "Test failure" in first["checks"]["diagnosis"]
    (runtime.root/"calc.py").write_text("external change")
    with pytest.raises(PermissionError):
        edits.stage(runtime,"worker",dict(files=FILES,command="check"),base,repair=state)
    assert not runtime.reviews


@pytest.mark.parametrize("output,category",[("Installing packages\npip error","Installation failed"),
    ("ModuleNotFoundError","Missing import"),("not ok 1","Test failure")])
def test_failure_diagnosis(output,category):
    assert category in edits.diagnose(dict(command="pytest",output=output))


def test_project_suite_isolated(runtime):
    import socket
    private=runtime.store.home/"private.txt"
    private.write_text("outside")
    root=runtime.root
    (root/"tests").mkdir()
    for i in range(15):
        (root/f"file{i}.txt").write_text("hello")
    (root/".env").write_text("ignored fixture")
    (root/"calc.py").write_text("# comment\n"*1200+FILES["calc.py"].replace("a+b","a-b"))
    runtime.m=runtime.m.model_copy(update=dict(implementation_files=["."]))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        listener.listen()
        (root/"tests/test_full.py").write_text(f"""import os, socket, subprocess, sys
from pathlib import Path
import pytest
from calc import add
@pytest.mark.parametrize('num',range(12))
def test_calc(num):
    assert add(num,1)==num+1
def test_isolation():
    outside=Path.cwd().parent.parent/"private.txt"
    with pytest.raises(OSError): outside.read_text()
    with pytest.raises(OSError): outside.write_text('modified')
    assert not Path('.env').exists()
    assert Path('file14.txt').read_text()=='hello'
    Path('generated.txt').write_text('discard')
    with pytest.raises(OSError): socket.create_connection(('127.0.0.1',{listener.getsockname()[1]}),timeout=1)
    subprocess.run([sys.executable,'--version'],check=True)
""")
        base=edits.snapshot(root,runtime.m)
        assert len(base)==17
        preview=edits.context(base,"fix calc.py",1000)
        assert "excerpt" in preview["calc.py"]
        with pytest.raises(ValueError,match="partial files"):
            edits.stage(runtime,"worker",dict(files={"calc.py":"truncated"},command="test"),base,preview)
        result=submit(runtime,{"calc.py":[dict(old="a-b",new="a+b")]})
        assert result["applied"] and result["checks"]["tests"]==13,result
    assert not (root/"generated.txt").exists()
    assert private.read_text()=="outside" and "a+b" in (root/"calc.py").read_text()


def test_custom_commands(runtime):
    result=edits.verify(runtime.store.home,{"suite.py":"import unittest\nclass T(unittest.TestCase):\n def test_it(self): self.assertTrue(True)"},
                        "test",runtime.stop,["python","-m","unittest","suite"])
    assert result["passed"] and result["tests"]==1,result
    result=edits.verify(runtime.store.home,{"test.js":"require('node:test')('sum',()=>require('node:assert').strictEqual(1+1,2))"},
                        "test",runtime.stop,["node","--test"])
    assert result["passed"] and result["tests"]==1,result["output"]
    with pytest.raises(ValueError):
        edits.verify(runtime.store.home,{},"test",runtime.stop,["cmd.exe","/c","dir"])


def test_sandbox_failure_never_falls_back(runtime,monkeypatch):
    from workspace_ai import windows_box
    def deny():
        raise PermissionError("no sandbox")
    monkeypatch.setattr(windows_box,"identity",deny)
    with pytest.raises(PermissionError,match="no sandbox"):
        submit(runtime)
    assert not runtime.reviews and not list(runtime.store.home.glob("staged-*"))


def test_stop_long_running_sandbox(runtime,monkeypatch):
    from workspace_ai import windows_box
    launch=windows_box.execute
    monkeypatch.setattr(windows_box,"execute",lambda *args:launch(*args,timeout=1))
    result=edits.verify(runtime.store.home,{"delay.py":"import time; time.sleep(60)"},"test",
                        runtime.stop,["python","delay.py"])
    assert not result["passed"] and result["exit_code"]==124
    assert not list(runtime.store.home.glob("staged-*"))


def test_rollback(runtime,monkeypatch):
    old=edits.replace
    def fail(path,before,after):
        if path.name=="test_calc.py":
            raise OSError
        old(path,before,after)
    monkeypatch.setattr(edits,"replace",fail)
    base=edits.snapshot(runtime.root,runtime.m)
    with pytest.raises(OSError):
        submit(runtime)
    assert edits.snapshot(runtime.root,runtime.m)==base


def test_temporary_folders_work_in_the_sandbox(tmp_path):
    """Python makes these folders with a permission that shuts the sandbox out of its own folder, and then cleans up forever."""
    import threading
    from workspace_ai import windows_box as box
    code=("import tempfile,pathlib\n"
          "with tempfile.TemporaryDirectory() as d:\n"
          "    p=pathlib.Path(d)/'a.txt'\n    p.write_text('seven')\n    print(p.read_text())\n"
          "print(pathlib.Path(d).exists())\n")
    with box.identity() as sid:
        box.prepare(tmp_path,sid)
        (tmp_path/"work/t.py").write_text(code)
        assert box.launch(tmp_path,sid,[str(tmp_path/"runtime/python.exe"),"t.py"],threading.Event(),15)==(0,"seven\r\nFalse\r\n")


def test_a_folder_windows_still_holds_does_not_end_the_goal(runtime,monkeypatch):
    held=[]
    def execute(folder,*a,**k):
        held.append(open(folder/"work/held.txt","w"))
        return 0,"1 passed"
    monkeypatch.setattr("workspace_ai.windows_box.execute",execute)
    try:
        assert edits.verify(runtime.store.home,{"fixture.json":"{}"},"check",runtime.stop)["passed"]
    finally:
        held[0].close()
