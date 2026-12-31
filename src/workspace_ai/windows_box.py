"""Disposable Windows AppContainer with no capabilities. No host execution fallback."""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import os
import re
import tempfile
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

import win32security as sec

kernel=c.WinDLL("kernel32",use_last_error=True)
userenv=c.WinDLL("userenv",use_last_error=True)
P=c.c_void_p
SIZE=c.c_size_t


class Startup(c.Structure):
    _fields_=[("cb",w.DWORD),("reserved",P),("desktop",P),("title",P),
              ("coords",w.DWORD*7),("flags",w.DWORD),("show",w.WORD),("reserved2",w.WORD),
              ("reserved3",P),("stdin",P),("stdout",P),("stderr",P),("attrs",P)]


class Process(c.Structure):
    _fields_=[("process",P),("thread",P),("pid",w.DWORD),("tid",w.DWORD)]


class Capabilities(c.Structure):
    _fields_=[("sid",P),("capabilities",P),("count",w.DWORD),("reserved",w.DWORD)]


def require(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


@contextmanager
def identity():
    ptr=P()
    name="WorkspaceAI."+uuid.uuid4().hex
    result=userenv.CreateAppContainerProfile(name,name,name,None,0,c.byref(ptr))
    if result:
        raise OSError("Cannot derive isolated app identity",result)
    try:
        size=c.windll.advapi32.GetLengthSid(ptr)
        yield sec.SID(c.string_at(ptr,size))
    finally:
        c.windll.advapi32.FreeSid(ptr)
        if userenv.DeleteAppContainerProfile(name):
            raise OSError("Temporary container cleanup failed")


def allow(folder,sid,write=False):
    dacl=sec.GetNamedSecurityInfo(str(folder),sec.SE_FILE_OBJECT,sec.DACL_SECURITY_INFORMATION).GetSecurityDescriptorDacl()
    dacl.AddAccessAllowedAceEx(sec.ACL_REVISION,3,0x1301bf if write else 0x1200a9,sid)
    sec.SetNamedSecurityInfo(str(folder),sec.SE_FILE_OBJECT,sec.DACL_SECURITY_INFORMATION,None,None,dacl,None)


# On Windows Python gives a folder made with mode 0700, as tempfile and pytest do, a permission list that names only the
# user. That shuts the AppContainer out of its own folder. These folders inherit from the disposable copy instead.
FOLDERS="""import os
_mkdir=os.mkdir
def mkdir(path,mode=0o777,**kw):
    return _mkdir(path,0o777 if mode==0o700 else mode,**kw)
os.mkdir=mkdir
"""


def runtime(folder):
    base=Path(sys.base_prefix)
    ignore=shutil.ignore_patterns("site-packages","__pycache__","*.pyc","test","tests","idlelib","tkinter","ensurepip")
    for path in [base/"python.exe",*base.glob("*.dll")]:
        shutil.copyfile(path,folder/path.name)
    for name in ("Lib","DLLs"):
        shutil.copytree(base/name,folder/name,ignore=ignore)
    packages=Path(sys.prefix)/"Lib/site-packages"
    for name in ("pytest","_pytest","iniconfig","packaging","pluggy","colorama","pygments"):
        shutil.copytree(packages/name,folder/"Lib"/name,ignore=ignore)
        for meta in packages.glob(name+"-*.dist-info"):
            shutil.copytree(meta,folder/"Lib"/meta.name)
    shutil.copyfile(packages/"py.py",folder/"Lib/py.py")
    (folder/"Lib/sitecustomize.py").write_text(FOLDERS,encoding="utf-8")


@contextmanager
def private_desktop(sid):
    """A desktop that is never displayed. Its windows cannot see, receive or take the owner's input."""
    import pywintypes
    import win32api
    import win32service
    token=sec.OpenProcessToken(win32api.GetCurrentProcess(),8)
    owner=sec.ConvertSidToStringSid(sec.GetTokenInformation(token,sec.TokenUser)[0])
    attributes=pywintypes.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR=sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:P(A;;GA;;;{owner})(A;;0x1ff;;;{sec.ConvertSidToStringSid(sid)})S:(ML;;NW;;;LW)",1)
    name="WorkspaceAI-"+uuid.uuid4().hex
    handle=win32service.CreateDesktop(name,0,0x10000000,attributes)
    try:
        yield name
    finally:
        handle.CloseDesktop()


def execute(folder,sid,argv,cancel,timeout=120,*,desktop_preview=False,memory=2048,tail=16000):
    """Previews get their own desktop. A failure to create one stops the run."""
    if desktop_preview:
        with private_desktop(sid) as name:
            return launch(folder,sid,argv,cancel,timeout,desktop=name)
    return launch(folder,sid,argv,cancel,timeout,memory=memory,tail=tail)


def shell(command):
    return [os.environ["SYSTEMROOT"]+r"\System32\cmd.exe","/d","/s","/c",command]


def bench_environment(folder):
    """Programs of a workbench find its own Python and packages and keep everything temporary inside it."""
    tmp,site,system=folder/"temp",folder/"temp"/"installed",os.environ["SYSTEMROOT"]
    return dict(SYSTEMROOT=system,TEMP=str(tmp),TMP=str(tmp),USERPROFILE=str(tmp),HOME=str(tmp),APPDATA=str(tmp),LOCALAPPDATA=str(tmp),
                COMSPEC=system+r"\System32\cmd.exe",PATHEXT=".COM;.EXE;.BAT;.CMD",MPLBACKEND="Agg",
                PATH=os.pathsep.join([str(folder/"runtime"),system+r"\System32",system+r"\System32\WindowsPowerShell\v1.0"]),
                PYTHONPATH=os.pathsep.join([str(site),str(folder/"work"/"src")]),PYTHONUTF8="1",PYTHONDONTWRITEBYTECODE="1",
                PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",PYTEST_ADDOPTS="-p no:cacheprovider --basetemp="+(tmp/"pytest").as_posix(),CI="true",NO_COLOR="1")


def launch(folder,sid,argv,cancel,timeout,*,desktop=None,memory=2048,tail=16000,env=None):
    """Assign the suspended child to a bounded kill-on-close job before resuming."""
    if c.sizeof(P)!=8 or c.sizeof(Startup)!=112:
        raise RuntimeError("Windows x64 required")
    import msvcrt
    kernel.CreateJobObjectW.restype=P
    job=P(kernel.CreateJobObjectW(None,None))
    require(job)
    info=Process()
    initialized=False
    try:
        limits=c.create_string_buffer(144)
        w.DWORD.from_buffer(limits,16).value=0x2000|0x200|0x8|0x400
        w.DWORD.from_buffer(limits,40).value=32
        SIZE.from_buffer(limits,120).value=memory*2**20
        require(kernel.SetInformationJobObject(job,9,limits,len(limits)))
        if desktop:
            # Restrict handles outside this job, clipboards, desktop and display changes.
            ui=w.DWORD(0xff)
            require(kernel.SetInformationJobObject(job,4,c.byref(ui),c.sizeof(ui)))
        size=SIZE()
        kernel.InitializeProcThreadAttributeList(None,2,0,c.byref(size))
        attrs=c.create_string_buffer(size.value)
        require(kernel.InitializeProcThreadAttributeList(attrs,2,0,c.byref(size)))
        initialized=True
        def attribute(key,obj):
            require(kernel.UpdateProcThreadAttribute(attrs,0,key,c.byref(obj),SIZE(c.sizeof(obj)),None,None))
        sid_data=c.create_string_buffer(bytes(memoryview(sid)))
        caps=Capabilities(c.addressof(sid_data),None,0,0)
        attribute(0x20009,caps)
        startup=Startup(cb=c.sizeof(Startup),attrs=c.addressof(attrs),flags=0x100)
        if desktop:
            station=c.create_unicode_buffer("winsta0\\"+desktop)
            startup.desktop=c.addressof(station)
        cwd=folder/"work"
        tmp=folder/"temp"
        env=env or dict(SYSTEMROOT=os.environ["SYSTEMROOT"],TEMP=str(tmp),TMP=str(tmp),USERPROFILE=str(tmp),
                 PATH=str(folder/"runtime"),PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",PYTHONUTF8="1",
                 PYTHONDONTWRITEBYTECODE="1",HOME=str(tmp),APPDATA=str(tmp),LOCALAPPDATA=str(tmp))
        block=c.create_unicode_buffer("".join(f"{k}={v}\0" for k,v in sorted(env.items()))+"\0")
        # cmd.exe reads the rest of its line as typed, so the line is not quoted again.
        line=subprocess.list2cmdline(argv[:-1])+' "'+argv[-1]+'"' if argv[0].lower().endswith("cmd.exe") else subprocess.list2cmdline(argv)
        command=c.create_unicode_buffer(line)
        with open(os.devnull,"rb") as inp, (folder/"output").open("xb") as out:
            handles=(P*2)(*[msvcrt.get_osfhandle(f.fileno()) for f in (inp,out)])
            startup.stdin, startup.stdout, startup.stderr=handles[0],handles[1],handles[1]
            attribute(0x20002,handles)
            for h in handles:
                os.set_handle_inheritable(h,True)
            try:
                require(kernel.CreateProcessW(argv[0],command,None,None,True,
                    0x8000000|0x80000|0x400|4,block,str(cwd),c.byref(startup),c.byref(info)))
            finally:
                for h in handles:
                    os.set_handle_inheritable(h,False)
            process=P(info.process)
            try:
                require(kernel.AssignProcessToJobObject(job,process))
                require(kernel.ResumeThread(P(info.thread))==1)
                deadline=time.monotonic()+timeout
                while True:
                    wait=kernel.WaitForSingleObject(process,50)
                    require(wait in (0,258))
                    if cancel.is_set():
                        raise InterruptedError
                    if time.monotonic()>deadline or os.fstat(out.fileno()).st_size>8*1024**2:
                        raise TimeoutError("Sandbox time or output limit")
                    if wait==0:
                        break
                code=w.DWORD()
                require(kernel.GetExitCodeProcess(process,c.byref(code)))
            finally:
                kernel.TerminateJobObject(job,1)
                kernel.TerminateProcess(process,1)
                kernel.WaitForSingleObject(process,5000)
        with (folder/"output").open("rb") as log:
            log.seek(max(0,os.fstat(log.fileno()).st_size-(1500000 if desktop else tail)))
            return code.value,log.read().decode("utf-8","replace")
    finally:
        if initialized:
            kernel.DeleteProcThreadAttributeList(attrs)
        for handle in (info.thread,info.process,job.value):
            if handle:
                kernel.CloseHandle(P(handle))


def prepare(folder,sid):
    allow(folder,sid)
    for name in ("work","temp","runtime"):
        path=folder/name
        path.mkdir()
        allow(path,sid,name!="runtime")
    runtime(folder/"runtime")


def validate_command(args):
    from .reliability import guard
    guard(" ".join(args))
    if args and (args[0] not in ("python","pytest","node") or len(args)<2 and args[0]!="pytest"
                 or any("\0" in a or "\n" in a for a in args)):
        raise ValueError("Use python, pytest or node with separate arguments")


def collect(work,keep,results,room=20*2**20):
    """The program has ended. It may have left links, so every part of each path is checked."""
    from .config import checked_path
    for name in keep:
        try:
            path=checked_path(work,name)
            if not path.is_file() or path.stat().st_nlink!=1 or path.stat().st_size>room:
                continue
            results[name]=path.read_bytes()
            room-=len(results[name])
        except (OSError,ValueError):
            continue


def verify(home,files,command,stop,custom=(),approve=None,repair=None,*,
           timeout=120,memory=2048,data=None,keep=(),results=None,tail=1800):
    from .config import checked_path
    from .reliability import guard
    from .project_plan import detect,summary
    from .package_fetch import fetch
    from .scan import Blocked
    import json
    if command not in ("check","test"):
        raise PermissionError
    validate_command(custom)
    try:
        plan=detect(files,custom,command)
    except (ValueError,KeyError,TypeError,AttributeError) as exc:
        return dict(command="discovery",passed=False,tests=None,error="Manifest error",output=str(exc)[:300])
    label=" && ".join(subprocess.list2cmdline(args) for args in plan["commands"])
    deps=summary(plan)
    needs=bool(plan["python"] or plan["node"])
    checked=None
    reuse=needs and repair is not None and repair.get("approved")==plan
    if needs and not reuse:
        if not approve:
            raise PermissionError("Package download approval required")
        approve(summary(plan))
    with tempfile.TemporaryDirectory(dir=home,prefix="staged-",ignore_cleanup_errors=True) as directory, identity() as sid:
        folder=Path(directory)
        prepare(folder,sid)
        work=folder/"work"
        for name,text in files.items():
            if text is not None:
                path=checked_path(work,name)
                path.parent.mkdir(exist_ok=True,parents=True)
                path.write_bytes(text.encode())
        for name,source in (data or {}).items():
            path=checked_path(work,name)
            path.parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(source,path)
        runtime_dir=folder/"runtime"
        if needs:
            import httpx
            packages=folder/"packages"
            packages.mkdir()
            try:
                if reuse:
                    shutil.copytree(repair["cache"].name,packages,dirs_exist_ok=True)
                    deps["resolved"]=repair["resolved"]
                else:
                    remarks=[]
                    deps["resolved"]=fetch(plan,packages,stop,remarks=remarks)
                    checked=dict(count=len(list(packages.iterdir())),remarks=remarks)
                    if repair is not None:
                        if "cache" in repair:
                            repair.pop("cache").cleanup()
                        repair["cache"]=tempfile.TemporaryDirectory(dir=home,prefix="verified-")
                        shutil.copytree(packages,repair["cache"].name,dirs_exist_ok=True)
                        repair.update(approved=plan,resolved=deps["resolved"])
            except Blocked as exc:
                return dict(command="dependencies",passed=False,tests=None,error="Download blocked",output=str(exc)[:500])
            except (httpx.HTTPError,ValueError,KeyError,TypeError,OSError) as exc:
                if isinstance(exc,InterruptedError):
                    raise
                return dict(command="dependencies",passed=False,tests=None,error="Package resolution failed",
                            output=str(exc)[:300] if isinstance(exc,ValueError) else type(exc).__name__)
            if plan["python"]:
                wheel=next((Path(sys.base_prefix)/"Lib/ensurepip/_bundled").glob("pip-*.whl"))
                shutil.copyfile(wheel,runtime_dir/wheel.name)
        if any(args[0] in ("node","node-bin") for args in plan["commands"]):
            shutil.copyfile(Path(os.environ["ProgramFiles"])/"nodejs/node.exe",runtime_dir/"node.exe")
        entry=runtime_dir/"box_steps.py"
        shutil.copyfile(Path(__file__).with_name("box_steps.py"),entry)
        (runtime_dir/"steps.json").write_text(json.dumps(plan),encoding="utf8")
        stop.gate()
        started=time.monotonic()
        extra=dict(timeout=timeout,memory=memory,tail=16000) if results is not None else {}
        try:
            code,output=execute(folder,sid,[str(runtime_dir/"python.exe"),"-I","-S",str(entry)],stop.cancel,**extra)
        except TimeoutError:
            code,output=124,"Sandbox time or output limit reached"
            if results is not None:
                with (folder/"output").open("rb") as log:
                    log.seek(max(0,os.fstat(log.fileno()).st_size-tail))
                    output=log.read().decode("utf-8","replace")+"\n"+output
        if results is not None:
            collect(work,keep,results)
        output=output.replace(directory,"<sandbox>").replace(folder.as_posix(),"<sandbox>")
        output=re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u202a-\u202e\u2066-\u2069]","",output)
        try:
            guard(output)
        except PermissionError:
            output="Output withheld by content guard"
        counts=re.findall(r"(\d+) (?:passed|tests? passed)|Ran (\d+) tests?|# pass (\d+)",output)
        tests=sum(int("".join(row)[:8]) for row in counts) if counts else None
        result=dict(command=label,passed=code==0,exit_code=code,tests=tests,output=output[-tail:],seconds=round(time.monotonic()-started,1),
                    dependencies=deps["npm"]+deps.get("resolved",[]))
        if checked:
            result["scan"]=checked
        if code:
            result["error"]=f"Exit {code}"
        return result
