"""Agents working with the tools of their own apps in a private project copy. Offline fixtures only."""
import json
import threading
from types import SimpleNamespace

import pytest

from test_goal_persistence import control,decision,desk,finished,implementation  # noqa: F401
from test_implementation import runtime  # noqa: F401
from test_project_work import project,scoped,seen  # noqa: F401
from test_strategy import dashboard  # noqa: F401
from workspace_ai import native,windows_box as box

BUG,FIXED="def add(a,b):\n    return a-b\n","def add(a,b):\n    return a+b\n"


@pytest.fixture
def light(monkeypatch):
    """The copy without its Python and AppContainer, for tests that run no program."""
    from contextlib import nullcontext
    monkeypatch.setattr(box,"identity",lambda:nullcontext("sid"))
    monkeypatch.setattr(box,"allow",lambda *a:None)
    monkeypatch.setattr(box,"prepare",lambda folder,sid:[(folder/n).mkdir() for n in ("work","temp","runtime")])


@pytest.fixture
def bench(runtime,light,monkeypatch):  # noqa: F811
    monkeypatch.setattr(implementation,"verify",lambda *a,**k:dict(command="check",passed=True,output="",tests=None))
    scoped(runtime)
    (runtime.root/"calc.py").write_text(BUG,newline="")
    runtime.saving=threading.Lock()
    runtime.job=SimpleNamespace(repair={},base=None)
    b=native.Bench(runtime,"worker")
    b.refresh()
    yield b
    b.close()


# ---- The copy

def test_only_differences_come_back(bench):
    assert bench.edits(bench.known)==({},{})
    (bench.work/"calc.py").write_text(FIXED,newline="")
    (bench.work/"pkg").mkdir()
    (bench.work/"pkg/new.py").write_bytes(b"x=1\r\n")
    (bench.work/"plot.png").write_bytes(b"\x89PNG\0")
    (bench.work/".cache").mkdir()
    (bench.work/".cache/a.py").write_text("no")
    (bench.work/"tool.exe").write_bytes(b"MZ")
    edits,fresh=bench.edits(bench.known)
    assert edits=={"calc.py":FIXED,"pkg/new.py":"x=1\n","plot.png":{"result":"plot.png"}} and fresh=={"plot.png":b"\x89PNG\0"}
    (bench.work/"calc.py").unlink()
    assert bench.edits(bench.known)[0]["calc.py"]=={"delete":True}


def test_line_ends_and_marks_of_the_owner_stay(bench):
    root=bench.rt.root
    (root/"win.py").write_bytes(b"\xef\xbb\xbfa=1\r\nb=2\r\n")
    bench.refresh()
    assert not bench.edits(bench.known)[0]
    (bench.work/"win.py").write_bytes(b"a=1\nb=3\n")
    assert bench.edits(bench.known)[0]["win.py"]=="\ufeffa=1\r\nb=3\r\n"


def test_a_link_in_the_copy_is_never_followed(bench,tmp_path):
    import _winapi
    outside=tmp_path/"elsewhere"
    outside.mkdir()
    (outside/"private.py").write_text("private=1")
    _winapi.CreateJunction(str(outside),str(bench.work/"linked"))
    assert not bench.edits(bench.known)[0]
    with pytest.raises((ValueError,PermissionError)):
        bench.put("linked/private.py","changed")
    assert (outside/"private.py").read_text()=="private=1"


def test_a_hard_link_is_refused(bench,tmp_path):
    import os
    (tmp_path/"other.py").write_text("private=1")
    os.link(tmp_path/"other.py",bench.work/"copy.py")
    with pytest.raises(ValueError):
        bench.edits(bench.known)


def test_changes_are_tested_and_applied(bench):
    (bench.work/"calc.py").write_text(FIXED)
    facts=bench.save()
    assert facts["applied"] and (bench.rt.root/"calc.py").read_text()==FIXED and not bench.dirty()


