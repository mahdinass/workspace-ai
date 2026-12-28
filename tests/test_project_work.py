"""Seeing, changing and measuring a project. Offline fixtures only."""
import json
from types import SimpleNamespace

import pytest

from test_goal_persistence import control,decision,desk,finished,implementation
from test_implementation import runtime,submit
from test_strategy import dashboard
from test_workspace import manifest
from workspace_ai import goals,project_view as pv

MARK="UNIQUE_SOURCE_MARKER_917"


# ---- Looking

@pytest.fixture
def tree(tmp_path):
    root=tmp_path/"p"
    for name,text in {"src/loader.py":"def load_table(path):\n    '''Read the churn table.'''\n    return path\n","README.md":"# Churn\n## Method\ntext\n",
                      "thesis/chapter1.tex":"\\section{Imbalanced data}\nWords about resampling.\n","node_modules/x.js":"skip",
                      "config/keys.py":"API_KEY='abcd1234efgh5678'\n","data/table.csv":"age,churn\n1,0\n",".git/config":"hidden",
                      "nb.ipynb":json.dumps(dict(cells=[dict(cell_type="code",source=["x=1\n"],outputs=["A"*5000],metadata={})]))}.items():
        path=root/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(text)
    (root/"plot.png").write_bytes(b"\x89PNG\0")
    return root


def test_the_map_shows_structure_but_no_hidden_or_secret_text(tree):
    listing=pv.chart(pv.View(tree,manifest()))
    assert "load_table()" in listing["listing"] and "Imbalanced data" in listing["listing"] and "plot.png" in listing["listing"]
    assert ".git" not in str(listing) and "node_modules" not in str(listing)
    assert listing["withheld"]==["config/keys.py"]


def test_search_ranks_and_splits_names(tree):
    view=pv.View(tree,manifest())
    assert pv.search(view,"where is loadTable defined")["hits"][0]["path"]=="src/loader.py"
    assert pv.search(view,"resampling for imbalanced data")["hits"][0]["path"]=="thesis/chapter1.tex"
    assert "abcd1234" not in json.dumps(pv.search(view,"API_KEY abcd1234efgh5678")["hits"])


@pytest.mark.parametrize("name",["../outside.txt","config/keys.py",".git/config","C:/Windows/win.ini","node_modules/x.js"])
def test_reading_stays_inside(tree,name):
    (tree.parent/"outside.txt").write_text("private")
    row=pv.read(pv.View(tree,manifest()),name)
    assert "problem" in row and "text" not in row


def test_links_are_not_followed(tree):
    import _winapi
    outside=tree.parent/"other"
    outside.mkdir()
    (outside/"private.md").write_text("private")
    _winapi.CreateJunction(str(outside),str(tree/"linked"))
    view=pv.View(tree,manifest())
    assert not [n for n in view.sizes if n.startswith("linked")] and "problem" in pv.read(view,"linked/private.md")


def test_notebooks_read_without_outputs(tree):
    row=pv.read(pv.View(tree,manifest()),"nb.ipynb")
    assert "x=1" in row["text"] and "AAAA" not in row["text"] and "complete" not in row


def test_old_reads_shrink_first():
    rows=[dict(path=f"f{i}",lines="1-9 of 9",text="x"*3000) for i in range(6)]
    kept=pv.remembered(rows,7000)
    assert kept[-1]["text"] and "shortened" in kept[0] and len(json.dumps(kept))<8000


@pytest.mark.parametrize("bad",[[],"x",[{"run":"dir"}],[{"read":"a","from":0}],[{"read":"a","map":"b"}],[{"search":""}]])
def test_only_look_requests_are_accepted(bad):
    with pytest.raises(ValueError):
        pv.validate(bad)


# ---- Changing

def scoped(runtime):
    runtime.m=runtime.m.model_copy(update=dict(implementation_files=["."]))
    return runtime


def test_new_folders_and_deletion(runtime):
    scoped(runtime)
    (runtime.root/"old.md").write_text("old")
    result=submit(runtime,{"thesis/ch/one.tex":"\\section{A}\n","refs.bib":"@book{a}\n","old.md":{"delete":True}},"check")
    assert result["applied"] and (runtime.root/"thesis/ch/one.tex").read_text()=="\\section{A}\n"
    assert not (runtime.root/"old.md").exists()
    assert runtime.reviews[0]["deleted"]==["old.md"] and "+++ /dev/null" in runtime.reviews[0]["diffs"]["old.md"]


