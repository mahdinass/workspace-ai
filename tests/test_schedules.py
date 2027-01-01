"""Scheduled goals. Made-up times and scripted answers only."""
import time
from datetime import datetime

import pytest

from workspace_ai import schedules
from test_rooms import ended, room        # noqa: F401
from test_goal_persistence import desk, finished, implementation  # noqa: F401
from test_project_work import project        # noqa: F401
from test_strategy import dashboard  # noqa: F401

at=lambda *a:datetime(*a).timestamp()


@pytest.mark.parametrize("every,day,after,expected",[
    ("day",None,(2027,1,1,7,59),(2027,1,1,8,0)),("day",None,(2027,1,1,8,0),(2027,1,2,8,0)),
    ("weekdays",None,(2027,1,1,9,0),(2027,1,4,8,0)),("week",0,(2027,1,1,9,0),(2027,1,4,8,0)),
    ("week",4,(2027,1,1,8,0),(2027,1,8,8,0)),("month",31,(2027,1,31,9,0),(2027,2,28,8,0)),("month",1,(2027,1,1,8,0),(2027,2,1,8,0))])
def test_the_next_time(every,day,after,expected):
    assert schedules.following(dict(every=every,day=day,at="08:00"),at(*after))==at(*expected)


@pytest.fixture
def clock(room):
    clock=room.client.app.state.clock
    clock.resting=False
    clock.thread=object()       # The tests move the time themselves.
    def add(message="What is new?",code=200,**kw):
        return room.call("schedule_save",code,**{**dict(message=message,kind="room",every="day",at="08:00",approved=True),**kw}).get("id")
    room.clock,room.add=clock,add
    room.plan=lambda:room.view()["schedules"][0]
    room.due=lambda:room.plan()["next"]+5
    return room


def test_it_starts_once_when_due_and_keeps_to_one_chat(clock):
    clock.add()
    clock.clock.tick(clock.due()-60)
    assert clock.plan()["last"] is None
    late=clock.due()+3*86400        # The dashboard was closed for three days.
    clock.clock.tick(late)
    plan=clock.plan()
    ended(clock,plan["last"]["run"])
    assert plan["next"]==schedules.following(plan,late)>late
    clock.clock.tick(late+10)
    assert clock.plan()["last"]==plan["last"]
    assert [c["title"] for c in clock.view()["conversations"]][0]=="What is new?"
    clock.clock.tick(clock.due())
    second=clock.plan()
    ended(clock,second["last"]["run"])
    assert second["chat"]==plan["chat"] and second["last"]["run"]!=plan["last"]["run"]
    clock.call("chat_delete",conversation=plan["chat"])
    clock.clock.tick(clock.due())
    ended(clock,clock.plan()["last"]["run"])
    assert clock.plan()["chat"]!=plan["chat"]       # A deleted chat is not filled again.


def test_it_waits_for_the_owner_and_for_other_work(clock):
    clock.add()
    now=clock.due()
    clock.client.post("/command",json=dict(op="operator_lock"))
    assert clock.clock.resting
    clock.clock.tick(now)
    assert clock.plan()["last"] is None         # A locked window starts nothing.
    clock.client.get("/status")
    assert not clock.clock.resting
    with clock.ctl.store.ledger.transaction() as db:
        db.execute("INSERT INTO runs VALUES('busy','fixture-demo','{}','waiting',1,'null')")
    clock.clock.tick(now)
    last=clock.plan()["last"]
    assert last["waits"] and "current goal" in last["problem"] and clock.plan()["next"]<now
    alerts=lambda:[a["title"] for a in clock.client.get("/alerts").json()["items"] if a["id"].startswith("schedule")]
    assert alerts()==[]
    with clock.ctl.store.ledger.transaction() as db:
        db.execute("DELETE FROM runs WHERE id='busy'")
    clock.client.post("/command",json=dict(op="operator_lock"))
    clock.client.get("/status")
    clock.client.app.state.operator.lock(forget=True,project="fixture-demo")
    before=len(clock.prompts)
    clock.clock.tick(now)
    assert "Turn on agents" in clock.plan()["last"]["problem"] and alerts()==["A scheduled goal needs you"] and len(clock.prompts)==before


def test_a_saved_approval_is_used_again_but_never_widened(clock,monkeypatch):
    clock.add()
    operator,asked=clock.client.app.state.operator,[]
    clock.client.post("/command",json=dict(op="operator_lock"))
    clock.client.get("/status")
    status=operator.status
    monkeypatch.setattr(operator,"status",lambda m:dict(status(m),remembered=True))
    def restore(m):
        asked.append(m.project.id)
        raise schedules.ReviewError("Cannot verify the subscription.")
    monkeypatch.setattr(operator,"restore",restore)
    now=clock.due()
    for later in (0,20,40):
        clock.clock.tick(now+later)
    assert asked==["fixture-demo"] and "Cannot verify" in clock.plan()["last"]["problem"]
    clock.clock.tick(now+schedules.AGAIN+1)
    assert len(asked)==2


def test_a_problem_moves_on_to_the_next_time(clock,monkeypatch):
    clock.add()
    monkeypatch.setattr(clock.clock,"act",lambda b:(_ for _ in ()).throw(schedules.GoalError("This cannot start.")))
    now=clock.due()
    clock.clock.tick(now)
    assert clock.plan()["last"]["problem"]=="This cannot start." and clock.plan()["next"]>now
    assert [a["title"] for a in clock.client.get("/alerts").json()["items"]]==["A scheduled goal did not start"]


def test_the_owner_changes_pauses_and_removes_it(clock):
    sid=clock.add()
    clock.add("Something else",id=sid,every="week",day=2,at="17:30")
    assert (clock.plan()["text"],clock.plan()["day"],clock.plan()["at"])==("Something else",2,"17:30")
    due=clock.due()
    clock.call("schedule_switch",id=sid,on=False)
    clock.clock.tick(due)
    assert clock.plan()["last"] is None and clock.plan()["on"] is False
    clock.call("schedule_remove",id=sid)
    assert clock.view()["schedules"]==[]
    clock.call("schedule_remove",403,id=sid)
    for bad in (dict(at="25:00"),dict(every="hour"),dict(every="week"),dict(every="month",day=32),dict(message=" "),dict(kind="other")):
        clock.add(**bad,code=422)
    clock.add(approved=False,code=403)
    clock.add("password = hunter2secret99",code=422)


def test_a_scheduled_goal_runs_like_one_the_owner_sends(project):
    project.unlock("research")
    clock=project.client.app.state.clock
    clock.resting,clock.thread=False,object()
    store=project.ctl.store
    pid=clock.operator.status(None)["project"]
    schedules.save(store,pid,dict(message="Sum up the notes",every="day",at="08:00",approved=True))
    clock.tick(schedules.listing(store)[0]["next"]+1)
    rid=schedules.listing(store)[0]["last"]["run"]
    finished(project,rid)
    assert store.records(rid,"goal")[0]["data"]["text"]=="Sum up the notes"
