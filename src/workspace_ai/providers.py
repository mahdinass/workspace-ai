"""Subscription transports. No API keys, no proxies, no credential files."""
import base64
import json
import os
import re
import subprocess
import tempfile
import time
import threading
from contextlib import nullcontext
from pathlib import Path
from queue import Queue, Empty
from .adapters import CAPABILITIES, executable, execute, probe, together
from .process import run

ROOT=Path(os.environ.get("WORKSPACE_AI_ROOT") or Path(__file__).resolve().parents[2]/"workspace")
STATE=Path(os.environ["LOCALAPPDATA"])/"WorkspaceAI"
MODEL=re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,119}")
SESSION=re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,149}")


def environment():
    allowed=("SYSTEMROOT","USERPROFILE","APPDATA","LOCALAPPDATA","PROGRAMFILES",
             "PROGRAMFILES(X86)","TEMP","TMP","COMSPEC","USERNAME","HOMEDRIVE",
             "HOMEPATH","PATHEXT","SYSTEMDRIVE","WINDIR","PROGRAMDATA")
    env={k:os.environ[k] for k in allowed if k in os.environ}
    env.update(PATH=os.environ["SYSTEMROOT"]+r"\System32;C:\Program Files\Git\cmd;C:\Program Files\nodejs",
               NO_COLOR="1",HINDSIGHT_DISABLE_HOOKS="1",DO_NOT_TRACK="1",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",DISABLE_TELEMETRY="1")
    return env


def claude_usage_environment():
    # The umbrella switch can suppress get_usage itself. This environment is
    # exclusive to the control-only subprocess, never inference or auth probes.
    env=environment()
    del env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"]
    env.update(DISABLE_AUTOUPDATER="1",DISABLE_ERROR_REPORTING="1",DISABLE_BUG_COMMAND="1",
               DISABLE_FEEDBACK_COMMAND="1",CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY="1",
               CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK="1",CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1",
               CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS="1")
    return env


def absolute(provider):
    reg=json.loads((ROOT/"_system/TOOL_REGISTRY.yaml").read_bytes())
    path=executable(reg,provider)
    if not path.resolve().is_relative_to(Path(os.environ["USERPROFILE"])/"AppData"):
        raise ValueError("Unreviewed CLI path")
    return path


def codex_catalog(path,info=None,*,telemetry=None):
    """Read-only discovery. Never open a thread or turn."""
    with subprocess.Popen([path,"app-server","--listen","stdio://"],cwd=STATE,
                          creationflags=subprocess.CREATE_NO_WINDOW,env=environment(),
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
        messages=Queue()
        def pump():
            for raw in proc.stdout:
                try:
                    obj=json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(obj,dict):
                    continue
                if obj.get("id") in range(1,100) and "method" not in obj:
                    if telemetry is not None and obj["id"]==4 and "result" in obj:
                        telemetry["latest_limits"]=obj["result"]
                    messages.put(obj)
                elif telemetry is not None and obj.get("method")=="account/rateLimits/updated":
                    telemetry["latest_limits"]=obj.get("params",{})
        threading.Thread(target=pump,daemon=True).start()
        def send(method,params,idx=None):
            o={"method":method,"params":params}
            if idx:
                o["id"]=idx
            proc.stdin.write(json.dumps(o).encode()+b"\n")
            proc.stdin.flush()
            if idx:
                # No answer or an error usually means the network is away. Callers wait and look again.
                try:
                    msg=messages.get(timeout=15)
                except Empty:
                    raise ConnectionError("Catalog unavailable") from None
                if msg["id"]!=idx or "error" in msg:
                    raise ConnectionError("Catalog unavailable")
                return msg["result"]
        try:
            send("initialize",{"clientInfo":{"name":"workspace_ai","version":"0.1.0"}},1)
            send("initialized",{})
            data=send("model/list",{"limit":100},2)
            entries=list(data.get("data",[]))
            cursor=data.get("nextCursor")
            for page in range(5,25):
                if not cursor:
                    break
                data=send("model/list",{"limit":100,"cursor":cursor},page)
                entries.extend(data.get("data",[]))
                cursor=data.get("nextCursor")
            if telemetry is not None:
                telemetry["models"]=entries
                telemetry["catalog_partial"]=bool(cursor)
                account=send("account/read",{"refreshToken":False},3).get("account") or {}
                telemetry["account"]={k:account.get(k) for k in ("type","planType")}
                telemetry["limits"]=send("account/rateLimits/read",{},4)
                # Newer installed versions may expose account token activity as well.
                try:
                    telemetry["usage"]=send("account/usage/read",{},25).get("summary")
                except (ValueError,TimeoutError,Empty):
                    pass
            if info is not None:
                from .diagnostics import digest
                from .routing import catalog_efforts
                info["efforts"] = catalog_efforts(entries)
                account=send("account/read",{"refreshToken":False},3).get("account") or {}
                if account.get("type")=="chatgpt" and account.get("email"):
                    info["account"]=digest(json.dumps([account["email"],account.get("planType")]))
                limits=send("account/rateLimits/read",{},4)["rateLimits"]
                first,week=limits["primary"],limits["secondary"]
                if (limits.get("credits") or {}).get("hasCredits") is not False:
                    raise PermissionError("Codex credit fallback cannot be excluded")
                if first["windowDurationMins"]==300 and week["windowDurationMins"]==10080:
                    info["quota"]=(100-max(first["usedPercent"],week["usedPercent"]),
                                   min(first["resetsAt"],week["resetsAt"]))
            return [x["model"] for x in entries if not x.get("hidden")]
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


def gemini_pro(model):
    return bool(re.fullmatch(r"gemini-(?:4-)?(?:helium|neon)-(?:low|medium|high)",model))


def inspect_provider(name,*,binding=False):
    path=absolute(name)
    info=probe(path,name,binding=True) if binding or name=="claude" else probe(path,name)
    account=info.get("account")
    if not binding:
        info.pop("account",None)
    info["interfaces"]=CAPABILITIES[name]
    info["models"]=[]
    info["quota"]=None
    if not info["signed_in"]:
        return info
    if name=="codex":
        models=codex_catalog(path,info) if binding else codex_catalog(path)
    elif name=="agy":
        def ask(what):
            return subprocess.check_output([path,what],cwd=STATE,env=environment(),stderr=subprocess.DEVNULL,timeout=45).decode()
        lines,*usage=together(*[lambda what=what:ask(what) for what in (("models","usage") if binding else ("models",))])
        models=[x.split("\t")[0] for x in lines.splitlines() if "\t" in x]
        if binding:
            from datetime import datetime
            windows={}
            for line in usage[0].splitlines():
                parts=line.split("\t")
                if len(parts)==4 and parts[0]=="Gemini Models" and parts[2].endswith("%"):
                    reset=datetime.fromisoformat(parts[3])
                    if reset.tzinfo:
                        windows[parts[1]]=(float(parts[2][:-1]),reset.timestamp())
            if {"Weekly Limit Remaining","Five Hour Limit Remaining"}<=windows.keys():
                info["quota"]=tuple(map(min,zip(windows["Weekly Limit Remaining"],windows["Five Hour Limit Remaining"])))
    elif name=="claude":
        from . import claude_metadata
        if not account or not info.get("version"):
            return info
        args,data=frame(name,["-p","--verbose","--input-format","stream-json","--output-format","stream-json",
                              "--no-session-persistence","--tools","","--permission-mode","dontAsk"],
                        claude_metadata.INITIALIZE,None)
        # A fresh CLI can advertise usage support but return a null snapshot.
        # Retry once in a separate process, keeping both reads under one deadline.
        deadline=time.monotonic()+30
        details={}
        for attempt in range(2):
            if attempt:
                if deadline-time.monotonic()<6:
                    break
                time.sleep(2)
            try:
                code,raw=run([str(path),*args],data,STATE,deadline-time.monotonic(),
                             env=claude_usage_environment(),reply=claude_metadata.handshake())
                if code:
                    break
                result=claude_metadata.decode(raw)
            except (TimeoutError,ValueError,KeyError,TypeError,AttributeError):
                break
            retry=result.pop("retry_empty")
            if retry:
                result["usage_status"]="empty"
            details=result
            if not retry:
                break
        after=probe(path,name,binding=True)
        if (not after.get("signed_in") or after.get("account")!=account or after.get("version")!=info["version"]
                or after.get("included_usage_only") is False):
            raise PermissionError("Claude account changed during discovery")
        info.update(details)
        return info
    info["models"]=[m for m in models if MODEL.fullmatch(m) and (name!="agy" or gemini_pro(m))]
    return info


CLAUDE_WEB="WebSearch,WebFetch"


def sandbox_options():
    return ["-c",'windows.sandbox="mxc"',"-c",'permissions.workonly.filesystem={":root"="deny",":minimal"="read",":workspace_roots"={"."="read"}}',
            "-c","permissions.workonly.network.enabled=false"]


SUFFIX={"image/png":".png","image/jpeg":".jpg","image/webp":".webp"}


def claude_message(data,images):
    return (json.dumps({"type":"user","message":{"role":"user","content":[
        {"type":"text","text":data.decode()},
        *({"type":"image","source":{"type":"base64","media_type":mime,"data":base64.b64encode(image).decode()}} for mime,image in images)]}})+"\n").encode()


# Codex loads the apps of the owner's ChatGPT account, their installed plugins, a browser and helpers of its own into
# every call. Agents reach apps only through the host (apps.py), which knows what the owner switched on.
CLOSED=("apps","plugins","remote_plugin","browser_use","browser_use_external","computer_use","in_app_browser","image_generation","hooks",
        "tool_suggest","skill_mcp_dependency_install","goals","workspace_dependencies","fast_mode","ultrafast_mode")


def closed():
    return [x for name in CLOSED for x in ("--disable",name)]+["-c","agents.enabled=false"]


def frame(provider,args,data,session,images=(),web=False):
    """Images are extra input to the same call: (type, bytes) for Claude, files in a private folder for the others.

    web adds the provider's own search and page reading. Files, commands and MCP stay unavailable."""
    args=list(args)
    if session and not SESSION.fullmatch(session):
        raise ValueError("Invalid session")
    if provider=="agy":
        deny=[x+"(*)" for x in ("read_file","write_file","read_url","execute_url",
              "download_url","command","unsandboxed","mcp") if not (web and x=="read_url" or images and x=="read_file")]
        # Gemini opens pictures with its file tool. The call then runs in a folder that holds only these pictures.
        # Any file outside it would need a confirmation, which a call without a person never gets.
        allow=(["read_url(*)"] if web else [])+[f"read_file({Path(images[0]).parent.as_posix()})"] if images else ["read_url(*)"] if web else []
        rules={"deny":deny,**({"allow":allow} if allow else {})}
        if images:
            data+=("\n\nPictures belong to this message. Before you answer, open each of them with read_file, in this order:\n"+
                   "\n".join(str(p) for p in images)+"\nOpen no other file.").encode()
        args=args[1:]+["--no-server","--sandbox","--mode","plan","--input-format","stream-json","--settings",json.dumps({"permissions":rules})]
        if session:
            args+=["--conversation",session]
        data=(json.dumps({"event":"user","message":{"role":"user","content":data.decode()}})+"\n").encode()
    elif provider=="codex":
        args[1:1]=sandbox_options()+["-c",'default_permissions="workonly"',"-c",'approval_policy="never"',
                   *closed(),"--disable","shell_tool","--disable","unified_exec","-c",'web_search="'+("live" if web else "disabled")+'"',"--ignore-user-config","--ignore-rules","--skip-git-repo-check"]
        if images:
            # The variadic option must precede another flag, never the final prompt marker.
            args[1:1]=["--image",*map(str,images)]
        if session:
            args[-1:]=["resume",session,"-"]
    else:
        if web:
            args[args.index("--tools")+1]=CLAUDE_WEB
            args+=["--allowedTools",CLAUDE_WEB]
        if images:
            args+=["--input-format","stream-json"]
            data=claude_message(data,images)
        args+=["--restricted","--safe-mode","--strict-mcp-config","--disable-slash-commands","--setting-sources","",
               "--settings",json.dumps({"disableAllHooks":True,"fastMode":False,"remoteControlAtStartup":False})]
        if session:
            args+=["--resume",session]
    return args,data


class Transport:
    """Operator-supplied authority is never read from task content or manifests."""
    def __init__(self,req,folder,authorize,cancel,timeout,session=None):
        self.req,self.folder,self.authorize=req,folder,authorize
        self.cancel,self.timeout,self.session=cancel,timeout,session
        self.images=[]
        self.web=False
        self.bench=None         # A private project copy. The app then works there with its own tools.

    def __call__(self,args,data,event):
        req=self.req
        if not self.authorize(req,self.session) or self.cancel.is_set():
            raise PermissionError("No provider grant")
        from .adapters import eligible
        if not eligible(req.model):
            raise PermissionError("Unapproved model class")
        path=absolute(req.provider)
        if not probe(path,req.provider)["signed_in"]:
            raise PermissionError("Authentication unavailable")
        with tempfile.TemporaryDirectory(dir=STATE,prefix="view-") if self.images and req.provider!="claude" else nullcontext() as folder:
            images=self.images
            if folder:
                images=[Path(folder)/f"picture-{i:02}{SUFFIX[mime]}" for i,(mime,_) in enumerate(self.images,1)]
                for path_,(_,raw) in zip(images,self.images):
                    path_.write_bytes(raw)
            argv,stdin=(self.bench.frame if self.bench else frame)(req.provider,args,data,self.session,images,self.web)
            if self.cancel.is_set() or not self.authorize(req,self.session):
                raise PermissionError("Grant expired")
            if self.bench:
                code,_=run([str(path),*argv],stdin,self.bench.work,self.timeout,self.cancel,event,self.bench.environment(),room=64*2**20)
                return code
            code,_=run([str(path),*argv],stdin,folder if folder and req.provider=="agy" else self.folder,self.timeout,self.cancel,event,environment())
            return code


if __name__=="__main__":
    import sys
    if len(sys.argv)>1:
        from .intelligence import main
        main()
    else:
        for provider in CAPABILITIES:
            try:
                print(provider,json.dumps(inspect_provider(provider)),flush=True)
            except Exception as exc:
                print(provider,type(exc).__name__,flush=True)
