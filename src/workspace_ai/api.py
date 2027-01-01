"""Authenticated management routes. Reads never submit work."""
import asyncio
import json
import os
import secrets
import threading
import time
import uuid
from pathlib import Path
from fastapi import HTTPException,Request
from pydantic import TypeAdapter
from .reliability import guard_secrets, SensitiveContent
from .goals import GoalError
from .control import Task,Store,Controller,Runtime,Stop,Request as AgentRequest,create_project
from .config import Manifest,Slug,checked_path,Limits
from .governance import Governor,free_mib
from .memory import Memory
from .resources import sample
from .context import MemoryItem
from .providers import ROOT,STATE,inspect_provider
from . import documents, workspace, intelligence, strategy, rooms, plugins, sites, native, apps, skills, chats, schedules
from .dashboard_authority import DashboardAuthority, ReviewError


def attach(app,authorize,controller=None,*,provider_reader=None,operator_reader=None):
    ctl=controller or Controller(Store())
    store=ctl.store
    rooms.tidy(store)
    native.tidy(store.home)
    app.state.controller=ctl
    checked={}      # Plugins the owner has just looked at. Only these can be added.
    operator=DashboardAuthority(ctl,ROOT,operator_reader)
    app.state.operator=operator
    def project(pid):
        name=TypeAdapter(Slug).validate_python(pid)
        projects=json.loads((ROOT/"_system/PROJECT_REGISTRY.yaml").read_bytes())["projects"]
        if projects.get(name,{}).get("path")!="Projects/"+name:
            raise PermissionError
        m=Manifest.load(checked_path(ROOT,f"Projects/{name}/PROJECT.yaml"))
        if m.project.id!=name:
            raise ValueError
        return m

    @app.get("/operations")
    def operations(request: Request,rid:str="",pid:str="",event_limit:int=300):
        authorize(request)
        if not 1<=event_limit<=5000:
            raise HTTPException(422,"Invalid event limit")
        result=dict(resources=sample(store.home),runs=store.summary(),free_mib=free_mib(),active=len(ctl.active),
                    decisions=ctl.policy.decisions.pending(),pending=store.ledger.pending())
        result["decisions"]={key:d for key,d in result["decisions"].items()
                             if d.get("kind") not in ("apply_changes","package_download") or d.get("project")==pid}
        m=None
        if pid:
            try:
                m=project(pid)
            except (ValueError,KeyError,OSError):
                pass
        routes=ctl.policy.candidates(m) if m else []
        scopes=sorted(Memory(m,ctl.policy.scopes(m)).scopes) if m else []
        result["access"]=dict(project=bool(m),routes=bool(routes),scopes=scopes,
            database=getattr(app.state,"database_status",lambda:"Unverified")(),
            desktop=bool(routes and m.permissions.desktop),browser=bool(routes and m.permissions.browser))
        result["operator"]=operator.status(m)
        result["forecasts"]=[]
        approval=getattr(ctl.policy,"approval",None)
        if routes and approval and approval.grant.project==pid:
            with store.ledger.transaction() as db:
                for provider,account in approval.accounts.items():
                    item=strategy.forecast(db,provider,account,time.time())
                    if item:
                        result["forecasts"].append(item)
        with store.ledger.transaction() as db:
            result["waiting"]=[dict(id=i,project=p,stage=json.loads(stage)) for i,p,stage in
                db.execute("SELECT id,project,stage FROM runs WHERE status='waiting' ORDER BY started")]
        result["transcript"]=store.transcript(pid,20) if m else []
        # Keep every pending stage and an explicitly selected historic run reachable.
        known={r["id"] for r in result["runs"]}
        for row in result["waiting"]:
            if row["id"] not in known:
                result["runs"].append(dict(id=row["id"],project=row["project"],status="waiting"))
                known.add(row["id"])
        if rid:
            try:
                run_manifest,status,stage=store.run(rid)
                if pid and run_manifest.project.id!=pid:
                    raise HTTPException(404)
                if rid not in known:
                    result["runs"].append(dict(id=rid,project=run_manifest.project.id,status=status))
            except KeyError:
                raise HTTPException(404) from None
            result.update(status=status,stage=stage,attached=rid in ctl.active,
                          events=store.events(rid,event_limit),usage=store.usage(rid))
            stop=ctl.active.get(rid)
            result["quota_waits"]=stop.pending_quota() if stop else []
            result["run_strategy"]=workspace.run_routing(store,rid).get("strategy")
            result["continuable"]=not stop and ctl.continuable(rid,status)
            with store.ledger.transaction() as db:
                result["uncertain"]=db.execute("SELECT count(*) FROM operations WHERE run=? AND status='pending'",(rid,)).fetchone()[0]
                result["recoverable"]=bool(not stop and status in ("running","paused") and not result["uncertain"]
                    and db.execute("SELECT 1 FROM journal WHERE run=? AND event='resume_origin'",(rid,)).fetchone())
        return result

    @app.get("/template")
    def template(request: Request):
        authorize(request)
        return json.loads((ROOT/"_system/templates/project/PROJECT.yaml").read_bytes())

    @app.get("/workspace")
    def workspace_view(request: Request,pid:str,cid:str="",rid:str=""):
        authorize(request)
        try:
            m=project(pid)
            if rid and store.run(rid)[0].project.id!=pid:
                raise PermissionError
            result=workspace.project_view(store,m,ctl.policy.candidates(m))
            if cid:
                result["conversation"]=workspace.conversation(store,pid,cid)
            result["schedules"]=schedules.listing(store,pid)
            result["files"]=workspace.files(store,m,checked_path(ROOT/"Projects",pid),rid or None)
            return result
        except (PermissionError,ValueError,KeyError,OSError):
            raise HTTPException(404,"Project or conversation unavailable") from None

    @app.get("/alerts")
    def alerts(request: Request):
        authorize(request)
        with store.ledger.transaction() as db:
            on=skills.saved(db,"alerts",True)
        return dict(on=on,items=chats.alerts(ctl)+schedules.alerts(store))

    @app.get("/provider-intelligence")
    def provider_intelligence(request: Request,pid:str=""):
        authorize(request)
        try:
            routes=ctl.policy.candidates(project(pid)) if pid else ()
            return intelligence.status(store,routes,pid or None)
        except (PermissionError,ValueError,KeyError,OSError):
            raise HTTPException(404,"Project unavailable") from None

    @app.post("/command")
    async def command(request: Request):
        authorize(request)
        size=request.headers.get("content-length","")
        if not size.isdigit() or int(size)>65536:
            raise HTTPException(413)
        try:
            body=await request.json()
            if not isinstance(body,dict):
                raise ValueError
            return await asyncio.to_thread(act,body)
        except (ReviewError,GoalError) as exc:
            raise HTTPException(422,str(exc)) from None
        except SensitiveContent:
            raise HTTPException(422,"This text looks like it contains a password or key. Remove it and send again.") from None
        except (PermissionError,FileExistsError):
            raise HTTPException(403,"Denied by the release gate, project scope or approval policy") from None
        except (ValueError,KeyError,TypeError,AttributeError):
            raise HTTPException(422,"Invalid request or unresolved settings") from None
        except Exception:
            raise HTTPException(409,"Operation blocked. Check local dependencies and state.") from None

    @app.post("/attach")
    async def attach(request: Request,project_id:str,name:str):
        """A file from this computer, copied into the project."""
        authorize(request)
        size=request.headers.get("content-length","")
        if not size.isdigit() or int(size)>documents.FILE_BYTES:
            raise HTTPException(413,f"Use files of up to {documents.FILE_BYTES//2**20} MB.")
        try:
            m=project(project_id)
            data=await request.body()
            return await asyncio.to_thread(workspace.receive,m,checked_path(ROOT/"Projects",m.project.id),name,data)
        except documents.Unreadable as exc:
            raise HTTPException(422,str(exc)) from None
        except SensitiveContent:
            raise HTTPException(422,"This file looks like it contains a password or key. Remove it and add the file again.") from None
        except UnicodeDecodeError:
            raise HTTPException(422,"This file is not plain text. Save it as UTF-8 text.") from None
        except (PermissionError,KeyError):
            raise HTTPException(403,"This file cannot be added. Its name or the project settings do not allow it.") from None
        except (OSError,ValueError):
            raise HTTPException(422,"This file could not be added.") from None

    def act(b):
        op=b["op"]
        if op=="create":
            m=Manifest.model_validate(b["manifest"])
            if b.get("confirm")!=m.project.id:
                raise PermissionError
            return {"created":create_project(ROOT,STATE,m)}
        if op=="discover":
            if b["provider"] not in ("claude","codex","agy"):
                raise ValueError
            return inspect_provider(b["provider"])
        if op=="refresh_providers":
            names=(b["provider"],) if b.get("provider") else intelligence.NAMES
            intelligence.refresh(store,names,reader=provider_reader or intelligence.collect)
            return {"refreshed":True}
        if op=="decision":
            ctl.policy.decisions.answer(b["token"],b["approve"],b.get("note"))
            return {"recorded":True}
        if op=="emergency":
            with ctl.lock:
                for stop in ctl.active.values():
                    stop.change("cancel")
            return {"signal":"cancel"}
        if op=="operator_lock":
            if not b.get("project"):
                clock.resting=True      # The window was locked, so nothing starts until the owner signs in again.
            return operator.lock(forget=bool(b.get('project')),project=b.get('project'))
        if op=="report":
            return store.report(b["run"])
        if op=="reconcile":
            ctl.reconcile(b["run"],b["operation"],b["outcome"],b["evidence"])
            return {"recorded":True}
        if op=="control":
            with ctl.lock:
                if b["action"] in ("approve","reject","challenge","prioritize"):
                    stage=store.run(b["run"])[2]
                    if not b.get("ticket") or not stage or stage.get("ticket")!=b["ticket"]:
                        raise PermissionError
                if b["action"]=="continue":
                    original,status,_=store.run(b["run"])
                    if ctl.continuable(b["run"],status) and project(original.project.id)!=original:
                        raise GoalError("Access or project settings changed since this goal started. Discard it and send the goal again.")
                ctl.control(b["run"],b["action"],priority=b.get("priority"))
            return {"signal":b["action"]}
        m=project(b["project"])
        if op=="mcp_capture":
            from .interactions import capture
            return capture(ctl,m,b["run"],b["capture"])
        if op=="operator_restore":
            return operator.restore(m)
        if op=="operator_discover":
            return operator.discover(m,b["provider"])
        if op=="operator_prepare":
            return operator.prepare(m,b)
        if op=="operator_unlock":
            return operator.unlock(m,b)
        if op=="new_conversation":
            return {"id":workspace.create(store,m.project.id,b.get("title","New conversation"))}
        if op=="chat_search":
            return dict(chats=chats.search(store,m.project.id,b["query"]))
        if op=="chat_rename":
            return chats.rename(store,m.project.id,b["conversation"],b["title"])
        if op=="chat_delete":
            return chats.delete(ctl,m.project.id,b["conversation"])
        if op=="chat_restore":
            return chats.restore(store,m.project.id,b["conversation"])
        if op=="chat_deleted":
            return dict(chats=chats.deleted(store,m.project.id))
        if op=="alerts":
            if not isinstance(b["on"],bool):
                raise ValueError
            with store.ledger.transaction() as db:
                skills.save(db,"alerts",b["on"])
            return dict(on=b["on"])
        if op=="schedule_save":
            return schedules.save(store,m.project.id,b)
        if op=="schedule_switch":
            return schedules.switch(store,m.project.id,b["id"],b["on"])
        if op=="schedule_remove":
            return schedules.remove(store,m.project.id,b["id"])
        if op=="routing":
            return workspace.save_routing(store,m.project.id,b["routing"],ctl.policy.candidates(m))
        if op=="share_procedure":
            from .capabilities import share
            return share(store,m,b["skill"],b["variant"])
        if op=="strategy":
            return strategy.configure(store,m,b["mode"],b.get("template"),b.get("priority"))
        if op=="revise_project":
            if b.get("confirm")!=m.project.id or Manifest.model_validate(b["expected"])!=m:
                raise PermissionError
            with ctl.lock:
                return workspace.revise(store,ROOT,m,b["objectives"],b["constraints"],b["autonomy"])
        if op in ("file_preview","file_lookup"):
            folder=checked_path(ROOT/"Projects",m.project.id)
            if b.get("run") and store.run(b["run"])[0].project.id!=m.project.id:
                raise PermissionError
            if op=="file_lookup":
                return workspace.artifact_info(m,folder,b["path"])
            return workspace.artifact_preview(m,folder,b["path"])
        if op=="undo_changes":
            from .implementation import undo
            with ctl.lock:
                if any(store.run(rid)[0].project.id==m.project.id for rid in ctl.active):
                    raise BlockingIOError("Wait until the goal has finished")
                record=undo(store.home,ctl.policy.folder(m),m,b["id"])
                store.event(record["run"],"changes_undone",dict(undo=b["id"],files=[f["path"] for f in record["files"]]))
            return dict(files=[f["path"] for f in record["files"]])
        if op=="load":
            return m.model_dump()
        if op in ("goal","steer"):
            from .goals import submit
            with ctl.lock:
                return submit(ctl,m,b)
        if op=="room":
            with ctl.lock:
                return rooms.submit(ctl,m,b)
        if op=="room_mark":
            return rooms.mark(store,m.project.id,b)
        if op=="chat_brief":
            with store.ledger.transaction() as db:
                workspace.setup(db)
                workspace.require(db,m.project.id,b["conversation"])
                if not isinstance(b["use"],bool):
                    raise ValueError
                workspace.use_brief(db,b["conversation"],b["use"])
            return dict(use=b["use"])
        if op=="plugin_check":
            try:
                found=plugins.check(plugins.Place(ctl.policy.folder(m),m),b["name"],b["start"],keys=b.get("keys",[]),signin=b.get("signin") is True)
            except plugins.NeedsOwner as exc:
                return dict(needs=str(exc),signin=b["start"].strip().lower().startswith("http") and not b.get("keys"))
            token=secrets.token_urlsafe(16)
            for _,unused in checked.values():
                plugins.forget(unused)
            checked.clear()
            checked[token]=m.project.id,found
            return dict(token=token,name=found["name"],tools=[dict(name=k,does=v["description"],reads=v["reads"]) for k,v in found["tools"].items()])
        if op=="plugin_add":
            pid,found=checked.get(b["token"],(None,None))
            if pid!=m.project.id or b.get("approved") is not True:
                raise PermissionError
            result=plugins.add(store,pid,found,b["tools"])
            checked.clear()
            return result
        if op=="skill_list":
            return dict(skills=skills.choices(store))
        if op=="skill_switch":
            return skills.switch(store,b["name"],b["on"])
        if op=="instructions":
            return skills.set_wishes(store,b["text"])
        if op=="app_list":
            return apps.choices(store,m.project.id)
        if op=="app_auto":
            if b.get("on") is True and b.get("approved") is not True or not isinstance(b.get("on"),bool):
                raise PermissionError
            return apps.set_auto(store,m.project.id,b["on"])
        if op=="app_switch":
            if b.get("on") is True and b.get("approved") is not True or not isinstance(b.get("on"),bool):
                raise PermissionError
            return apps.switch(store,m.project.id,b["key"],b["on"])
        if op=="site_add":
            if b.get("approved") is not True:
                raise PermissionError
            return sites.sign_in(store,m.project.id,b["address"])
        if op=="site_remove":
            return sites.remove(store,m.project.id,b["host"])
        if op=="plugin_remove":
            return plugins.remove(store,m.project.id,b["name"])
        if op=="start":
            with ctl.lock:
                return {"run":ctl.begin(m,b.get("conversation"))}
        if op=="rollback":
            if b.get("confirm")!=m.project.id:
                raise PermissionError
            store.rollback(m.project.domain,b["revision"],b["reason"])
            return store.history(m.project.domain)
        if op=="history":
            return store.history(m.project.domain)
        if op=="recommend":
            return store.propose(m.project.domain,TypeAdapter(Slug).validate_python(b["category"]))
        if op=="review_policy":
            if b.get("confirm")!=m.project.id:
                raise PermissionError
            store.promote(m.project.domain,b["profile"],b["reason"])
            return store.preference(m.project.domain)
        if op=="chat":
            text=guard_secrets(b["message"].strip())
            if not text or len(text)>2000:
                raise ValueError
            with ctl.lock:
                candidates=ctl.policy.candidates(m)
                if not candidates:
                    raise PermissionError
                cid=b.get("conversation")
                history=store.transcript(m.project.id) if not cid else [
                    dict(role=x["role"],text=x["text"][:600]) for x in workspace.conversation(store,m.project.id,cid)["messages"]
                    if x["status"]=="answered"][-6:]
                attachments,files=b.get("attachments",[]),[]
                if not isinstance(attachments,list) or len(attachments)>3:
                    raise ValueError
                if attachments:
                    folder=ctl.policy.folder(m)
                    if b.get("artifact_run") and store.run(b["artifact_run"])[0].project.id!=m.project.id:
                        raise PermissionError
                    from .goals import ATTACHED_CHARS, attached
                    files=attached(m,folder,attachments,min(ATTACHED_CHARS,m.execution.context_chars//4))
                    history.extend(dict(role="attachment",path=f["path"],text=f["text"]) for f in files)
                rid=uuid.uuid4().hex
                with store.ledger.transaction() as db:
                    workspace.setup(db)
                    if cid and db.execute("""SELECT 1 FROM conversation_runs cr JOIN runs r ON r.id=cr.run
                        WHERE cr.conversation=? AND r.project=? AND r.status='chat'""",(cid,m.project.id)).fetchone():
                        raise BlockingIOError("Conversation already has a pending coordinator response")
                    db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)",
                               (rid,m.project.id,m.model_dump_json(),"chat",time.time(),"null"))
                    workspace.bind(db,m.project.id,rid,cid)
                    if attachments:
                        db.execute("INSERT INTO journal(run,event,payload,ts) VALUES(?,?,?,?)",
                                   (rid,"attachments",json.dumps(attachments),time.time()))
                stop=Stop()
                deadline=threading.Timer(min(m.execution.timeout_seconds,ctl.policy.limits.timeout_seconds),
                                         lambda:stop.change("cancel"))
                deadline.start()
                ctl.active[rid]=stop
            try:
                rt=Runtime(store,ctl.policy,rid,m,stop)
                rt.files=files
                if rt.labels():
                    history.append(dict(role="attached_pictures",**rt.labels()))
                task=Task(id="coordinator",role="coordinator",objective=text,capability="general")
                store.event(rid,"operator",text)
                governor=Governor(store.ledger,ctl.policy.limits)
                c=rt.choose(task,rt.candidates())
                if c is None:
                    raise PermissionError("Coordinator route unavailable")
                req=AgentRequest(project=m.project.id,run=rid,task="coordinator",provider=c.provider,model=c.model)
                with governor.slot(c.provider):
                    result=rt.checked(req,task,{},previous=history)
                store.status(rid,"answered")
                return dict(run=rid,answer=result.summary)
            except Exception:
                store.status(rid,"cancelled" if stop.cancel.is_set() else "blocked")
                raise
            finally:
                deadline.cancel()
                with ctl.lock:
                    ctl.active.pop(rid,None)
        if op in ("recall","retain","promote"):
            memory=Memory(m,ctl.policy.scopes(m))
            if op=="recall":
                if not memory.scopes:
                    raise PermissionError
                return memory.search(b["query"],b.get("task"))
            item=MemoryItem.model_validate(b["record"])
            if op=="promote":
                report=store.report(b["evidence_run"])
                if (report["project"]!=m.project.id or report["status"]!="accepted"
                        or report["remaining_risks"] or item.scope not in ("global","domain")
                        or item.source not in report["criteria"] or not b["evaluation"].strip()):
                    raise PermissionError
                store.event(b["evidence_run"],"promotion_review",
                            dict(scope=item.scope,source=item.source,evaluation=b["evaluation"][:2000]))
            return {"ref":memory.retain(item,approved=b.get("confirm")==m.project.id,
                                        promotion=op=="promote")}
        if op=="export":
            if b.get("confirm")!=m.project.id:
                raise PermissionError
            text=b["text"]
            if not isinstance(text,str) or not text.strip() or len(text)>16000:
                raise ValueError
            output=checked_path(ROOT/"knowledge",m.project.id+"-"+uuid.uuid4().hex+".md")
            with output.open("x",encoding="utf-8") as f:
                f.write(text)
            return {"file":output.name}
        raise ValueError

    clock=app.state.clock=schedules.Clock(ctl,operator,project,act)
