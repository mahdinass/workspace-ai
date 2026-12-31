"""Personal instructions and installed skills. Made-up skill folders only."""
import json
import os
import time

import pytest

from workspace_ai import skills
from test_rooms import ended, helped, room        # noqa: F401
from test_goal_persistence import desk, finished, implementation  # noqa: F401
from test_project_work import project, seen        # noqa: F401
from test_strategy import dashboard  # noqa: F401


@pytest.fixture
def shelf(tmp_path,monkeypatch):
    monkeypatch.setenv("USERPROFILE",str(tmp_path/"me"))
    monkeypatch.setattr(skills,"PLACES",((".claude/skills","claude"),(".codex/skills","codex")))
    def put(app,name,does,body="Do it well.",**more):
        folder=tmp_path/"me"/("."+app)/"skills"/name
        folder.mkdir(parents=True,exist_ok=True)
        (folder/"SKILL.md").write_text(f"---\nname: {name}\ndescription: {does}\n---\n{body}",encoding="utf-8")
        for file,text in more.items():
            (folder/file.replace("__",".")).write_text(text,encoding="utf-8")
        skills.SEEN.clear()
        return folder
    return put


def test_skills_of_both_apps_are_found_once_and_can_be_switched(room,shelf):
    old=shelf("codex","tides","Old copy")
    os.utime(old/"SKILL.md",(1,1))
    shelf("claude","tides","Read tide tables: heights, moon phases")          # Not valid YAML.
    shelf("claude","brainstorming","Ask the owner first")
    rows=room.call("skill_list")["skills"]
    assert [(r["name"],r["app"],r["on"]) for r in rows]==[("brainstorming","Claude",False),("tides","Claude",True)] and "moon phases" in rows[1]["does"]
    room.call("skill_switch",name="tides",on=False)
    room.call("skill_switch",name="brainstorming",on=True)
    assert [r["on"] for r in room.call("skill_list")["skills"]]==[True,False]
    room.call("skill_switch",422,name="other",on=True)


def test_a_helper_opens_a_fitting_skill_and_stays_in_its_folder(room,shelf,tmp_path):
    (tmp_path/"me").mkdir()
    (tmp_path/"me/private.txt").write_text("hidden")
    shelf("codex","tide-tables","Read tide tables and high tide times",table__md="More about tide tables")
    shelf("claude","wine","Judge wine")
    last=helped(room,json.dumps(dict(skill="tide-tables")),json.dumps(dict(skill="tide-tables",file="table.md")),
                json.dumps(dict(skill=[dict(skill="tide-tables",file="../../../private.txt")])),json.dumps(dict(skill="nothing")),"At noon.")
    first=[p for q,p,_ in room.prompts if q.task.startswith("room-help")][0]
    assert [s["name"] for s in first["ways_to_look"]["skill"]["skills"]]==["tide-tables"]
    rows=last["looked_up"]
    assert "Do it well." in rows[0]["result"] and sorted(rows[0]["files"])==["SKILL.md","table.md"] and rows[1]["result"]=="More about tide tables"
    assert "problem" in rows[2] and "problem" in rows[3] and "hidden" not in json.dumps(rows)


def test_a_licence_can_keep_a_skill_with_its_own_app(room,shelf):
    shelf("codex","tide-tables","Read tide tables and high tide times",LICENSE__txt="Copyright. All rights reserved.")
    store=room.ctl.store
    assert skills.fitting(store,"tide tables","codex") and not skills.fitting(store,"tide tables","claude")
    assert "problem" in skills.read(store,"tide-tables","agy") and "result" in skills.read(store,"tide-tables","codex")
    assert room.call("skill_list")["skills"][0]["only"] is True


def test_everyday_words_pick_the_right_skill_and_nothing_else(room,shelf):
    for name,does in (("docx","Word documents"),("xlsx","Spreadsheet files"),("frontend-design","Visual design"),("systematic-debugging","Any bug")):
        shelf("claude",name,does)
    pick=lambda text:[r["name"] for r in skills.fitting(room.ctl.store,text,"agy")]
    assert pick("Make a Word report about my grades")==["docx"] and pick("Put the csv into Excel")==["xlsx"]
    assert pick("Count the words in a text file")==[] and pick("How is the weather?")==[]


def test_instructions_reach_every_agent_and_refuse_secrets(room):
    room.call("instructions",text="  Answer in simple English.  ")
    assert room.view()["instructions"]=="Answer in simple English."
    room.script=lambda me,prompt,n:"HELP research: When?" if n==1 else "At noon." if prompt["assignment"]["id"].startswith("room-help") else "Done.\nNEXT: owner"
    ended(room,room.say("When is high tide?"))
    assert len(room.prompts)>3 and all(p["owner_instructions"]=="Answer in simple English." and "standing wishes" in p["policy"] for _,p,_ in room.prompts)
    room.call("instructions",422,text="x"*3001)
    assert room.client.post("/command",json=dict(op="instructions",project="fixture-demo",text="password = hunter2secret99")).status_code>=400
    room.call("instructions",text="")
    before=len(room.prompts)
    ended(room,room.say("Again?"))
    assert not any("owner_instructions" in p for _,p,_ in room.prompts[before:])


def test_a_workbench_gets_a_copy_of_an_opened_skill(room,shelf,tmp_path):
    from types import SimpleNamespace as Some
    folder=shelf("claude","tide-tables","Tide tables",run__py="print(1)")
    row=skills.read(room.ctl.store,"tide-tables","claude",Some(folder=tmp_path/"bench"))
    assert (tmp_path/"bench/temp/skills/tide-tables/run.py").read_text()=="print(1)" and row["copy"].endswith("temp/skills/tide-tables")
    assert (folder/"run.py").exists()


def test_a_goal_opens_a_skill_and_follows_the_instructions(project,shelf):
    shelf("codex","helper-guide","How to write a helper function")
    project.unlock("research")
    skills.set_wishes(project.ctl.store,"Keep it short.")
    skills.KINDS+=((r".",("helper-guide",)),)
    def reply(prompt,answer,n):
        return json.dumps({"look":[dict(skill="helper-guide")]}) if prompt["identity"]["task"]=="collect" and not prompt.get("project_reads") else answer
    project.reply=reply
    try:
        finished(project,project.goal())
    finally:
        skills.KINDS=skills.KINDS[:-1]
    asked=seen(project,"collect")
    assert asked[0]["look"]["skills"][0]["name"]=="helper-guide" and all(p["owner_instructions"]=="Keep it short." for p in asked)
    assert any("Do it well." in r.get("result","") for r in asked[1]["project_reads"])
