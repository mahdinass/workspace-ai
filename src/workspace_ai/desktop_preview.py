"""Host half of the isolated Tk project desktop MCP."""
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path
from . import windows_box as box
from .config import checked_path


def run(home,files,app,steps,cancel,replay=()):
    """Start a clean copy, repeat earlier successful steps, then perform the new ones."""
    with tempfile.TemporaryDirectory(dir=home,prefix="desktop-") as root, box.identity() as sid:
        folder=Path(root)
        box.prepare(folder,sid)
        runtime=folder/"runtime"
        base=Path(sys.base_prefix)
        for name in ["Lib/tkinter","tcl"]:
            shutil.copytree(base/name,runtime/name)
        work=folder/"work"
        original={}
        for name,text in files.items():
            if text is not None:
                path=checked_path(work,name)
                path.parent.mkdir(exist_ok=True,parents=True)
                path.write_bytes(text.encode())
                original[path.relative_to(work).as_posix()]=hashlib.sha256(text.encode()).digest()
        shutil.copyfile(Path(__file__).with_name("tk_driver.py"),runtime/"driver.py")
        argv=[str(runtime/"python.exe"),"-I","-B",str(runtime/"driver.py"),app,json.dumps([list(replay),steps])]
        code,log=box.execute(folder,sid,argv,cancel,timeout=40,desktop_preview=True)
        if code:
            raise RuntimeError("Isolated desktop preview failed")
        result=json.loads(log.rstrip().splitlines()[-1])
        if not isinstance(result,dict) or not isinstance(result.get("steps"),list):
            raise ValueError("Unexpected preview output")
        # The copy is deleted either way. Report what the application tried to change.
        current={p.relative_to(work).as_posix():hashlib.sha256(p.read_bytes()).digest()
                 for p in work.rglob("*") if p.is_file() and not p.is_symlink()}
        result["discarded_files"]=sorted(n for n in original.keys()|current.keys()
                                         if original.get(n)!=current.get(n))[:12]
        return result