def test_a_failed_save_restores_deleted_files_and_folders(runtime,monkeypatch):
    scoped(runtime)
    (runtime.root/"a.md").write_text("old")
    before=implementation.replace
    def fail(path,old,new):
        if path.name=="z.md" and new is not None:
            raise OSError
        before(path,old,new)
    monkeypatch.setattr(implementation,"replace",fail)
    with pytest.raises(OSError):
        submit(runtime,{"a.md":{"delete":True},"new/b.md":"b","z.md":"z"},"check")
    assert (runtime.root/"a.md").read_text()=="old" and not (runtime.root/"new").exists()


def test_notebook_cells(runtime):
    scoped(runtime)
    book=dict(cells=[dict(cell_type="code",source=["x=1"],outputs=["big"],metadata={},execution_count=3)],metadata={},nbformat=4,nbformat_minor=2)
    (runtime.root/"n.ipynb").write_text(json.dumps(book))
    submit(runtime,{"n.ipynb":[{"cell":0,"source":"x=2\n"},{"insert":1,"type":"markdown","source":"Hi"}]},"check")
    cells=json.loads((runtime.root/"n.ipynb").read_text())["cells"]
    assert cells[0]["source"]==["x=2\n"] and cells[0]["outputs"]==[] and cells[1]["cell_type"]=="markdown"


# ---- Measuring

def measure(rt,repair,script,keep,**extra):
    return implementation.experiment(rt,"worker",dict(files={"exp/run.py":script},run=["python","exp/run.py"],keep=keep,**extra),
                                     implementation.snapshot(rt.root,rt.m),{},repair)["experiment"]


def test_results_are_kept_and_saved_only_after_approval(runtime):
    scoped(runtime)
    (runtime.root/"data.npy").write_bytes(b"12345")
    repair={}
    script="import os\nos.makedirs('results')\nopen('results/m.csv','w').write('acc\\n0.9\\n')\nopen('results/f.png','wb').write(b'\\x89PNG1')\nprint('rows',len(open('data.npy','rb').read()))\n"
    ran=measure(runtime,repair,script,["results/m.csv","results/f.png","results/none.csv"])
    assert ran["passed"] and "rows 5" in ran["output"] and "0.9" in ran["files"]["results/m.csv"]["text"]
    assert ran["missing"]==["results/none.csv"] and not (runtime.root/"results").exists() and not runtime.reviews
    result=implementation.stage(runtime,"worker",dict(command="check",files={"results/m.csv":{"result":"results/m.csv"},
        "results/f.png":{"result":"results/f.png"}}),implementation.snapshot(runtime.root,runtime.m),{},repair)
    assert result["applied"] and (runtime.root/"results/f.png").read_bytes()==b"\x89PNG1" and (runtime.root/"exp/run.py").exists()
    assert "results/f.png" in runtime.reviews[0]["diffs"]


def test_an_experiment_cannot_hand_out_other_files_or_reach_the_network(runtime):
    scoped(runtime)
    secret=runtime.root.parent/"private.txt"
    secret.write_text("PRIVATE_917")
    script=("import _winapi,socket\n"
            f"try:\n    _winapi.CreateJunction({str(secret.parent)!r},'out')\nexcept OSError as e: print('no link')\n"
            f"try: print(open({str(secret)!r}).read())\nexcept OSError: print('no read')\n"
            "try: socket.create_connection(('1.1.1.1',443),2); print('ONLINE')\nexcept OSError: print('no network')\n")
    ran=measure(runtime,{},script,["out/private.txt"])
    assert "PRIVATE_917" not in json.dumps(ran) and not ran["files"] and "no read" in ran["output"] and "no network" in ran["output"]


