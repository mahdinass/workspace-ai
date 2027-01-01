"""Goals and discussions that start by themselves at a set time.

Nothing here opens the dashboard. A schedule runs only while the owner is signed in to it. A time that passed while it
was closed is made up for once. A scheduled goal goes the same way as one the owner sends, with the same approvals.
"""
import calendar
import json
import re
import threading
import time
import uuid
from datetime import datetime, timedelta

from . import reliability, workspace
from .dashboard_authority import ReviewError
from .goals import GOAL_CHARS, GoalError

EVERY=("day","weekdays","week","month")
MOST=20
TICK=20
AGAIN=600       # Checking the subscriptions again right away would not help.


def setup(db):
    db.execute("CREATE TABLE IF NOT EXISTS schedules(id TEXT PRIMARY KEY,project TEXT,body TEXT,next REAL,created REAL)")


def following(plan,after):
    """The first planned time after this one, in the time of this computer."""
    hour,minute=map(int,plan["at"].split(":"))
    start=datetime.fromtimestamp(after)
    for ahead in range(63):
        day=(start+timedelta(days=ahead)).replace(hour=hour,minute=minute,second=0,microsecond=0)
        last=calendar.monthrange(day.year,day.month)[1]
        fits={"day":True,"weekdays":day.weekday()<5,"week":day.weekday()==plan["day"],"month":day.day==min(plan["day"] or 1,last)}[plan["every"]]
        if fits and day.timestamp()>after:
            return day.timestamp()
    raise ValueError


