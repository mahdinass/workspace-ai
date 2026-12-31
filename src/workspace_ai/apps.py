"""Apps the owner connected to their own ChatGPT or Claude account, such as Gmail or Notion.

The installed Codex and Claude Code programs hold the sign-ins. Both can list their apps and run one app tool
when the host asks, without a model. So every agent can use an app, and the host alone decides what runs:
only apps the owner switched on for this project, and only tools the service itself marks as reading.
An app is kept as one more plugin of the project (plugins.py).
"""
import json
import os
import re
import subprocess
import threading
import time
import tomllib
from collections import deque
from pathlib import Path
from queue import Empty, Queue

from . import providers, reliability as rules
from .goals import GoalError

SERVICES=dict(codex="ChatGPT",claude="Claude")
START_SECONDS=60
CALL_SECONDS=90
FRESH=600
DAY=86400
# Parts of the ChatGPT app itself. They are not services the owner connected.
INTERNAL={"Automations","Codex Document Control","Hotline","Pets","Plugin Management","Safety Settings","Sites","Sound"}
# A second look at the name, in case a service marks a tool wrongly.
CHANGING=re.compile(r"(?i)^(?:send|create|delete|update|add|remove|post|write|move|set|edit|upload|book|cancel|reply|forward|run|start|share|invite|prepare|trash|archive)(?:[_-]|$)|upload")


def reading(tool,marked):
    return bool(marked) and not CHANGING.search(re.sub(r"^notion-","",tool.rsplit(".",1)[-1]))