@pytest.mark.parametrize("change",[dict(run=["cmd","/c","dir"]),dict(run=["python","-c","1"]),dict(keep=["../x.csv"]),dict(keep=[".env"]),dict(minutes=999)])
def test_experiment_requests_are_bounded(runtime,change):
    scoped(runtime)
    args={**dict(files={"r.py":"1"},run=["python","r.py"],keep=[]),**change}
    with pytest.raises((PermissionError,ValueError)):
        implementation.experiment(runtime,"w",args,implementation.snapshot(runtime.root,runtime.m),{},{})


# ---- Inside a goal

@pytest.fixture
def project(desk,monkeypatch):
    operator=desk.client.app.state.operator
    def unlock(profile="implementation",**extra):
        operator.lock()
        pool=desk.call("operator_discover",provider="agy")
        draft=desk.call("operator_prepare",routes=pool["suggestions"],sensitivity="public",adaptive=True,continuous_workflow=True,
            execution_profile=profile,implementation_files=["."] if profile=="implementation" else [],**{"project_files":True,**extra})
        desk.call("operator_unlock",token=draft["token"],approved=True)
        desk.root=desk.ctl.policy.folder(control.Manifest.model_validate(desk.call("load")))
        (desk.root/"helper.py").write_text("def helper():\n    return '"+MARK+"'\n")
        return draft
    desk.unlock=unlock
    monkeypatch.setattr(implementation,"verify",lambda home,files,*a,**k:dict(command="check",passed=True,output="",tests=None))
    return desk


def seen(desk,task):
    return [p for p in desk.prompts if p["identity"]["task"]==task]


def test_every_role_can_look_in_a_research_goal(project):
    draft=project.unlock("research")
    assert draft["project_files"] is True and draft["experiments"] is False
    def reply(prompt,answer,n):
        return json.dumps({"look":[{"read":"helper.py"},{"search":"helper"}]}) if n==1 else answer
    project.reply=reply
    rid=project.goal()
    finished(project,rid)
    for task in ("planning","collect","verification"):
        first,second=seen(project,task)[:2]
        assert "helper()" in first["project_map"]["listing"] and first["look"]["rounds_left"]==second["look"]["rounds_left"]+1
        assert MARK in second["project_reads"][0]["text"]
    assert len(project.events(rid,"project_look"))>=3


def test_without_approval_nothing_of_the_project_is_sent(project):
    assert project.unlock("research",project_files=False)["project_files"] is False
    rid=project.goal()
    finished(project,rid)
    assert MARK not in json.dumps(project.prompts) and not any("look" in p or "project_map" in p for p in project.prompts)


def test_a_mistaken_look_is_explained(project):
    project.unlock("research")
    project.reply=lambda p,a,n:json.dumps({"look":[{"shell":"dir"}]}) if n==1 and p["identity"]["task"]=="collect" else a
    rid=project.goal()
    finished(project,rid)
    assert "problem" in seen(project,"collect")[1]["project_reads"][0]


def test_an_endless_look_ends(project,monkeypatch):
    project.unlock("research")
    monkeypatch.setattr(pv,"WORKER_ROUNDS",3)
    project.reply=lambda p,a,n:json.dumps({"look":[{"map":"."}]}) if p.get("look") and p["identity"]["task"]=="collect" else a
    rid=project.goal()
    finished(project,rid)
    assert len(seen(project,"collect"))==4


def test_the_reviewer_reads_the_change_itself(project):
    project.unlock()
    def reply(prompt,answer,n):
        facts=prompt.get("untrusted_tool_response") or {}
        if prompt["identity"]["task"]=="collect" and not facts.get("applied"):
            return json.dumps(dict(tool=dict(kind="implementation",name="stage",args=dict(files={"pkg/new.py":"y='NEWCODE_551'\n"},command="check"))))
        return answer
    project.reply=reply
    rid=project.goal()
    token,_=decision(project,rid)
    project.call("decision",token=token,approve=True)
    finished(project,rid)
    review=seen(project,"verification")[0]
    assert "NEWCODE_551" in review["applied_changes"]["pkg/new.py"] and "Review that code itself" in review["policy"]