def save(store,project,b,now=None):
    text=b.get("message")
    if not isinstance(text,str) or not text.strip() or len(text)>GOAL_CHARS:
        raise GoalError(f"Say what should be done, in up to {GOAL_CHARS} characters.")
    kind,every,at,day,mode=b.get("kind","goal"),b.get("every"),b.get("at"),b.get("day"),b.get("mode","auto")
    if (kind not in ("goal","room") or every not in EVERY or mode not in ("auto","fast","thorough") or not isinstance(at,str)
            or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",at)):
        raise GoalError("Choose how often and at what time it should start.")
    if every in ("week","month") and (type(day) is not int or not (0<=day<=6 if every=="week" else 1<=day<=31)):
        raise GoalError("Choose a day.")
    if b.get("approved") is not True:
        raise PermissionError
    plan=dict(text=reliability.guard_secrets(text.strip()),kind=kind,every=every,at=at,day=day if every in ("week","month") else None,mode=mode,on=True,chat=None,last=None)
    with store.ledger.transaction() as db:
        setup(db)
        sid=b.get("id")
        if sid:
            old=get(db,project,sid)
            plan.update(chat=old["chat"],last=old["last"])
        elif db.execute("SELECT count(*) FROM schedules WHERE project=?",(project,)).fetchone()[0]>=MOST:
            raise GoalError(f"A project can have up to {MOST} schedules.")
        sid=sid or uuid.uuid4().hex
        db.execute("INSERT INTO schedules VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body,next=excluded.next",
                   (sid,project,json.dumps(plan),following(plan,now or time.time()),time.time()))
    return dict(id=sid)


def get(db,project,sid):
    row=db.execute("SELECT body FROM schedules WHERE id=? AND project=?",(sid,project)).fetchone()
    if not row:
        raise PermissionError("No such schedule")
    return json.loads(row[0])


def switch(store,project,sid,on,now=None):
    if not isinstance(on,bool):
        raise ValueError
    with store.ledger.transaction() as db:
        setup(db)
        plan=dict(get(db,project,sid),on=on)
        db.execute("UPDATE schedules SET body=?,next=? WHERE id=?",(json.dumps(plan),following(plan,now or time.time()),sid))
    return dict(id=sid,on=on)


def remove(store,project,sid):
    with store.ledger.transaction() as db:
        setup(db)
        get(db,project,sid)
        db.execute("DELETE FROM schedules WHERE id=?",(sid,))
    return dict(removed=sid)


def listing(store,project=None):
    with store.ledger.transaction() as db:
        setup(db)
        rows=db.execute("SELECT id,project,body,next FROM schedules WHERE ? IS NULL OR project=? ORDER BY next",(project,project)).fetchall()
    return [dict(json.loads(body),id=i,project=p,next=at) for i,p,body,at in rows]


class Wait(Exception):
    """It cannot start right now, but it still should. Some reasons only the owner can change."""
    def __init__(self,reason,owner=False):
        super().__init__(reason)
        self.owner=owner


class Clock:
    """Starts what is due. It rests until the owner signs in, and again after the window was locked."""
    def __init__(self,ctl,operator,project,act):
        self.ctl,self.store,self.operator,self.project,self.act=ctl,ctl.store,operator,project,act
        self.resting,self.thread,self.later=True,None,{}

    def wake(self):
        self.resting=False
        if self.thread is None:
            self.thread=threading.Thread(target=self.loop,daemon=True,name="schedules")
            self.thread.start()

    def loop(self):
        pause=threading.Event()
        while not self.operator.closing:
            pause.wait(TICK)
            try:
                self.tick()
            except Exception:
                pass    # A busy database is asked again at the next look.

    def tick(self,now=None):
        now=now or time.time()
        for plan in listing(self.store):
            if self.resting or self.operator.closing:
                return
            if not plan["on"] or plan["next"]>now or self.later.get(plan["id"],0)>now:
                continue
            try:
                chat,run=self.start(plan,now)
                self.note(plan,dict(at=now,run=run),chat=chat,next=following(plan,now))
            except Wait as exc:
                self.note(plan,dict(at=plan["next"],problem=str(exc),waits=True,owner=exc.owner))
            except Exception as exc:
                reason=str(exc) if isinstance(exc,(GoalError,ReviewError)) else "It could not start. Send it as a normal goal to see why."
                self.note(plan,dict(at=now,problem=reason),next=following(plan,now))

    def note(self,plan,last,chat=None,next=None):
        with self.store.ledger.transaction() as db:
            row=db.execute("SELECT body,next FROM schedules WHERE id=?",(plan["id"],)).fetchone()
            if not row or row[1]!=plan["next"]:
                return      # Removed or changed in the meantime.
            body=json.loads(row[0])
            body.update(last=last,chat=chat or body["chat"])
            db.execute("UPDATE schedules SET body=?,next=? WHERE id=?",(json.dumps(body),next or row[1],plan["id"]))

    def start(self,plan,now):
        pid=plan["project"]
        with self.ctl.lock:
            m=self.project(pid)
            if any(self.store.run(rid)[0].project.id!=pid for rid in self.ctl.active):
                raise Wait("Waits until the agents in another project are done.")
            with self.store.ledger.transaction() as db:
                workspace.setup(db)
                busy=db.execute("""SELECT r.id FROM runs r LEFT JOIN conversation_runs c ON c.run=r.id WHERE r.project=?
                    AND r.status IN ('waiting','running','created','paused','chat') AND (r.id NOT IN (SELECT run FROM room_runs) OR c.conversation=?)""",
                    (pid,plan["chat"])).fetchone()
                known=db.execute(f"SELECT 1 FROM conversations WHERE id=? AND project=? AND id NOT IN ({workspace.GONE})",(plan["chat"],pid)).fetchone()
            if busy:
                raise Wait("Waits until the current goal in this project is done or stopped.")
            if not self.ctl.policy.candidates(m):
                self.turn_on(m,plan,now)
            chat=plan["chat"] if known else workspace.create(self.store,pid," ".join(plan["text"].split())[:75])
            body=dict(op=plan["kind"],project=pid,conversation=chat,message=plan["text"])
            if plan["kind"]=="goal":
                body["mode"]=plan["mode"]
            return chat,self.act(body)["run"]

    def turn_on(self,m,plan,now):
        """Only an approval that the owner gave and saved is used again. A schedule never asks for more."""
        held=self.operator.status(None)["project"]
        if held and held!=m.project.id and not self.operator.status(self.project(held)).get("remembered"):
            raise Wait("Waits because agents are on in another project.",True)
        if not self.operator.status(m).get("remembered"):
            raise Wait("Turn on agents in this project, then it starts.",True)
        if self.ctl.active:
            raise Wait("Waits until the agents are done.")
        try:
            self.operator.restore(m)
        except ReviewError as exc:
            self.later[plan["id"]]=now+AGAIN
            raise Wait(str(exc),True) from None


def alerts(store):
    """A schedule that needs the owner or did not start."""
    return [dict(id=f"schedule/{p['id']}/{p['last']['at']}/{p['last']['problem']}",project=p["project"],conversation=None,run=None,
                 title="A scheduled goal did not start" if not p["last"].get("waits") else "A scheduled goal needs you",text=p["last"]["problem"])
            for p in listing(store) if p["on"] and p["last"] and p["last"].get("problem") and p["last"].get("owner",True)]
