"""Finding, naming and deleting chats, and what the owner should be told about.

A deleted chat leaves every list, and agents no longer read it. Its records stay in the ledger, because allowance,
saved changes and receipts point to them. So it can also be brought back.
"""
import json
import time

from . import reliability, workspace
from .goals import GoalError

SAID=("operator","steer","result","goal_answer","room_message","room_plan","room_answer","room_found")
OPEN=("created","chat","running","waiting","paused")
FOUND=30
RECENT=7*86400


def rename(store,project,cid,title):
    if not isinstance(title,str) or not title.strip() or len(title.strip())>100:
        raise GoalError("Use a name of up to 100 characters.")
    title=reliability.guard_secrets(" ".join(title.split()))
    with store.ledger.transaction() as db:
        workspace.setup(db)
        workspace.require(db,project,cid)
        db.execute("UPDATE conversations SET title=? WHERE id=?",(title,cid))
    return dict(id=cid,title=title)


def delete(ctl,project,cid):
    with ctl.lock,ctl.store.ledger.transaction() as db:
        workspace.setup(db)
        workspace.require(db,project,cid)
        rows=db.execute("SELECT r.id,r.status FROM conversation_runs c JOIN runs r ON r.id=c.run WHERE c.conversation=?",(cid,)).fetchall()
        if any(rid in ctl.active or status in OPEN for rid,status in rows):
            raise GoalError("Something in this chat is not finished. Stop it first, then delete the chat.")
        db.execute("INSERT OR REPLACE INTO chat_gone VALUES(?,?)",(cid,time.time()))
    return dict(deleted=cid)


def restore(store,project,cid):
    with store.ledger.transaction() as db:
        workspace.setup(db)
        if not db.execute("SELECT 1 FROM conversations c JOIN chat_gone g ON g.conversation=c.id WHERE c.id=? AND c.project=?",(cid,project)).fetchone():
            raise PermissionError("No such deleted chat")
        db.execute("DELETE FROM chat_gone WHERE conversation=?",(cid,))
    return dict(id=cid)


def deleted(store,project):
    with store.ledger.transaction() as db:
        workspace.setup(db)
        return [dict(id=i,title=t,at=at) for i,t,at in db.execute("""SELECT c.id,c.title,g.at FROM conversations c JOIN chat_gone g
            ON g.conversation=c.id WHERE c.project=? ORDER BY g.at DESC""",(project,))]


def search(store,project,text):
    """Chats whose name or messages hold every word, newest first, with the place where it was said."""
    if not isinstance(text,str) or len(text)>200:
        raise ValueError
    words=text.casefold().split()
    if not words:
        return []
    with store.ledger.transaction() as db:
        workspace.setup(db)
        chats=db.execute(f"SELECT id,title FROM conversations WHERE project=? AND id NOT IN ({workspace.GONE}) ORDER BY created DESC",(project,)).fetchall()
        rows=db.execute(f"""SELECT c.conversation,j.seq,j.event,j.payload FROM conversation_runs c JOIN conversations v ON v.id=c.conversation
            JOIN journal j ON j.run=c.run WHERE v.project=? AND j.event IN ({','.join('?'*len(SAID))})
            AND (j.event!='result' OR json_extract(j.payload,'$.request.task')='coordinator') ORDER BY j.seq DESC""",(project,*SAID)).fetchall()
    places={}
    for cid,seq,event,raw in rows:
        if cid in places:
            continue
        value=json.loads(raw)
        said=" ".join((value if isinstance(value,str) else value.get("summary") or "").split())
        if all(w in said.casefold() for w in words):
            at=max(0,said.casefold().find(words[0])-30)
            places[cid]=dict(message=None if event=="room_found" else seq,text=("…" if at else "")+said[at:at+110])
    return [dict(id=cid,title=title,**places.get(cid,{})) for cid,title in chats
            if cid in places or all(w in title.casefold() for w in words)][:FOUND]


# ---- What the owner should hear about while looking at something else

ENDS=dict(accepted="Goal finished",answered="Goal finished",unverified="Goal ended without confirmation",blocked="Goal stopped",
          failed="Goal stopped",rejected="Goal stopped",waiting="Your decision is needed")


def alerts(ctl):
    """The latest state of each chat that ended or needs the owner. The page compares it with what it saw before."""
    found=[]
    with ctl.store.ledger.transaction() as db:
        workspace.setup(db)
        rows=db.execute(f"""SELECT r.id,r.project,r.status,r.stage,c.conversation,v.title,r.id IN (SELECT run FROM room_runs),
                EXISTS(SELECT 1 FROM journal j WHERE j.run=r.id AND j.event='goal'),
                (SELECT event FROM journal j WHERE j.run=r.id AND j.event IN ('goal_interrupted','goal_retry','goal_continued') ORDER BY j.seq DESC LIMIT 1),
                (SELECT count(*) FROM journal j WHERE j.run=r.id AND j.event='goal_continued')
            FROM runs r LEFT JOIN conversation_runs c ON c.run=r.id LEFT JOIN conversations v ON v.id=c.conversation
            WHERE r.started>? AND (c.conversation IS NULL OR c.conversation NOT IN ({workspace.GONE})) ORDER BY r.started DESC""",(time.time()-RECENT,)).fetchall()
    seen=set()
    for rid,project,status,stage,cid,title,room,goal,last,again in rows:
        if cid in seen and cid:
            continue        # Only the latest entry of a chat counts.
        seen.add(cid)
        if status not in ENDS or status=="blocked" and last=="goal_retry":
            continue        # It is still going, the owner stopped it, or it continues by itself.
        what="The discussion is waiting for you" if room else "Your answer is ready" if status=="answered" and not goal else ENDS[status]
        ticket=(json.loads(stage) or {}).get("ticket","") if status=="waiting" and stage else ""
        found.append(dict(id=f"{rid}/{status}/{again}/{ticket}",project=project,conversation=cid,run=rid,title=what,text=(title or project)[:120]))
    for token,row in ctl.policy.decisions.pending().items():
        found.append(dict(id="decision/"+token,project=row.get("project"),conversation=None,run=row.get("run"),title=ENDS["waiting"],text=row.get("project") or ""))
    return found