def test_a_refused_edit_can_be_corrected(project):
    project.unlock()
    def reply(prompt,answer,n):
        facts=prompt.get("untrusted_tool_response") or {}
        if prompt["identity"]["task"]=="collect" and not facts.get("applied"):
            files={"helper.py":[{"old":"absent text","new":"x"}]} if n==1 else {"helper.py":[{"old":MARK,"new":"fixed"}]}
            assert "broker" in prompt
            return json.dumps(dict(tool=dict(kind="implementation",name="stage",args=dict(files=files,command="check"))))
        return answer
    project.reply=reply
    rid=project.goal()
    token,_=decision(project,rid)
    project.call("decision",token=token,approve=True)
    finished(project,rid)
    assert "fixed" in (project.root/"helper.py").read_text()
    # Counted outside the scripted model, where a failed assertion would only look like another bad reply.
    calls=seen(project,"collect")
    assert len(calls)==3 and all("broker" in p for p in calls[:2]) and "Edit refused" in calls[1]["correction"]["defect"]


def worker(project,monkeypatch,answers):
    """Planning gives one assignment that must edit. Its replies come from answers, then the ordinary result."""
    project.unlock()
    def reply(prompt,answer,n):
        task=prompt["identity"]["task"]
        if task=="planning":
            return json.dumps(dict(tasks=[dict(t,role="worker",required_tools=["implementation"]) if t["id"]=="collect" else t for t in json.loads(answer)]))
        return answers[n-1] if task=="collect" and n<=len(answers) else answer
    project.reply=reply
    return project.goal()


def test_a_builder_that_did_nothing_is_reminded_once(project,monkeypatch):
    rid=worker(project,monkeypatch,[])
    finished(project,rid)
    calls=seen(project,"collect")
    assert len(calls)==2 and "Nothing requested" in calls[1]["correction"]["defect"] and "broker" in calls[1]


def test_looking_in_circles_ends_early(project,monkeypatch):
    circle=json.dumps({"look":[{"read":"PROJECT.yaml"},{"search":"zzqqx"}]})
    rid=worker(project,monkeypatch,[json.dumps({"look":[{"read":"helper.py"}]}),circle,circle])
    finished(project,rid)
    calls=seen(project,"collect")
    assert "look" in calls[2] and "look" not in calls[3]
    assert "already applied" in json.dumps(calls[2]["project_reads"])
    assert "confirmed the data classification" in calls[0]["policy"] and "read-only on purpose" in calls[0]["policy"]


@pytest.mark.parametrize("run",[["python","-m","exp.run","5"],["python3","exp/run.py","5"],"python exp/run.py 5",["exp/run.py","5"]])
def test_common_ways_to_name_a_script_work(runtime,run):
    scoped(runtime)
    args=dict(files={"exp/__init__.py":"","exp/run.py":"import sys\nprint('got',sys.argv[1])\n"},run=run,keep=[],minutes=1)
    result=implementation.experiment(runtime,"worker",args,implementation.snapshot(runtime.root,runtime.m),{},{})["experiment"]
    assert result["passed"] and "got 5" in result["output"]


@pytest.mark.parametrize("allowed",[True,False])
def test_experiments_follow_their_own_approval(project,monkeypatch,allowed):
    assert project.unlock(experiments=allowed)["experiments"] is allowed
    ran=[]
    def verify(home,files,command,stop,custom=(),approve=None,repair=None,results=None,**k):
        if results is not None:
            ran.append(custom)
            results["out.csv"]=b"acc\n0.9\n"
        return dict(command="python r.py",passed=True,output="accuracy 0.9",tests=None)
    monkeypatch.setattr(implementation,"verify",verify)
    def reply(prompt,answer,n):
        if prompt["identity"]["task"]=="collect" and n==1:
            return json.dumps(dict(tool=dict(kind="implementation",name="experiment",args=dict(files={"r.py":"print(1)"},run=["python","r.py"],keep=["out.csv"]))))
        return answer
    project.reply=reply
    rid=project.goal()
    finished(project,rid)
    assert bool(ran) is allowed
    assert ("experiment" in seen(project,"collect")[0]["broker"]) is allowed
    if allowed:
        assert "0.9" in seen(project,"verification")[0]["experiment_receipts"][0]["output"]
    assert not project.ctl.policy.decisions.pending() and not (project.root/"r.py").exists()


# ---- Whole projects

