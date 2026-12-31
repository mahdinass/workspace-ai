"""Small programs that agents write to use connected apps and plugins.

One program can call many tools, follow up on what it found and print only what matters, so long results never pass
through a model. It runs in a Windows AppContainer without internet, accounts or the project. Its calls come out as
files in its own folder. The host checks each one like any other call, makes it, and puts the answer back.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import reliability as rules
from .goals import GoalError

SECONDS=240
CALLS=30
ANSWER=400_000          # Characters of one tool result that a program may read.
CODE=12_000
MEMORY=512

GUIDE=('{"program":"Python code"}','runs a short Python program in a sealed box that calls these tools itself. It is the best way when you need several calls, '
       'when one call needs the result of another, or when results are long: only what the program prints comes back to you. '
       'Inside, call(plugin, tool, **arguments) returns the result, already parsed when it is JSON, and raises ToolError with the reason when a tool refuses. '
       'Print little. When you do not know the form of a result, first print the start of one. It has the standard library only, no internet and no files.')

INSIDE='''"""The program's side. It has no way out except the calls folder."""
import json,sys,time,traceback
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from pathlib import Path
class ToolError(Exception): pass
number=count(1);box=Path(sys.argv[1])
def call(plugin,tool,arguments=None,**more):
    n=next(number);ask,answer=box/f"{n}.ask",box/f"{n}.answer"
    spare=box/f"{n}.part";spare.write_text(json.dumps(dict(plugin=plugin,tool=tool,arguments={**(arguments or {}),**more})),encoding="utf-8");spare.replace(ask)
    while True:
        try: found=json.loads(answer.read_text(encoding="utf-8"));break
        except (FileNotFoundError,PermissionError): time.sleep(.03)
    if "problem" in found: raise ToolError(found["problem"])
    try: return json.loads(found["result"])
    except ValueError: return found["result"]
sys.stdout.reconfigure(encoding="utf-8",errors="replace")
try: exec(compile(Path(sys.argv[2]).read_text(encoding="utf-8"),"program","exec"),dict(__name__="__main__",call=call,ToolError=ToolError,json=json))
except SystemExit: raise
except BaseException:
    kind,error,trace=sys.exc_info();sys.stdout.flush()
    print("".join(traceback.format_exception(kind,error,trace.tb_next))[-1500:]);sys.exit(1)
'''


class Box:
    """One sealed box, kept for all programs of one piece of work."""
    def __init__(self,home=None):
        from . import windows_box
        from .config import checked_path
        self.checked=checked_path
        self.temporary=tempfile.TemporaryDirectory(dir=home,prefix="program-",ignore_cleanup_errors=True)
        self.folder=Path(self.temporary.name)
        self.held=windows_box.identity()
        self.sid=self.held.__enter__()
        try:
            windows_box.allow(self.folder,self.sid)
            for name in ("work","temp","runtime"):
                (self.folder/name).mkdir()
                windows_box.allow(self.folder/name,self.sid,name!="runtime")
            base=Path(sys.base_prefix)
            for path in [base/"python.exe",*base.glob("*.dll")]:
                shutil.copyfile(path,self.folder/"runtime"/path.name)
            skip=shutil.ignore_patterns("site-packages","__pycache__","test","tests","idlelib","tkinter","ensurepip","lib2to3","turtledemo","pydoc_data")
            for name in ("Lib","DLLs"):
                shutil.copytree(base/name,self.folder/"runtime"/name,ignore=skip)
            (self.folder/"runtime/inside.py").write_text(INSIDE,encoding="utf-8")
        except BaseException:
            self.close()
            raise
        self.number=0

    def close(self):
        self.temporary.cleanup()
        self.held.__exit__(None,None,None)

    def run(self,code,answer,cancel):
        """answer(plugin,tool,arguments) makes one checked call. Returns whether it worked, what was printed and the calls."""
        from .windows_box import launch
        self.number+=1
        calls,program=self.folder/"temp"/f"calls-{self.number}",self.folder/"runtime"/f"program-{self.number}.py"
        calls.mkdir()
        program.write_text(code,encoding="utf-8")
        (self.folder/"output").unlink(missing_ok=True)
        done,over,trouble=[],threading.Event(),[]
        ended=threading.Event()
        class Stop:         # The sandbox watches one flag. The owner's stop and a failed host end the program too.
            is_set=staticmethod(lambda:cancel.is_set() or bool(trouble))
        def serve():
            number=1
            while not over.is_set():
                name=f"{calls.relative_to(self.folder).as_posix()}/{number}.ask"
                if not (self.folder/name).exists():
                    over.wait(.03)
                    continue
                number+=1
                try:
                    reply=self.one(name,answer,done)
                except BaseException as exc:
                    trouble.append(exc)
                    return
                spare=self.folder/"runtime"/"answer.part"
                spare.write_text(json.dumps(reply),encoding="utf-8")
                shutil.copyfile(spare,calls/f"{number-1}.done")
                os.replace(calls/f"{number-1}.done",calls/f"{number-1}.answer")
        worker=threading.Thread(target=serve,daemon=True)
        worker.start()
        try:
            env=dict(SYSTEMROOT=os.environ["SYSTEMROOT"],**{k:str(self.folder/"temp") for k in ("TEMP","TMP","USERPROFILE","APPDATA","LOCALAPPDATA")})
            code_,printed=launch(self.folder,self.sid,[str(self.folder/"runtime/python.exe"),"-I","-S",str(self.folder/"runtime/inside.py"),str(calls),str(program)],
                                 Stop,SECONDS,memory=MEMORY,tail=60_000,env=env)
        except TimeoutError:
            code_,printed=124,"The program took too long and was stopped"
        except InterruptedError:
            if trouble:
                raise trouble[0] from None
            raise
        finally:
            over.set()
            worker.join()
            program.unlink(missing_ok=True)
        return code_==0,printed.strip(),done

    def one(self,name,answer,done):
        """The program wrote this file, so nothing about it is trusted."""
        try:
            path=self.checked(self.folder,name)
            if not path.is_file() or path.stat().st_nlink!=1 or path.stat().st_size>100_000:
                raise ValueError
            asked=json.loads(path.read_text(encoding="utf-8"))
            plugin,tool,arguments=str(asked["plugin"]),str(asked["tool"]),asked["arguments"]
        except (OSError,ValueError,KeyError,TypeError):
            return dict(problem="This call could not be read")
        if len(done)>=CALLS:
            return dict(problem=f"A program can make up to {CALLS} calls")
        done.append(f"{plugin}: {tool}"[:120])
        return answer(plugin,tool,arguments)
