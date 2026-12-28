"""Per-operation approvals. No arbitrary shell, code evaluation or OAuth handling."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit
import uuid
from .config import checked_path, relative
from .tools import check_args, session, Supervised, lease, HOME, DESKTOP, BROWSER, SERVERS, permitted
from .providers import environment


class ChangesRequested(Exception):
    """The owner wants a revision. Their note is the only instruction it carries."""


class Decisions:
    def __init__(self):
        self.lock=threading.Lock()
        self.items={}

    def pending(self):
        with self.lock:
            return {key:item[0] for key,item in self.items.items() if not item[1].is_set()}

    def answer(self,key,approve,note=None):
        if note is not None and (not isinstance(note,str) or not 1<=len(note.strip())<=2000 or approve):
            raise ValueError("Describe the change in up to 2000 characters")
        with self.lock:
            item=self.items[key]
            if item[1].is_set() or note is not None and item[0].get("kind")!="apply_changes":
                raise PermissionError
            item[2]=approve is True
            item[3]=note.strip() if note else None
            item[1].set()

    def request(self,details,stop,timeout):
        with stop.interval(True):
            return self._wait(details,stop,timeout)

    def _wait(self,details,stop,timeout):
        token=uuid.uuid4().hex
        item=[json.loads(json.dumps(details)),threading.Event(),False,None]
        with self.lock:
            self.items[token]=item
        try:
            end=time.monotonic()+timeout
            while not item[1].wait(.1):
                if stop.cancel.is_set() or time.monotonic()>end:
                    raise InterruptedError
            stop.gate()
            if item[3] and time.monotonic()<=end:
                raise ChangesRequested(item[3])
            if not item[2] or time.monotonic()>end:
                raise PermissionError
        finally:
            with self.lock:
                self.items.pop(token,None)


def resolve(folder,name,paths):
    target=checked_path(folder,name)
    if not any(target.is_relative_to(checked_path(folder,p)) for p in paths):
        raise PermissionError
    if any(part.lower() in {".git",".agent",".ssh",".aws","credentials","secrets"} or
           part.lower().startswith(".env") for part in target.relative_to(folder).parts):
        raise PermissionError
    if target.suffix.lower() not in (".txt",".csv",".md",".py",".json",".yaml",".toml"):
        raise PermissionError
    if target.exists() and (not target.is_file() or target.stat().st_nlink!=1):
        raise PermissionError
    return target


def shared_text(root,entry):
    path=resolve(root,entry.path,[entry.path])
    with path.open("rb") as f:
        content=f.read(8193)
    if len(content)>8192 or hashlib.sha256(content).hexdigest()!=entry.sha256:
        raise PermissionError("Shared reference changed or too large")
    return content.decode("utf-8")


class Broker:
    def __init__(self,queue,runtime):
        self.rt=runtime
        self.queue=queue

    def invoke(self,task,request):
        m=self.rt.m
        grants=m.permissions
        root=self.rt.policy.folder(m)
        kind,name,args=request["kind"],request["name"],request["args"]
        if m.execution_profile=="supervised" and (kind,name)!=("file","read"):
            raise PermissionError
        if set(request)!={"kind","name","args"}:
            raise PermissionError
        if not isinstance(args,dict) or len(json.dumps(args))>8192:
            raise PermissionError
        allowed={"file":{"read","create"},"terminal":set(grants.terminal)&
                 {"git-status","git-diff","python-version"},"browser":BROWSER,"desktop":DESKTOP}
        if kind=="shared" and not args and name in m.resources.references:
            from .providers import ROOT
            entry=self.rt.policy.shared.get(name)
            if not entry:
                raise PermissionError
            self.queue.request(dict(run=self.rt.rid,task=task,shared=name,path=entry.path,
                                    sha256=entry.sha256),self.rt.stop,90)
            self.rt.stop.gate()
            return shared_text(checked_path(ROOT,"Shared_Resources"),entry)
        if kind=="api" and not args and name in self.rt.policy.data_sources:
            from .data import fetch,validate
            url=self.rt.policy.data_sources[name]
            validate(url,self.rt.policy.origins)
            self.queue.request(dict(run=self.rt.rid,task=task,source=name,url=url),self.rt.stop,90)
            data=fetch(url,self.rt.policy.origins)
            self.queue.request(dict(run=self.rt.rid,task=task,forward=data),self.rt.stop,90)
            return data
        if kind in SERVERS and not permitted(m,kind):
            raise PermissionError
        if kind=="browser" and name=="sequence":
            return self.sequence(task,args)
        if kind=="file" and name=="propose" and "git-worktree" in grants.terminal:
            allowed[kind].add(name)
        if kind not in allowed or name not in allowed[kind]:
            raise PermissionError
        if kind in ("browser","desktop") and not getattr(grants,kind):
            raise PermissionError
        if kind in ("desktop","browser"):
            check_args(name,args)
        if kind=="browser" and name=="browser_navigate":
            url=urlsplit(args["url"])
            if (url.scheme!="https" or url.netloc not in self.rt.policy.origins
                    or url.username or url.password):
                raise PermissionError
        if kind=="file":
            paths=grants.readable_paths if name=="read" else grants.writable_paths
            target=resolve(root,args["path"],paths)
            if name=="create" and (target.exists() or target.suffix.lower() not in (".md",".txt",".csv")):
                raise PermissionError
        self.queue.request({"project":m.project.id,"task":task,"run":self.rt.rid,**request},
                           self.rt.stop,m.execution.timeout_seconds)
        self.rt.stop.gate()
        if kind=="file":
            target=resolve(root,args["path"],paths)
            if name=="propose":
                from .worktrees import propose
                with lease(self.rt.store.home/(m.project.id+".write.lock")):
                    receipt=propose(root,self.rt.store.home,args["path"],args["content"],args["base"])
                self.rt.log("artifact",{"task":task,**receipt})
                return receipt
            if name=="read":
                with target.open(encoding="utf-8") as f:
                    return f.read(min(8192,m.execution.context_chars))
            with lease(self.rt.store.home/(m.project.id+".write.lock")):
                with target.open("x",encoding="utf-8") as f:
                    f.write(args["content"])
            receipt={"task":task,"path":args["path"],"sha256":hashlib.sha256(target.read_bytes()).hexdigest()}
            self.rt.log("artifact",receipt)
            return receipt
        if kind=="terminal":
            git=r"C:\Program Files\Git\cmd\git.exe"
            commands={"git-status":[git,"-c","core.fsmonitor=false","--no-optional-locks","status","--short"],
                      "git-diff":[git,"diff","--no-ext-diff","--no-textconv","--stat"],
                      "python-version":[sys.executable,"-I","--version"]}
            if name.startswith("git") and not (root/".git").exists():
                raise PermissionError
            proc=subprocess.run(commands[name],cwd=root,env=environment(),stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10,check=True)
            return proc.stdout[:8192].decode(errors="replace")
        async def run():
            tools=Supervised()
            tools.stopped=False
            async def approved(*_):
                return True
            job=asyncio.create_task(tools.action(m,kind,name,args,approved))
            try:
                while not job.done():
                    if self.rt.stop.cancel.is_set() or self.rt.stop.paused:
                        tools.stop()
                        job.cancel()
                        raise InterruptedError
                    await asyncio.sleep(.05)
                result=job.result()
                if result.is_error:
                    raise RuntimeError("Tool rejected request")
                # Never persist screenshots or silently forward desktop contents.
                texts=[part.text for part in result.content if part.type=="text"]
                return "\n".join(texts)[:8192]
            finally:
                tools.stop()
        text=asyncio.run(run())
        self.queue.request(dict(run=self.rt.rid,task=task,forward=text),self.rt.stop,90)
        return text

    def sequence(self,task,args):
        """A fresh isolated browser per sequence. Every step needs separate consent."""
        steps=args["steps"]
        rt=self.rt
        grants=rt.m.permissions
        if (not permitted(rt.m,"browser") or not isinstance(steps,list) or not 1<=len(steps)<=8
                or steps[0]["name"]!="browser_navigate"):
            raise PermissionError
        for step in steps:
            if step["name"] not in BROWSER or not isinstance(step["args"],dict):
                raise PermissionError
            check_args(step["name"],step["args"])
            if step["name"]=="browser_navigate":
                url=urlsplit(step["args"]["url"])
                if url.scheme!="https" or url.netloc not in set(grants.external_services)&rt.policy.origins:
                    raise PermissionError
        async def visit():
            with lease(HOME/"browser.lock"):
                async with session("browser") as client:
                    text=""
                    for step in steps:
                        details=dict(project=rt.m.project.id,task=task,run=rt.rid,kind="browser",step=step,previous=text)
                        await asyncio.to_thread(self.queue.request,details,rt.stop,90)
                        async with asyncio.timeout(90):
                            call=asyncio.create_task(client.call_tool(step["name"],arguments=step["args"]))
                            while not call.done():
                                if rt.stop.cancel.is_set() or rt.stop.paused:
                                    call.cancel()
                                    raise InterruptedError
                                await asyncio.sleep(.05)
                            result=call.result()
                        if result.is_error:
                            raise RuntimeError("Browser step failed")
                        text="\n".join(x.text for x in result.content if x.type=="text")[:8192]
                    await asyncio.to_thread(self.queue.request,dict(task=task,run=rt.rid,forward=text),rt.stop,90)
                    return text
        return asyncio.run(visit())