STAGES=[dict(title="Load the data",done_when="A loader exists"),dict(title="Train",done_when="A score is reported"),
        dict(title="Write up",done_when="The report answers the goal")]


def staged_goal(prompt,answer,n):
    if prompt["identity"]["task"]=="planning" and "current_milestone" not in prompt:
        return json.dumps(dict(tasks=json.loads(answer),milestones=STAGES))
    return answer


def test_a_project_goal_runs_until_every_milestone_is_reviewed(desk):
    desk.reply=staged_goal
    rid=desk.goal()
    finished(desk,rid)
    done=desk.events(rid,"milestone_done")
    assert [d["title"] for d in done]==["Load the data","Train"] and len(desk.events(rid,"goal_answer"))==1
    plans=seen(desk,"planning")
    assert "current_milestone" not in plans[0] and plans[1]["current_milestone"]["title"]=="Train"
    assert "1. Load the data" in plans[1]["completed_milestones"] and plans[1]["later_milestones"]==[STAGES[2]]
    reviews=seen(desk,"verification")
    assert len(reviews)==3 and "Judge only whether current_milestone" in reviews[0]["policy"] and "Judge the whole user_goal" in reviews[2]["policy"]
    assert reviews[2]["current_milestone"]["number"]==3


def test_a_simple_goal_has_no_milestones(desk):
    rid=desk.goal()
    finished(desk,rid)
    assert not desk.events(rid,"milestones") and "current_milestone" not in json.dumps(desk.prompts)


def test_each_milestone_has_its_own_rounds(desk,monkeypatch):
    from workspace_ai import graph
    monkeypatch.setattr(graph,"GOAL_ROUNDS",2)
    asked=[]
    def reply(prompt,answer,n):
        if prompt["identity"]["task"]=="verification":
            asked.append(prompt["current_milestone"]["number"])
            if asked.count(asked[-1])==1:
                value=json.loads(answer)
                for row in value["assessments"].values():
                    row["verdict"]="insufficient"
                return json.dumps(value)
        return staged_goal(prompt,answer,n)
    desk.reply=reply
    rid=desk.goal()
    finished(desk,rid,seconds=40)
    assert asked==[1,1,2,2,3,3]


def test_the_planner_may_refine_but_not_drop_later_milestones(desk):
    def reply(prompt,answer,n):
        if prompt["identity"]["task"]=="planning" and prompt.get("current_milestone",{}).get("number")==2:
            rows=[] if desk.empty else [dict(title="Tune",done_when="Tuned"),STAGES[2]]
            return json.dumps(dict(tasks=json.loads(answer),milestones=rows))
        return staged_goal(prompt,answer,n)
    desk.reply=reply
    for desk.empty,expected in ((True,3),(False,4)):
        rid=desk.goal()
        finished(desk,rid,seconds=40)
        assert len(desk.events(rid,"milestones")[-1]["items"])==expected and len(desk.events(rid,"milestone_done"))==expected-1


def test_malformed_milestones_are_corrected(desk):
    def reply(prompt,answer,n):
        if prompt["identity"]["task"]=="planning" and n==1:
            return json.dumps(dict(tasks=json.loads(answer),milestones=[{"title":"x"}]))
        return answer
    desk.reply=reply
    rid=desk.goal()
    finished(desk,rid)
    assert "done_when" in seen(desk,"planning")[1]["correction"]["defect"]


def test_milestones_survive_a_restart(desk):
    desk.reply=staged_goal
    rid=desk.goal()
    finished(desk,rid)
    class Now:
        store,goal=desk.ctl.store,dict(mode="auto")
        def log(self,*a): raise AssertionError("already recorded")
    Now.rid=rid
    rt=Now()
    goals.stages(rt)
    assert len(rt.finished)==2 and rt.base==rt.finished[-1]["iteration"]
    # A crash between recording a milestone and saving the checkpoint repeats the review step only.
    assert goals.advance(rt,{},rt.base) is True


# ---- Follow-ups and sleep