def test_newer_project_files_win_and_the_rest_is_kept(bench):
    (bench.work/"calc.py").write_text(FIXED)
    (bench.work/"mine.py").write_text("x=1\n")
    (bench.rt.root/"calc.py").write_text("# owner\n"+BUG)
    (bench.rt.root/"other.py").write_text("y=1\n")
    with pytest.raises(implementation.Refused,match="calc.py"):
        bench.save()
    assert (bench.work/"calc.py").read_text()=="# owner\n"+BUG and (bench.work/"other.py").exists()
    assert bench.edits(bench.known)[0]=={"mine.py":"x=1\n"}


def test_a_change_during_the_check_is_tried_again(bench,monkeypatch):
    (bench.work/"mine.py").write_text("x=1\n")
    original,calls=implementation.verify,[]
    def verify(*a,**k):
        calls.append(1)
        if len(calls)==1:
            (bench.rt.root/"other.py").write_text("y=1\n")
        return original(*a,**k)
    monkeypatch.setattr(implementation,"verify",verify)
    assert bench.save()["applied"] and len(calls)==2 and (bench.rt.root/"mine.py").exists()


def test_credentials_never_leave_the_copy(bench):
    (bench.work/"keys.py").write_text("API_KEY='abcd1234efgh5678'\n")
    assert bench.dirty()
    with pytest.raises(PermissionError):
        bench.save()
    assert not (bench.rt.root/"keys.py").exists()


# ---- How each app starts

def test_apps_are_held_to_the_copy(bench,monkeypatch):
    import win32security
    monkeypatch.setattr(win32security,"ConvertSidToStringSid",lambda sid:"S-1-15-2-1")
    base=["exec","--json","-"]
    args,_=bench.frame("codex",base,b"x",None,[],False)
    joined=" ".join(args)
    assert 'windows.sandbox="mxc"' in joined and '":root"="deny"' in joined and "network.enabled=false" in joined and 'approval_policy="never"' in joined
    assert "danger" not in joined and args[-1]=="-"
    args,data=bench.frame("agy",["-p","--output-format","stream-json"],b"x",None,[],True)
    settings=json.loads(args[args.index("--settings")+1])
    assert settings["enableTerminalSandbox"] and settings["allowNonWorkspaceAccess"] is False and "unsandboxed(*)" in settings["permissions"]["deny"]
    assert not any(rule.startswith("command") for rule in settings["permissions"]["allow"]) and "--sandbox" in args
    args,_=bench.frame("claude",["-p","--tools",""],b"x",None,[],False)
    assert args[args.index("--tools")+1]=="Read,Edit,Write,Glob,Grep" and "--restricted" in args and "--strict-mcp-config" in args
    assert not any("skip-permissions" in a for a in args)


# ---- What ran

def test_commands_are_recorded_for_each_app():
    waiting={}
    codex=dict(type="item.completed",item=dict(type="command_execution",command="\"C:\\\\Windows\\\\powershell.exe\" -Command 'python -m pytest -q'",aggregated_output="1 passed",exit_code=0))
    assert native.commands(codex,waiting)[0]==dict(command="python -m pytest -q",exit_code=0,passed=True,output="1 passed")
    agy=dict(event="step_update",step_update=dict(state="DONE",tool_name="run_command",tool_info=dict(parameters=dict(CommandLine="python a.py"),
        output="Command exited with code 1.\n\nCommand output:\nboom")))
    row=native.commands(agy,waiting)[0]
    assert row["exit_code"]==1 and not row["passed"] and row["output"]=="boom"
    use=dict(type="assistant",message=dict(content=[dict(type="tool_use",id="t",name="mcp__bench__run",input=dict(command="python b.py"))]))
    assert native.commands(use,waiting)==[]
    done=dict(type="user",message=dict(content=[dict(type="tool_result",tool_use_id="t",content=json.dumps(dict(result="exit code 0\nfine")))]))
    assert native.commands(done,waiting)[0]==dict(command="python b.py",exit_code=0,passed=True,output="fine")


# ---- Inside a goal

