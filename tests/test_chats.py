"""Searching, renaming and deleting chats, and alerts. Scripted answers only."""
import json

from workspace_ai import chats, project_recall, workspace
from test_rooms import ended, room        # noqa: F401
from test_goal_persistence import desk, finished, implementation  # noqa: F401
from test_project_work import project        # noqa: F401
from test_strategy import dashboard  # noqa: F401


def test_search_finds_names_and_everything_that_was_said(room):
    room.script=lambda me,prompt,n:f"The Ærfugl nests in May, says {me}."
    ended(room,room.say("When do birds breed?"))
    other=room.call("new_conversation",title="Boat engines")["id"]
    find=lambda q:room.call("chat_search",query=q)["chats"]
    hit=find("ærfugl MAY")
    assert [c["id"] for c in hit]==[room.cid] and "nests in May" in hit[0]["text"]
    assert hit[0]["message"] in {m["id"] for m in room.messages()}
    assert [c["id"] for c in find("boat")]==[other] and "text" not in find("boat")[0]
    assert find("birds zebra")==[] and find("  ")==[] and find("%")==[]
    room.call("chat_search",422,query="x"*201)


def test_a_chat_can_be_renamed(room):
    room.call("chat_rename",conversation=room.cid,title="  Field \n notes ")
    assert room.view()["conversations"][0]["title"]=="Field notes"
    room.call("chat_rename",422,conversation=room.cid,title=" ")
    room.call("chat_rename",403,conversation="other",title="x")


def test_a_deleted_chat_leaves_every_list_and_can_come_back(room):
    ended(room,room.say("Secret garden plans"))
    before=room.messages()
    room.call("chat_delete",conversation=room.cid)
    view=room.client.get("/workspace?pid=fixture-demo").json()
    assert view["conversations"]==[] and view["runs"]==[] and room.call("chat_search",query="garden")["chats"]==[]
    assert room.client.get(f"/workspace?pid=fixture-demo&cid={room.cid}").status_code==404
    room.say("Still there?",403)
    room.call("chat_delete",403,conversation=room.cid)
    gone=room.call("chat_deleted")["chats"]
    assert [(c["id"],c["title"]) for c in gone]==[(room.cid,"Ideas")]
    room.call("chat_restore",conversation=room.cid)
    assert room.messages()==before and room.call("chat_deleted")["chats"]==[]
    room.call("chat_restore",403,conversation=room.cid)


def test_work_in_progress_keeps_its_chat(room):
    with room.ctl.store.ledger.transaction() as db:
        workspace.setup(db)
        db.execute("INSERT INTO runs VALUES('r1','fixture-demo','{}','waiting',1,'null')")
        db.execute("INSERT INTO conversation_runs VALUES('r1',?)",(room.cid,))
    room.call("chat_delete",422,conversation=room.cid)
    assert room.view()["conversations"]


def test_agents_forget_the_answers_of_a_deleted_chat(project):
    project.unlock("research",recall_answers=True)
    rid=project.goal()
    finished(project,rid)
    store=project.ctl.store
    with store.ledger.transaction() as db:
        pid,cid=db.execute("SELECT r.project,c.conversation FROM runs r JOIN conversation_runs c ON c.run=r.id WHERE r.id=?",(rid,)).fetchone()
        db.execute("INSERT INTO journal(run,event,payload,ts) VALUES(?,'steer',?,1)",(rid,json.dumps("Always use metres")))
    assert project_recall.reviewed(store,pid,"now") and project_recall.notes(store,pid,"now",{"metres"})
    chats.delete(project.ctl,pid,cid)
    assert not project_recall.reviewed(store,pid,"now") and not project_recall.notes(store,pid,"now",{"metres"})
    assert store.run(rid)[1]=="answered"        # The record itself stays.


def test_alerts_tell_what_ended_or_needs_the_owner(room):
    look=lambda:room.client.get("/alerts").json()
    assert look()==dict(on=True,items=[])
    first=room.say("Ideas?")
    ended(room,first)
    one,=look()["items"]
    assert one["title"]=="The discussion is waiting for you" and one["text"]=="Ideas" and one["conversation"]==room.cid
    assert look()["items"]==[one]
    ended(room,room.say("More?"))
    two,=look()["items"]
    assert two["id"]!=one["id"]
    store=room.ctl.store
    with store.ledger.transaction() as db:
        for rid,status,stage in (("g1","waiting",'{"ticket":"t1"}'),("g2","blocked","null"),("g3","cancelled","null"),("g4","unverified","null")):
            db.execute("INSERT INTO runs VALUES(?,'fixture-demo','{}',?,strftime('%s','now'),?)",(rid,status,stage))
    store.event("g2","goal_interrupted",{})
    titles=lambda:{a["run"]:a["title"] for a in look()["items"] if a["run"]!=two["run"]}
    assert titles()==dict(g1="Your decision is needed",g2="Goal stopped",g4="Goal ended without confirmation")
    store.event("g2","goal_retry",{})
    assert "g2" not in titles()         # It goes on by itself.
    assert room.call("alerts",on=False)["on"] is False and look()["on"] is False
    room.call("alerts",422,on="no")
    assert room.client.get("/alerts",headers={"Authorization":"Bearer wrong"}).status_code==401