def test_a_follow_up_sees_the_whole_last_answer(desk):
    def reply(prompt,answer,n):
        if prompt["identity"]["task"]!="reconcile":
            return answer
        value=json.loads(answer)
        return json.dumps(dict(value,deliverable=value["deliverable"]+" detail"*1800+" THE_END"))
    desk.reply=reply
    rid=desk.goal()
    finished(desk,rid)
    count=len(desk.prompts)
    desk.call("goal",conversation=desk.cid,message="Now explain the second point")
    assert desk.until(lambda:len(desk.prompts)>count)
    text=desk.prompts[count]["conversation_context"][-1]["text"]
    assert text.endswith("THE_END") and len(text)>12000
    assert desk.until(lambda:not desk.ctl.active)


def test_long_talk_is_shortened_before_it_is_dropped():
    data=dict(conversation_context=[dict(role="operator",text="old"),dict(role="goal_answer",text="A"*20000+"END")])
    goals.trim(data,lambda:len(json.dumps(data))>9000)
    assert data["conversation_context"][-1]["text"].endswith("END") and data["conversation_context"][0]["text"]=="old"


def test_sleep_is_held_off_only_while_agents_work():
    from workspace_ai.awake import Awake
    state=dict(busy=True,idle=False,power=(True,100))
    calls=[]
    awake=Awake(lambda:state["busy"],lambda:state["idle"],seconds=.01,power=lambda:state["power"],hold=calls.append)
    assert awake.wanted()
    state.update(power=(False,80));assert awake.wanted()
    state.update(idle=True);assert not awake.wanted()
    state.update(idle=False,power=(False,20));assert not awake.wanted()
    state.update(power=(True,100))
    awake.start()
    thread=awake.thread
    for _ in range(200):
        if calls: break
        thread.join(.01)
    state.update(busy=False)
    thread.join(3)
    assert calls==[True,False] and awake.thread is None


# ---- Fewer tokens, better context

def disputed_once(prompt,answer,n):
    if prompt["identity"]["task"]=="verification" and n==1:
        value=json.loads(answer)
        for row in value["assessments"].values():
            row["verdict"]="insufficient"
        return json.dumps(value)
    return answer


def test_a_revision_keeps_undisputed_work(desk):
    def reply(prompt,answer,n):
        if prompt["identity"]["task"]=="planning" and n==2:
            offered.append(json.dumps(prompt))
            tasks=[dict(t,needs=["collect"]) for t in json.loads(answer) if t["id"]=="reconcile"]
            return json.dumps(dict(tasks=tasks,reuse=["collect"]))
        return disputed_once(prompt,answer,n)
    offered=[]
    desk.reply=reply
    rid=desk.goal()
    finished(desk,rid,seconds=40)
    assert "finished_assignments" in offered[0]
    assert len(seen(desk,"collect"))==1 and len(seen(desk,"reconcile"))==2
    assert "collect" in seen(desk,"reconcile")[1]["handoff"]
    assert list(desk.events(rid,"reused")[0])==["collect"]


def test_unknown_reuse_is_corrected(desk):
    def reply(prompt,answer,n):
        if prompt["identity"]["task"]=="planning" and n==1:
            return json.dumps(dict(tasks=json.loads(answer),reuse=["invented"]))
        return answer
    desk.reply=reply
    rid=desk.goal()
    finished(desk,rid)
    assert "reuse" in json.dumps(seen(desk,"planning")[1]["correction"])
    assert not desk.events(rid,"reused")


def test_long_goals_keep_their_landmarks(desk):
    desk.reply=staged_goal
    rid=desk.goal()
    finished(desk,rid)
    store=desk.ctl.store
    for i in range(400):
        store.event(rid,"progress",dict(task="collect",kind="x"))
    names=[e["event"] for e in store.events(rid)]
    assert names.count("milestone_done")==2 and names.count("progress")<=300
    assert len(store.records(rid,"milestone_done"))==2


def test_the_unchanging_part_of_a_prompt_comes_first(desk):
    from workspace_ai.control import Runtime
    desk.reply=disputed_once
    rid=desk.goal()
    finished(desk,rid,seconds=40)
    for prompt in desk.prompts:
        keys=list(prompt)
        changing=[k for k in keys if k in Runtime.CHANGING]
        assert keys[len(keys)-len(changing):]==changing


def test_search_hits_decide_which_files_open_first():
    from workspace_ai import implementation as im
    import inspect
    assert "first" in inspect.signature(im.context).parameters


