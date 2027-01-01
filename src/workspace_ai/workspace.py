"""Project-scoped conversation index and routing choices in the existing ledger."""
import json
import base64
import re
import time
import uuid
from pathlib import Path

from . import documents, reliability, performance, strategy, capabilities, routing
from .broker import resolve
from .config import Manifest, checked_path, patiently
from .tools import lease

ROLES = ("coordinator", "planner", "research", "worker", "synthesis", "reviewer")
DEFAULT_ROUTING = {"mode":"adaptive","roles":{}}
FIGURES={".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".webp":"image/webp"}
METADATA_ONLY={".pdf",".docx",".xlsx",".pptx",".parquet",".npy",".npz",".tif",".tiff",".svg",".gif",".bmp"}
INBOX="attachments"     # Files the owner adds in the chat are copied here, inside the project.
# Chats the owner deleted. They leave every list, and agents do not read them.
GONE="SELECT conversation FROM chat_gone"
GONE_RUNS=f"SELECT run FROM conversation_runs WHERE conversation IN ({GONE})"
TEXT={".txt",".csv",".md",".py",".json",".yaml",".toml"}


def setup(db):
    db.execute("CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY, project TEXT, title TEXT, created REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS conversation_runs(run TEXT PRIMARY KEY, conversation TEXT REFERENCES conversations(id))")
    db.execute("CREATE TABLE IF NOT EXISTS room_runs(run TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS chat_brief(conversation TEXT PRIMARY KEY, used INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS chat_gone(conversation TEXT PRIMARY KEY, at REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS routing_choices(project TEXT PRIMARY KEY, body TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS run_routing(run TEXT PRIMARY KEY, body TEXT)")


def create(store, project, title):
    title = reliability.guard_secrets(title.strip())
    if not title or len(title)>100:
        raise ValueError("Invalid conversation title")
    cid=uuid.uuid4().hex
    with store.ledger.transaction() as db:
        setup(db)
        db.execute("INSERT INTO conversations VALUES(?,?,?,?)",(cid,project,title,time.time()))
    return cid


def require(db, project, cid):
    if not db.execute(f"SELECT 1 FROM conversations WHERE id=? AND project=? AND id NOT IN ({GONE})",(cid,project)).fetchone():
        raise PermissionError("Conversation outside project")


def uses_brief(db,cid):
    """Whether agents in this chat read the saved project brief. They do until the owner leaves it out."""
    row=db.execute("SELECT used FROM chat_brief WHERE conversation=?",(cid,)).fetchone()
    return not row or bool(row[0])


def use_brief(db,cid,used):
    db.execute("INSERT OR REPLACE INTO chat_brief VALUES(?,?)",(cid,int(used)))


def spent(db,cid):
    """Tokens that the subscriptions reported for this chat."""
    at="json_extract(j.payload,'$.normalized_tokens."
    rows=db.execute(f"""SELECT json_extract(j.payload,'$.provider'),sum({at}input_total')),sum({at}cache_read')),sum({at}output')) FROM conversation_runs c
        JOIN journal j ON j.run=c.run WHERE c.conversation=? AND j.event='transport' AND json_type(j.payload,'$.normalized_tokens')='object' GROUP BY 1""",(cid,)).fetchall()
    total=lambda i:sum(r[i] or 0 for r in rows)
    return dict(input=total(1),cached=total(2),output=total(3),unreported=sorted(r[0] for r in rows if r[1] is None)) if rows else None


def conversation(store, project, cid):
    with store.ledger.transaction() as db:
        setup(db)
        require(db,project,cid)
        rows=db.execute("""SELECT j.event,j.payload,j.ts,r.id,r.status,j.seq FROM conversation_runs cr
            JOIN runs r ON cr.run=r.id JOIN journal j ON j.run=r.id WHERE cr.conversation=? AND r.project=?
            AND j.event IN ('operator','steer','result','goal_answer','room_message','room_plan','room_answer','room_note','room_helper','scan_note') AND (j.event!='result' OR json_extract(j.payload,'$.request.task')='coordinator')
            ORDER BY j.seq""",(cid,project)).fetchall()
        extra=[(event,rid,json.loads(raw)) for event,rid,raw in db.execute("""SELECT j.event,j.run,j.payload FROM conversation_runs cr
            JOIN room_runs o ON o.run=cr.run JOIN journal j ON j.run=cr.run WHERE cr.conversation=?
            AND j.event IN ('room_mark','room_reply','room_found') ORDER BY j.seq""",(cid,))]
        runs=db.execute("SELECT r.id,r.status,r.started,EXISTS(SELECT 1 FROM journal j WHERE j.run=r.id AND j.event='goal'),r.id IN (SELECT run FROM room_runs) FROM conversation_runs cr JOIN runs r ON cr.run=r.id WHERE cr.conversation=? AND r.project=? ORDER BY r.started",(cid,project)).fetchall()
        brief,tokens=uses_brief(db,cid),spent(db,cid)
        attachments={rid:json.loads(raw) for rid,raw in db.execute("""SELECT j.run,j.payload FROM journal j
            JOIN conversation_runs cr ON cr.run=j.run JOIN runs r ON r.id=j.run
            WHERE cr.conversation=? AND r.project=? AND j.event='attachments'""",(cid,project))}
    messages=[]
    for event,raw,at,rid,status,seq in rows:
        data=json.loads(raw)
        owner=event in ("operator","steer")
        messages.append(dict(role="operator" if owner else event,text=data if owner else data["summary"],at=at,run=rid,status=status,id=seq,
                             attachments=attachments.get(rid,[]) if event=="operator" else []))
        if event.startswith("room_"):
            messages[-1].update({k:data[k] for k in ("speaker","model","pages","title","kind","helper","broken","apart") if data.get(k)})
    known={x["id"]:x for x in messages}
    helpers={(x["run"],x["helper"]):x for x in messages if x["role"]=="room_helper"}
    for event,rid,data in extra:
        if event=="room_found":
            helpers[rid,data["helper"]].update(done=True,found=data["summary"],model=data["model"],pages=data["pages"],used=data["used"],broken=data.get("broken"),unread=data.get("unread"))
        elif event=="room_mark":
            known[data["message"]].update(pin=data["pin"],vote=data["vote"])
        elif data["message"] in known and data["to"] in known:
            to=known[data["to"]]
            known[data["message"]]["reply_to"]=dict(id=to["id"],speaker=to.get("speaker","owner"),text=" ".join(to["text"].split())[:200])
    return dict(messages=messages,brief=brief,tokens=tokens,runs=[dict(id=rid,status=status,started=started,goal=bool(goal),room=bool(room)) for rid,status,started,goal,room in runs])


def legacy(store, project):
    with store.ledger.transaction() as db:
        setup(db)
        rows=db.execute("""SELECT j.event,j.payload,j.ts,r.id,r.status FROM journal j JOIN runs r ON j.run=r.id
            LEFT JOIN conversation_runs cr ON cr.run=r.id WHERE r.project=? AND cr.run IS NULL
            AND j.event IN ('operator','result','goal_answer') AND (j.event!='result' OR json_extract(j.payload,'$.request.task')='coordinator')
            ORDER BY j.seq""",(project,)).fetchall()
    return [dict(role=event,text=json.loads(raw) if event=="operator" else json.loads(raw)["summary"],at=at,run=rid,status=status)
            for event,raw,at,rid,status in rows]


def settings(db, project):
    setup(db)
    row=db.execute("SELECT body FROM routing_choices WHERE project=?",(project,)).fetchone()
    return json.loads(row[0]) if row else DEFAULT_ROUTING


def save_routing(store, project, body, candidates):
    if set(body)!={"mode","roles"} or body["mode"] not in ("adaptive","preferred","manual") or not isinstance(body["roles"],dict):
        raise ValueError("Invalid routing configuration")
    allowed={(c.provider,c.model) for c in candidates if c.available}
    if body["mode"]=="manual" and set(body["roles"])!=set(ROLES):
        raise ValueError("Manual routing requires a route for each role")
    for role,choice in body["roles"].items():
        if role not in ROLES or not isinstance(choice,list) or len(choice)!=2 or tuple(choice) not in allowed:
            raise PermissionError("Only authorized routes may be selected")
    with store.ledger.transaction() as db:
        setup(db)
        db.execute("INSERT OR REPLACE INTO routing_choices VALUES(?,?)",(project,json.dumps(body)))
    return body


def bind(db, project, rid, cid=None):
    setup(db)
    if cid:
        require(db,project,cid)
        db.execute("INSERT INTO conversation_runs VALUES(?,?)",(rid,cid))
    # Freeze choices for newly submitted work. Existing checkpoints keep their
    # original adaptive policy, and preferences cannot expand authority.
    manifest,status=db.execute("SELECT manifest,status FROM runs WHERE id=? AND project=?",(rid,project)).fetchone()
    m=Manifest.model_validate_json(manifest)
    config=strategy.options(db,m)
    if status=="chat":
        config.update(template=None,priority=None)
    elif config["template"]=="recommended":
        config["template"]=strategy.recommended(db,m)
    if config["template"]:
        strategy.validated_template(db,m,config["template"])
    frozen=dict(settings(db,project),strategy=config)
    db.execute("INSERT INTO run_routing VALUES(?,?)",(rid,json.dumps(frozen)))


def run_routing(store, rid):
    with store.ledger.transaction() as db:
        setup(db)
        row=db.execute("SELECT body FROM run_routing WHERE run=?",(rid,)).fetchone()
        return json.loads(row[0]) if row else DEFAULT_ROUTING


def project_view(store, m, candidates):
    pid=m.project.id
    with store.ledger.transaction() as db:
        setup(db)
        # A chat is a discussion while its latest entry is one. Turning its plan into a goal makes it a goal chat.
        conversations=[dict(id=cid,title=title,created=created,room=bool(room)) for cid,title,created,room in db.execute(
            f"""SELECT id,title,created,(SELECT r.id IN (SELECT run FROM room_runs) FROM conversation_runs cr JOIN runs r ON r.id=cr.run
               WHERE cr.conversation=conversations.id ORDER BY r.started DESC LIMIT 1) FROM conversations WHERE project=? AND id NOT IN ({GONE}) ORDER BY created DESC""",(pid,))]
        # A run is named after what the owner asked. Runs of the saved brief have no message.
        runs=[dict(id=rid,status=status,started=started,title=title or (room and "Discussion") or None,room=bool(room)) for rid,status,started,title,room in db.execute(
            f"""SELECT id,status,started,(SELECT substr(json_extract(j.payload,'$'),1,160) FROM journal j
               WHERE j.run=runs.id AND j.event='operator' ORDER BY j.seq LIMIT 1),id IN (SELECT run FROM room_runs)
               FROM runs WHERE project=? AND id NOT IN ({GONE_RUNS}) ORDER BY started DESC""",(pid,))]
        remembered=[dict(kind=kind,run=rid,conversation=cid,text=text,at=at) for kind,rid,cid,text,at in db.execute(
            f"""SELECT j.event,r.id,cr.conversation,substr(CASE j.event WHEN 'steer' THEN json_extract(j.payload,'$')
                 ELSE json_extract(g.payload,'$.text') END,1,400),j.ts
               FROM journal j JOIN runs r ON r.id=j.run JOIN journal g ON g.run=r.id AND g.event='goal'
               LEFT JOIN conversation_runs cr ON cr.run=r.id
               WHERE r.project=? AND r.id NOT IN ({GONE_RUNS}) AND (j.event='steer' OR j.event='goal_answer' AND r.status='answered')
               AND json_extract(g.payload,'$.memory_scope') IS NOT NULL ORDER BY j.seq DESC LIMIT 100""",(pid,))]
        route=settings(db,pid)
        history=performance.summary(db,pid)
        groups=performance.History(history).groups
        capacities={(c.provider,c.model):c.capacity for c in candidates}
        for item in history:
            key=tuple(item[k] for k in ("role","capability","complexity","target"))
            capacity=capacities.get((item["provider"],item["model"]))
            if capacity:
                item["operating_tier"]=routing.operating_tier(capacity,item["target"],item,groups[key])
        registry=capabilities.report(db,m)
        config=strategy.options(db,m)
        recommended=strategy.recommended(db,m)
        templates=strategy.library(db,m,recommended,config["template"])
        comparisons=strategy.benchmark(db,pid)
        lessons=strategy.repair_lessons(db,pid)
        from . import plugins, sites
        signed=[s["host"] for s in sites.listing(db,pid)]
        from . import apps, skills
        instructions=skills.saved(db,"instructions","")
        everything=plugins.listing(db,pid)
        connected=[dict(name=p["name"],tools=list(p["tools"]),by=p.get("by"),source=p.get("source"),access="signin" if p.get("signin") else "key" if p.get("vault") else None) for p in everything if not p.get("app")]
        used_apps=[p["name"] for p in everything if p.get("app")]
        apps_auto=apps.settings(db,pid)["auto"]
        speed=[v for v, in db.execute("""SELECT elapsed FROM calls JOIN runs ON calls.run=runs.id
            WHERE project=? AND outcome='returned' AND elapsed>0 ORDER BY calls.rowid DESC LIMIT 50""",(pid,))]
        speed.sort()
        duration=[speed[len(speed)//4],speed[3*len(speed)//4]] if len(speed)>=4 else None
    return dict(manifest=m.model_dump(), conversations=conversations, runs=runs, remembered=remembered, routing=route,registry=registry,
                strategy=config,templates=templates,recommended=recommended,comparisons=comparisons,duration=duration,lessons=lessons,plugins=connected,sites=signed,apps=used_apps,apps_auto=apps_auto,instructions=instructions,
                candidates=[c.model_dump() for c in candidates], learning=history, legacy=legacy(store,pid))


def revise(store, root, expected, objectives, constraints, autonomy):
    """Change the project brief only at a stopped boundary, never a saved run."""
    pid=expected.project.id
    folder=checked_path(root/"Projects",pid)
    path=checked_path(folder,"PROJECT.yaml")
    with lease(store.home/"registry.lock"),lease(store.home/(pid+".run.lock")):
        if Manifest.load(path)!=expected:
            raise BlockingIOError("Project manifest changed")
        with store.ledger.transaction() as db:
            if db.execute("SELECT 1 FROM runs WHERE project=? AND status IN ('created','chat','running','waiting','paused')",(pid,)).fetchone():
                raise PermissionError("Finish or cancel active work before revising its project brief")
            if db.execute("SELECT 1 FROM operations WHERE project=? AND status='pending'",(pid,)).fetchone():
                raise PermissionError("Uncertain operation requires reconciliation")
            body=expected.model_dump()
            body.update(objectives=objectives,constraints=constraints)
            body["execution"]["autonomy"]=autonomy
            revised=Manifest.model_validate(body)
            reliability.guard_secrets(revised.model_dump_json())
            if revised==expected:
                return revised.model_dump()
            temporary=checked_path(folder,"PROJECT.yaml."+uuid.uuid4().hex+".tmp")
            with temporary.open("x",encoding="utf-8") as stream:
                stream.write(revised.model_dump_json(indent=2))
            patiently(lambda: temporary.replace(path))
            strategy.reset_plan(db,pid)
    return revised.model_dump()


def files(store, m, folder, rid=None):
    """Expose only scoped project entrypoints and recorded artifact evidence."""
    entries={path:{"path":path,"kind":kind} for kind,path in m.entrypoints.items()}
    if rid:
        report=store.report(rid)
        if report["project"]!=m.project.id:
            raise PermissionError
        for item in report["artifacts"]:
            if isinstance(item,dict) and isinstance(item.get("path"),str):
                entries[item["path"]]=item
    try:
        for file in sorted(checked_path(folder,INBOX).iterdir())[:200]:
            entries.setdefault(f"{INBOX}/{file.name}",{"path":f"{INBOX}/{file.name}","kind":"attached"})
    except (OSError,ValueError):
        pass
    visible=[]
    for path,item in entries.items():
        try:
            info=artifact_info(m,folder,path)
            visible.append(dict(item,**{key:value for key,value in info.items() if key!="path"}))
        except (PermissionError, OSError, ValueError):
            continue
    return visible


def readable_file(m,folder,path):
    try:
        target=resolve(folder,path,m.permissions.readable_paths)
    except ValueError:
        raise PermissionError("File outside readable project scope") from None
    if target.name.casefold().startswith(("credential","secret","auth.json","tokens.json",".env")):
        raise PermissionError("Restricted file name")
    if not target.is_file():
        raise FileNotFoundError
    return target


def artifact_path(m,folder,path):
    """Operator-only inspection of known artifact formats. Broker stays text-only."""
    target=checked_path(folder,path)
    if target.suffix.lower() not in FIGURES.keys() | METADATA_ONLY:
        return readable_file(m,folder,path)
    if not any(target.is_relative_to(checked_path(folder,p)) for p in m.permissions.readable_paths):
        raise PermissionError
    for part in target.relative_to(folder).parts:
        if part.startswith(".") or part.casefold().startswith(("credential","secret","private","auth","token")):
            raise PermissionError
    if not target.is_file() or target.stat().st_nlink!=1:
        raise PermissionError
    return target


def artifact_info(m,folder,path):
    target=artifact_path(m,folder,path)
    suffix=target.suffix.lower()
    return dict(path=path,bytes=target.stat().st_size,format=suffix,
                attachable=documents.readable(path) or suffix not in FIGURES.keys() | METADATA_ONLY)


def artifact_preview(m,folder,path):
    info=artifact_info(m,folder,path)
    if info["format"] in documents.DOCUMENTS:
        text=documents.load(artifact_path(m,folder,path),pictures=False)[0]
        return dict(**info,text=reliability.guard_secrets(text[:200000]),limited=False)
    if info["attachable"] and not documents.readable(path):
        return read_file(m,folder,path)
    mime=FIGURES.get(info["format"])
    if not mime or info["bytes"]>2*1024*1024:
        return dict(**info,text=None,limited=True)
    target=artifact_path(m,folder,path)
    with target.open("rb") as stream:
        data=stream.read(2*1024*1024+1)
    matches=(mime=="image/png" and data.startswith(b"\x89PNG\r\n\x1a\n") or
             mime=="image/jpeg" and data.startswith(b"\xff\xd8\xff") or
             mime=="image/webp" and data.startswith(b"RIFF") and data[8:12]==b"WEBP")
    if not matches or len(data)>2*1024*1024:
        raise ValueError("Invalid or oversized image artifact")
    return dict(**info,mime=mime,image=base64.b64encode(data).decode("ascii"),limited=False)


def attach(m,folder,paths,room):
    """What agents get from attached files: the text that fits and the number of pictures. Shorter files fit first."""
    found=[]
    for path in paths:
        if documents.readable(path):
            text,pictures=documents.load(artifact_path(m,folder,path),pictures=False)
        else:
            target=readable_file(m,folder,path)
            if target.stat().st_size>2*2**20:
                raise documents.Unreadable("Use text files of up to 2 MB.")
            text,pictures=target.read_bytes().decode("utf-8"),[]
        found.append(dict(path=path,text=reliability.guard_secrets(text),pictures=len(pictures),limited=False))
    for index,item in enumerate(sorted(found,key=lambda f:len(f["text"]))):
        share,size=room//(len(found)-index),len(item["text"])
        if size>share:
            item.update(text=item["text"][:share]+f"\n\n[Cut here by the host. These are the first {share} of {size} characters.]",limited=True)
        room-=min(size,share)
    return found


def pictures(m,folder,paths):
    """The pictures in these files, each with a label that says where it is from."""
    rows=[]
    for path in dict.fromkeys(paths):
        try:
            found=documents.load(artifact_path(m,folder,path))[1]
        except (OSError,ValueError):
            continue        # Moved or changed since it was attached. Its text is already on record.
        alone=Path(path).suffix.lower() in documents.PICTURES
        rows+=[(path if alone else f"{path}, picture {i}",data) for i,(_,data) in enumerate(found,1)]
    return documents.viewable(rows)


def receive(m,folder,name,data):
    """Copy a file the owner chose into the project. Nothing that exists is replaced."""
    name=" ".join(re.sub(r'[<>:"/\\|?*\x00-\x1f]'," ",name).split()).strip(". ")[-120:]
    kind=Path(name).suffix.lower()
    if not documents.readable(name) and kind not in TEXT:
        raise documents.Unreadable("This kind of file cannot be read yet. Use PDF, Word (.docx), a picture or a text file.")
    if not data or len(data)>documents.FILE_BYTES:
        raise documents.Unreadable(f"Use files of up to {documents.FILE_BYTES//2**20} MB that are not empty.")
    if kind in documents.PICTURES and not documents.viewable([(name,data)]):
        raise documents.Unreadable("This picture could not be opened.")
    if not any(checked_path(folder,INBOX).is_relative_to(checked_path(folder,p)) for p in m.permissions.readable_paths):
        raise PermissionError("The project does not allow reading this folder")
    place=checked_path(folder,INBOX)
    place.mkdir(exist_ok=True)
    stem=Path(name).stem
    for number in range(1,1000):
        path=f"{INBOX}/{stem}{f' ({number})' if number>1 else ''}{kind}"
        target=checked_path(folder,path)
        if target.exists():
            if target.is_file() and target.stat().st_size==len(data) and target.read_bytes()==data:
                break
            continue
        with target.open("xb") as stream:
            stream.write(data)
        try:
            attach(m,folder,[path],1000)
        except Exception:
            target.unlink()     # Only the copy made a moment ago.
            raise
        break
    return artifact_info(m,folder,path)


def read_file(m, folder, path, maximum=16000):
    target=readable_file(m,folder,path)
    with target.open("rb") as stream:
        data=stream.read(maximum+1)
    if len(data)>maximum:
        return dict(path=path,text=None,limited=True)
    return dict(path=path,text=reliability.guard_secrets(data.decode("utf-8")),limited=False)