@pytest.fixture
def own(project,light,monkeypatch):  # noqa: F811
    """act(work, number) plays the agent's own tools in the copy during a call of the task collect."""
    monkeypatch.setattr(control.Runtime,"own_tools",True)
    monkeypatch.setattr(native.Bench,"add_packages",lambda self:setattr(self,"installs",getattr(self,"installs",0)+1))
    project.folders=set()
    call=control.Transport.__call__
    count=[]
    def transport(self,args,data,event):
        if self.req.task=="collect":
            count.append(1)
            assert self.bench and self.timeout>=3600
            project.folders.add(self.bench.folder)
            project.act(self.bench.work,len(count))
        else:
            assert self.bench is None or self.req.task=="reconcile"
        return call(self,args,data,event)
    monkeypatch.setattr(control.Transport,"__call__",transport)
    project.unlock(experiments=True,auto=False)
    (project.root/"calc.py").write_text(BUG)
    return project


def test_one_call_edits_and_answers(own):
    own.act=lambda work,n:(work/"calc.py").write_text(FIXED)
    rid=own.goal()
    token,_=decision(own,rid)
    own.call("decision",token=token,approve=True)
    finished(own,rid)
    assert (own.root/"calc.py").read_text()==FIXED and len(seen(own,"collect"))==1
    prompt=seen(own,"collect")[0]
    assert "workbench" in prompt and "broker" not in prompt and "read-only on purpose" not in prompt["policy"]
    assert "workbench" not in seen(own,"verification")[0]
    assert not any(f.exists() for f in own.folders)


def test_failed_checks_return_to_the_same_copy(own,monkeypatch):
    results=[False,True]
    monkeypatch.setattr(implementation,"verify",lambda *a,**k:dict(command="test",passed=results.pop(0),output="FAILED test_add",tests=1))
    def act(work,n):
        if n==2:
            assert (work/"calc.py").read_text()=="broken=1\n"
        (work/"calc.py").write_text("broken=1\n" if n==1 else FIXED)
    own.act=act
    rid=own.goal()
    token,_=decision(own,rid)
    own.call("decision",token=token,approve=True)
    finished(own,rid)
    assert "next" in seen(own,"collect")[1]["workbench"] and (own.root/"calc.py").read_text()==FIXED and len(own.folders)==1


def test_a_refused_tool_or_missing_package_continues(own):
    replies={1:json.dumps(dict(stopped=True)),2:json.dumps(dict(install=True))}
    own.act=lambda work,n:None
    own.reply=lambda p,a,n:replies.get(n,a) if p["identity"]["task"]=="collect" else a
    rid=own.goal()
    finished(own,rid)
    assert "outside" in str(seen(own,"collect")[1]["correction"]) or "left your copy" in str(seen(own,"collect")[1]["correction"])


def test_without_the_approval_agents_get_no_tools():
    rt=SimpleNamespace(goal=1,persistent=True,experiments=True,step=None,own_tools=True,policy=None)
    assert native.offered(rt,None,"worker") and not native.offered(rt,None,"reviewer") and not native.offered(rt,None,"planner")
    rt.experiments=False
    assert not native.offered(rt,None,"worker")


def test_a_computer_without_the_sandbox_keeps_the_old_way(project,monkeypatch):  # noqa: F811
    def broken():
        raise OSError("no AppContainer")
    monkeypatch.setattr(control.Runtime,"own_tools",True)
    monkeypatch.setattr(box,"identity",broken)
    project.unlock(experiments=True)
    rid=project.goal()
    finished(project,rid)
    assert project.events(rid,"workbench_unavailable") and "broker" in seen(project,"collect")[0]


def test_answers_name_the_files_of_the_project(bench):
    work=str(bench.work)
    for path in (work.replace("\\","/")+"/a/README.md","/"+work.replace("\\","/")+"/a/README.md","file:///"+work.replace("\\","/")+"/a/README.md",
                 json.dumps(work+"\\")[1:-1]+"a/README.md",f"[removed]/AppData/Local/WorkspaceAI/{bench.folder.name}/work/a/README.md"):
        assert bench.local(f"See [a/README.md]({path}) for C:/other/x.") == "See [a/README.md](a/README.md) for C:/other/x."