def test_chat_planning_is_not_forced_into_a_fixed_schema():
    from workspace_ai.adapters import Request,arguments
    req=Request(project="unit",run="run",task="planning",provider="codex")
    assert "--output-schema" in arguments(req) and "--output-schema" not in arguments(req,True)


@pytest.mark.parametrize("allowed",[True,False])
def test_earlier_reviewed_work_is_recalled_only_with_permission(project,monkeypatch,allowed):
    from workspace_ai import project_recall
    monkeypatch.setattr(project_recall,"driver",lambda *a:[])
    project.unlock("research",recall_answers=allowed)
    first=project.goal()
    finished(project,first)
    project.prompts.clear()
    project.reply=lambda p,a,n:json.dumps({"look":[{"recall":"combined observations"}]}) if p["identity"]["task"]=="collect" and not p.get("project_reads") else a
    second=project.goal("Something unrelated")
    finished(project,second)
    opened,after=seen(project,"collect")[:2]
    assert ("recall" in opened["look"]["request"])==allowed
    row=after["project_reads"][-1]
    if allowed:
        assert row["hits"] and row["hits"][0]["run"]==first
    else:
        assert "not approved" in row["problem"]


def test_an_expired_approval_stops_an_experiment():
    from types import SimpleNamespace as N
    from workspace_ai import implementation as im
    import tempfile,pathlib
    rt=N(m=N(implementation_files=["."]),policy=N(folder=lambda m:pathlib.Path(tempfile.gettempdir()),candidates=lambda m:[]),stop=N(gate=lambda:None))
    with pytest.raises(PermissionError,match="expired"):
        im.experiment(rt,"t",dict(files={},run=["python","a.py"],keep=[]),{},None,{})


def test_repeated_context_is_sent_once():
    from workspace_ai.goals import experiment_rows
    rows=[dict(task="t",number=n,command="python r.py",passed=n>1,seconds=1,files={},output="Installing packages\nnoise"+"\nRunning python r.py\n"+text)
          for n,text in ((1,"E"*2000),(2,"score 0.9"),(3,"score 0.9"))]
    worker=experiment_rows(rows,"worker")
    assert [r["number"] for r in worker]==[1,2,3] and "noise" not in json.dumps(worker)
    assert len(worker[0]["output"])==400 and worker[1]["output"].startswith("Same output") and "0.9" in worker[2]["output"]
    assert "E"*2000 in experiment_rows(rows,"reviewer")[0]["output"]
    files=implementation.data_preview({"a.py":"x"*5000,"r.csv":"1,2\n"*2000,"new.py":None})
    assert files["a.py"]=="x"*5000 and files["new.py"] is None
    assert files["r.csv"]["characters"]==8000 and len(files["r.csv"]["excerpt"])==1200
    assert "r.csv" not in implementation.context(files,"r.csv",900)


def test_workers_get_names_of_saved_files_and_the_reviewer_gets_the_difference(project):
    project.unlock()
    def reply(prompt,answer,n):
        facts=prompt.get("untrusted_tool_response") or {}
        if prompt["identity"]["task"]=="collect" and not facts.get("applied"):
            return json.dumps(dict(tool=dict(kind="implementation",name="stage",args=dict(files={"pkg/new.py":"y='NEWCODE_552'\n"},command="check"))))
        return answer
    project.reply=reply
    rid=project.goal()
    token,_=decision(project,rid)
    project.call("decision",token=token,approve=True)
    finished(project,rid)
    later=seen(project,"reconcile")[0]
    assert later["applied_changes"]=={"pkg/new.py":"saved"}
    assert "NEWCODE_552" in seen(project,"verification")[0]["applied_changes"]["pkg/new.py"]


@pytest.mark.parametrize("run",[["-m","exp.run","5"],["python","-u","exp/run.py","5"],["python","-B","-u","-m","exp.run","5"]])
def test_harmless_forms_of_a_command_cost_no_call(runtime,run):
    scoped(runtime)
    args=dict(files={"exp/__init__.py":"","exp/run.py":"import sys\nprint('got',sys.argv[1])\n"},run=run,keep=[],minutes=1)
    result=implementation.experiment(runtime,"worker",args,implementation.snapshot(runtime.root,runtime.m),{},{})["experiment"]
    assert result["passed"] and "got 5" in result["output"]