class Line:
    """A running program that answers one JSON message per line."""
    def __init__(self,service,gate=lambda:None):
        self.gate,self.number,self.lock=gate,0,threading.Lock()
        self.answers,self.live=Queue(),None
        self.process=subprocess.Popen([str(providers.absolute(service)),*self.arguments()],cwd=providers.STATE,env=providers.environment(),
            creationflags=subprocess.CREATE_NO_WINDOW,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        threading.Thread(target=self.pump,daemon=True).start()
        try:
            self.hello()
        except BaseException:
            self.close()
            raise

    def pump(self):
        try:
            for raw in self.process.stdout:
                try:
                    message=json.loads(raw)
                except ValueError:
                    continue
                if isinstance(message,dict):
                    self.sort(message)
        except (OSError,ValueError):
            pass
        self.answers.put(None)

    def send(self,message):
        self.process.stdin.write(json.dumps(message).encode()+b"\n")
        self.process.stdin.flush()

    def wait(self,key,seconds):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            self.gate()
            try:
                found=self.answers.get(timeout=.2)
            except Empty:
                continue
            if found is None:
                self.answers.put(None)
                break
            if found[0]==key:
                return found[1]
        raise GoalError("The app did not answer")

    def close(self):
        try:
            self.process.stdin.close()
            self.process.wait(timeout=2)
        except (OSError,ValueError,subprocess.TimeoutExpired):
            self.process.kill()

    def apps(self):
        """Connected apps with their reading tools: {id: {name, tools}}."""
        if self.live is None:
            self.live=self.look()
        return self.live

    def call(self,app,tool,arguments):
        with self.lock:
            if tool not in self.apps().get(app,{}).get("tools",{}):
                raise GoalError("This app or tool is not connected for reading any more")
            return self.run(app,tool,arguments)


class ChatGPT(Line):
    def __init__(self,gate=lambda:None):
        self.thread=None
        super().__init__("codex",gate)

    def hello(self):
        self.ask("initialize",dict(clientInfo=dict(name="workspace_ai",version="0.1.0"),capabilities=dict(experimentalApi=True)),START_SECONDS)
        self.send(dict(method="initialized",params={}))

    @staticmethod
    def arguments():
        """Only the apps are needed, so plugins and local servers of the owner's own setup stay off."""
        try:
            servers=tomllib.loads((Path(os.environ["USERPROFILE"])/".codex/config.toml").read_text(encoding="utf-8")).get("mcp_servers",{})
        except (OSError,ValueError,KeyError):
            servers={}
        off=[f"mcp_servers.{name}.enabled=false" for name in servers if re.fullmatch(r"[\w-]+",name)]
        return ["app-server","--listen","stdio://","--disable","plugins",*(x for value in off for x in ("-c",value))]

    def sort(self,message):
        if "id" in message and "method" in message:
            # The service wants a decision or a sign-in. Nobody is there to give one.
            self.send(dict(id=message["id"],error=dict(code=-32601,message="Not available")))
        elif "id" in message:
            self.answers.put((message["id"],message))

    def ask(self,method,params,seconds):
        self.number+=1
        self.send(dict(id=self.number,method=method,params=params))
        answer=self.wait(self.number,seconds)
        if "result" not in answer:
            raise GoalError("ChatGPT's app refused: "+str((answer.get("error") or {}).get("message"))[:200])
        return answer["result"]

    def look(self):
        found,cursor={},None
        while True:
            page=self.ask("mcpServerStatus/list",dict(limit=100,serverName="codex_apps",detail="toolsAndAuthOnly",**({"cursor":cursor} if cursor else {})),START_SECONDS)
            for server in page.get("data",[]):
                for name,tool in (server.get("tools") or {}).items() if server.get("name")=="codex_apps" else ():
                    meta=tool.get("_meta") or {}
                    app,label=meta.get("connector_id") or meta.get("connectorId"),meta.get("connector_name") or meta.get("connectorName")
                    if app and label and label not in INTERNAL and reading(name,(tool.get("annotations") or {}).get("readOnlyHint")):
                        found.setdefault(app,dict(name=label,tools={}))["tools"][name]=dict(
                            description=str(tool.get("description") or tool.get("title") or "")[:600],schema=tool.get("inputSchema") or {},reads=True)
            cursor=page.get("nextCursor")
            if not cursor:
                return found

    def run(self,app,tool,arguments):
        if not self.thread:
            self.thread=self.ask("thread/start",dict(ephemeral=True,cwd=str(providers.STATE),sandbox="read-only",approvalPolicy="never"),START_SECONDS)["thread"]["id"]
        result=self.ask("mcpServer/tool/call",dict(server="codex_apps",threadId=self.thread,tool=tool,arguments=arguments),CALL_SECONDS)
        return plain(result),bool(result.get("isError"))


class Claude(Line):
    def __init__(self,gate=lambda:None):
        super().__init__("claude",gate)

    def hello(self):
        self.ask("initialize",START_SECONDS)

    @staticmethod
    def arguments():
        return ["-p","--verbose","--input-format","stream-json","--output-format","stream-json","--no-session-persistence","--tools","",
                "--permission-mode","dontAsk","--disable-slash-commands","--setting-sources","",
                "--settings",json.dumps({"disableAllHooks":True,"remoteControlAtStartup":False})]

    def sort(self,message):
        if message.get("type")=="control_response":
            self.answers.put((message["response"].get("request_id"),message["response"]))
        elif message.get("type")=="control_request":
            self.send(dict(type="control_response",response=dict(subtype="error",request_id=message.get("request_id"),error="Not available")))

    def ask(self,kind,seconds,**fields):
        self.number+=1
        key=f"apps-{self.number}"
        self.send(dict(type="control_request",request_id=key,request=dict(subtype=kind,**fields)))
        return self.wait(key,seconds)

    def look(self):
        end=time.monotonic()+START_SECONDS
        while True:
            servers=(self.ask("mcp_status",START_SECONDS).get("response") or {}).get("mcpServers") or []
            mine=[s for s in servers if s.get("scope")=="claudeai"]
            # The list can be empty for a moment after the start.
            if mine and all(s.get("status")!="pending" for s in mine) or time.monotonic()>end-(START_SECONDS-15 if not mine else 0):
                break
            self.gate()
            time.sleep(.5)
        found={}
        for server in mine:
            tools={t["name"]:dict(description="",schema={},reads=True) for t in server.get("tools") or []
                   if reading(t["name"],(t.get("annotations") or {}).get("readOnly"))}
            if server.get("status")=="connected" and tools:
                found[server["name"]]=dict(name=server["name"].removeprefix("claude.ai ").strip(),tools=tools)
        return found

    def run(self,app,tool,arguments):
        answer=self.ask("mcp_call",CALL_SECONDS,tool="mcp__"+re.sub(r"[^A-Za-z0-9_-]","_",app)+"__"+tool,arguments=arguments)
        if answer.get("subtype")!="success":
            return str(answer.get("error") or "The app refused"),True
        return plain(answer.get("response") or {}),False


LINES=dict(codex=ChatGPT,claude=Claude)


def plain(result):
    """The text of a tool result. Pictures and files are left out."""
    content=result.get("content")
    if isinstance(content,list):
        content="\n".join(str(c.get("text","")) for c in content if isinstance(c,dict) and c.get("type")=="text")
    if not content and result.get("structuredContent"):
        content=json.dumps(result["structuredContent"],ensure_ascii=False)
    return str(content or "")


# ---- What the owner sees and switches on

RECENT={}


def discover(again=False):
    """Every app of both accounts. A program that is missing or signed out only shortens the list."""
    if not again and RECENT and time.monotonic()-RECENT["at"]<FRESH:
        return RECENT["found"],RECENT["silent"]
    rows,silent=deque(),deque()
    def one(service):
        line=None
        try:
            line=LINES[service]()
            rows.extend(dict(via=service,id=key,**app) for key,app in line.apps().items())
        except Exception:
            silent.append(SERVICES[service])
        finally:
            if line:
                line.close()
    workers=[threading.Thread(target=one,args=(s,)) for s in SERVICES]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    found=sorted(rows,key=lambda a:(a["name"].casefold(),a["via"]))
    RECENT.update(at=time.monotonic()-(FRESH if silent else 0),found=found,silent=sorted(silent))
    return found,RECENT["silent"]


def title(app):
    return re.sub(r"[^\w .-]","",app["name"]).strip()[:26]+" in "+SERVICES[app["via"]]


def settings(db,project):
    """What the owner decided: may agents switch apps on, and which apps stay off."""
    from .skills import saved
    return dict(dict(auto=False,never=[]),**saved(db,"apps/"+project,{}))


def catalog(store,again=False):
    """All apps as last seen. Agents search this list, and an app is looked at again before it is used."""
    from .skills import save, saved
    with store.ledger.transaction() as db:
        kept=saved(db,"app_catalog",{})
    if not again and time.time()-kept.get("at",0)<DAY:
        return kept["apps"]
    found,silent=discover(again)
    # An account that did not answer keeps what was known of it.
    found=found+[a for a in kept.get("apps",[]) if SERVICES[a["via"]] in silent]
    with store.ledger.transaction() as db:
        save(db,"app_catalog",dict(at=time.time() if not silent else 0,apps=found))
    return found


def choices(store,project):
    from .plugins import listing
    found=catalog(store,again=True)
    with store.ledger.transaction() as db:
        on={p["name"]:p.get("by") for p in listing(db,project) if p.get("app")}
        chosen=settings(db,project)
    return dict(apps=[dict(name=a["name"],via=SERVICES[a["via"]],key=title(a),tools=len(a["tools"]),on=title(a) in on,by=on.get(title(a)),
                           never=title(a) in chosen["never"]) for a in found],silent=RECENT["silent"],auto=chosen["auto"])


def set_auto(store,project,on):
    from .skills import save
    if on:
        catalog(store)
    with store.ledger.transaction() as db:
        save(db,"apps/"+project,dict(settings(db,project),auto=on))
    return dict(auto=on)


def switch(store,project,key,on,by="owner"):
    """The owner's choice stays: agents never switch an app back on that the owner switched off."""
    from .plugins import listing, remove
    from .skills import save
    if on:
        app=next((a for a in catalog(store) if title(a)==key),None)
        if not app:
            raise GoalError("This app is not connected any more. Look at the list again.")
    with store.ledger.transaction() as db:
        known=any(p["name"]==key and p.get("app") for p in listing(db,project))
        chosen=settings(db,project)
        if by!="owner" and (not chosen["auto"] or key in chosen["never"]):
            raise GoalError("The owner keeps this app switched off")
        if on:
            body=dict(start="app:"+app["via"],app=dict(via=app["via"],id=app["id"]),tools=app["tools"],by=by)
            db.execute("INSERT OR REPLACE INTO plugins VALUES(?,?,?,?)",(project,key,json.dumps(body),time.time()))
        if by=="owner":
            save(db,"apps/"+project,dict(chosen,never=[k for k in chosen["never"] if k!=key]+([] if on else [key])))
    if not on and known:
        remove(store,project,key)
    return dict(app=key,on=on)


class Reach:
    """The apps that are still off, for agents that may switch them on themselves."""
    def __init__(self,store,project,log):
        self.store,self.project,self.log=store,project,log

    def apps(self,again=False):
        with self.store.ledger.transaction() as db:
            chosen=settings(db,self.project)
        if not chosen["auto"]:
            return []
        return [dict(name=title(a),tools=a["tools"],app=dict(via=a["via"],id=a["id"])) for a in catalog(self.store,again) if title(a) not in chosen["never"]]

    def need(self,name):
        """Switch on the app that an agent uses now, or return None when there is no such app."""
        if not any(a["name"]==name for a in self.apps()):
            return None
        from .plugins import listing
        switch(self.store,self.project,name,True,by="agents")
        self.log("scan_note",dict(summary=f"Switched on {name} for this project, because an agent needed it."))
        with self.store.ledger.transaction() as db:
            return next(p for p in listing(db,self.project) if p["name"]==name)


# ---- Running one tool

def call(lines,plugin,tool,arguments,gate):
    """Run one reading tool. lines keeps the programs that already run for this work."""
    service=plugin["app"]["via"]
    line=lines.get(service)
    if not line or line.process.poll() is not None:
        line=lines[service]=LINES[service](gate)
    text,failed=line.call(plugin["app"]["id"],tool,arguments)
    text=rules.redact(text)
    schema=plugin["tools"][tool]["schema"]
    return text,failed,schema if failed and schema and len(json.dumps(schema))<4000 else None
