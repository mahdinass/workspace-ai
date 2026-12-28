"""Detached, partial worktrees for reviewed tracked-file proposals. Never merge or publish."""
import hashlib
import subprocess
import uuid
from pathlib import Path
from .providers import environment
from .config import checked_path


def propose(root,home,path,content,base):
    rel=Path(path).as_posix()
    if not checked_path(root,".git").is_dir() or not isinstance(content,str):
        raise PermissionError
    target=checked_path(root,rel)
    if not target.is_file() or target.stat().st_nlink!=1 or target.stat().st_size>1048576:
        raise PermissionError
    if hashlib.sha256(target.read_bytes()).hexdigest()!=base:
        raise PermissionError("Working copy changed")
    folder=checked_path(home,"worktrees/"+uuid.uuid4().hex)
    env=environment()
    env.update(GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="NUL",GIT_TERMINAL_PROMPT="0",
               GIT_NO_LAZY_FETCH="1",GIT_LITERAL_PATHSPECS="1")
    def git(cwd,*args):
        return subprocess.check_output([r"C:\Program Files\Git\cmd\git.exe",
              "-c","core.hooksPath=NUL","-c","core.fsmonitor=false","-c","protocol.allow=never",*args],
              cwd=cwd,env=env,timeout=30,stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    head=git(root,"rev-parse","--verify","HEAD").decode().strip()
    if not git(root,"ls-tree","-z",head,"--",rel).startswith((b"100644 blob ",b"100755 blob ")):
        raise PermissionError("Tracked regular file required")
    if git(root,"cat-file","blob",head+":"+rel).replace(b"\r\n",b"\n")!=target.read_bytes().replace(b"\r\n",b"\n"):
        raise PermissionError("Uncommitted changes")
    folder.parent.mkdir(exist_ok=True)
    git(root,"worktree","add","--no-checkout","--detach",str(folder),head)
    git(folder,"read-tree",head)
    out=checked_path(folder,rel)
    out.parent.mkdir(parents=True,exist_ok=True)
    data=content.encode()
    with out.open("xb") as f:
        f.write(data)
    return dict(worktree=str(folder),path=rel,commit=head,base=base,sha256=hashlib.sha256(data).hexdigest())