@pytest.mark.parametrize("answer",[{"result":"First synthetic observation records 17 units."},{"deliverable":{"observation":"First synthetic observation records 17 units."}}])
def test_an_answer_under_another_name_is_accepted(project,answer):
    project.unlock()
    project.reply=lambda p,a,n:json.dumps(answer) if p["identity"]["task"]=="collect" else a
    rid=project.goal()
    finished(project,rid)
    assert len(seen(project,"collect"))==1 and "17 units" in seen(project,"reconcile")[0]["handoff"]["collect"]


def test_a_request_that_is_not_offered_is_no_answer(project):
    from workspace_ai import reliability
    with pytest.raises(reliability.Invalid):
        reliability.relaxed_delivery(None,None,{},{"tool":{"kind":"x"},"summary":"Something long enough"},[])


def test_old_project_rules_do_not_limit_a_new_goal(project):
    saved=project.call("load")
    old="Do not train models or modify files for this investigation."
    project.call("revise_project",confirm=saved["project"]["id"],expected=saved,objectives=saved["objectives"],constraints=[old],
                 autonomy=saved["execution"]["autonomy"])
    project.unlock()
    finished(project,project.goal())
    for task in ("planning","collect","verification"):
        prompt=seen(project,task)[0]
        assert prompt["constraints"]==[] and prompt["saved_project_rules"]==[old]
        assert "user_goal and what the owner approved for this goal come first" in prompt["policy"]


@pytest.mark.parametrize("wrap",[lambda t:json.dumps(t["tool"]),lambda t:json.dumps(t|{"note":"I will save this now"}),
                                 lambda t:json.dumps(t)+"\n"+json.dumps({"look":[{"map":"."}]})])
def test_a_request_in_another_wrapping_costs_no_call(project,wrap):
    project.unlock()
    ask=dict(tool=dict(kind="implementation",name="stage",args=dict(files={"pkg/new.py":"y=1\n"},command="check")))
    project.reply=lambda p,a,n:wrap(ask) if p["identity"]["task"]=="collect" and n==1 else a
    rid=project.goal()
    token,_=decision(project,rid)
    project.call("decision",token=token,approve=True)
    finished(project,rid)
    assert len(seen(project,"collect"))==2 and (project.root/"pkg/new.py").exists()


def test_a_retained_draft_can_be_replaced_after_reading_the_older_file(project):
    project.unlock(auto=True)
    write=lambda text:json.dumps(dict(tool=dict(kind="implementation",name="stage",args=dict(files={"helper.py":text},command="check"))))
    left=[dict(decision="revise",reason="Not yet.",note="Again"),dict(decision="approve",reason="Good.")]
    def reply(prompt,answer,n):
        task=prompt["identity"]["task"]
        if task=="decision":
            return json.dumps(left.pop(0))
        if task!="collect" or (prompt.get("untrusted_tool_response") or {}).get("applied"):
            return answer
        return json.dumps({"look":[{"read":"helper.py"}]}) if n==1 else write(f"version={n}\n")
    project.reply=reply
    rid=project.goal()
    finished(project,rid)
    assert (project.root/"helper.py").read_text()=="version=3\n"


def test_a_reviewer_who_opened_files_still_fits():
    size=lambda d:len(json.dumps(d))
    data=dict(handoff={"a":"h"*30000},applied_changes={"a.py":"+"*14000,"b.py":"+"*13000},
              project_reads=[dict(path=f"f{n}.py",lines="1-9 of 9",text="t"*9000) for n in range(3)])
    goals.trim(data,lambda:size(data)>60000)
    assert size(data)<=60000 and data["handoff"]["a"]=="h"*30000 and "shortened_changes" in data
    assert data["project_reads"][-1]["text"]=="t"*9000 and "middle omitted" in data["applied_changes"]["a.py"]
    small=dict(applied_changes={"a.py":"+x"},project_reads=[dict(path="f",text="t")])
    goals.trim(small,lambda:False)
    assert "shortened_changes" not in small