def test_a_goal_step_never_waits_for_evidence_a_goal_cannot_have():
    from workspace_ai import reliability
    plan=[dict(id="build",role="implementer",capability="general",objective="Build it"),
          dict(id="write",role="synthesizer",capability="general",objective="Write it up",needs=["build"],require_verified_inputs=True)]
    assert not any(t.require_verified_inputs for t in reliability.validate_plan(plan,True))
    assert reliability.validate_plan(plan)[1].require_verified_inputs


def test_copies_of_a_killed_dashboard_are_removed(tmp_path):
    import _winapi
    outside=tmp_path/"outside"
    outside.mkdir()
    (outside/"keep.txt").write_text("keep")
    home=tmp_path/"home"
    (home/"native-old/work").mkdir(parents=True)
    (home/"native-old/work/a.py").write_text("x")
    (home/"staged-old").mkdir()
    (home/"databases").mkdir()
    _winapi.CreateJunction(str(outside),str(home/"native-old/work/link"))
    _winapi.CreateJunction(str(outside),str(home/"native-link"))
    native.tidy(home)
    assert not (home/"native-old").exists() and not (home/"staged-old").exists() and (home/"databases").exists() and (outside/"keep.txt").read_text()=="keep"


# ---- Real programs

def test_programs_run_sealed(runtime):  # noqa: F811
    scoped(runtime)
    (runtime.root/"calc.py").write_text(FIXED)
    (runtime.root/"test_calc.py").write_text("from calc import add\n\ndef test_add():\n    assert add(2,3)==5\n")
    secret=runtime.root.parent/"outside.txt"
    secret.write_text("PINEAPPLE")
    runtime.job=SimpleNamespace(repair={},base=None)
    b=native.Bench(runtime,"worker")
    try:
        b.refresh()
        def run(command):
            (b.folder/"output").unlink(missing_ok=True)
            return box.launch(b.folder,b.sid,box.shell(command),threading.Event(),60,env=box.bench_environment(b.folder))
        code,output=run('python -m pytest -q && echo "two words" > "made here.txt"')
        assert code==0 and "1 passed" in output and (b.work/"made here.txt").read_text().strip()=='"two words"'
        for command in (f'type "{secret}"',f'echo x> "{secret}"',r"echo x> ..\note.txt",'python -c "import urllib.request as u;u.urlopen(\'http://127.0.0.1:9\')"'):
            code,output=run(command)
            assert code!=0 and "PINEAPPLE" not in output,command
        assert secret.read_text()=="PINEAPPLE" and not (b.folder/"note.txt").exists()
    finally:
        folder=b.folder
        b.close()
    assert not folder.exists()


def test_the_packages_of_the_project_are_there(runtime,monkeypatch):  # noqa: F811
    """A project that lists packages: the host downloads and checks them, and commands in the box can use them."""
    from test_scan import pypi,wheel
    from workspace_ai import package_fetch
    monkeypatch.setattr(package_fetch,"download",pypi("tiny-tides",wheel("tiny-tides",{"tiny_tides.py":"HIGH=7\n"})).__getitem__)
    monkeypatch.setattr(implementation,"approve_packages",lambda *a:lambda plan:None)
    scoped(runtime)
    (runtime.root/"requirements.txt").write_text("tiny-tides>=1.0\n")
    runtime.saving=threading.Lock()
    runtime.job=SimpleNamespace(repair={},base=None)
    b=native.Bench(runtime,"worker")
    try:
        b.add_packages()
        assert b.note is None and b.plan["python"]
        assert "tiny-tides" in b.describe("codex",[])["guide"]
        (b.folder/"output").unlink(missing_ok=True)
        code,output=box.launch(b.folder,b.sid,[str(b.folder/"runtime/python.exe"),"-c","import tiny_tides;print(tiny_tides.HIGH)"],
                               threading.Event(),60,env=box.bench_environment(b.folder))
        assert (code,output.strip())==(0,"7")
    finally:
        b.close()
