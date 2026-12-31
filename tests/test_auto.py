"""Auto mode: the orchestrator answers for the owner, inside the same limits. Offline fixtures only."""
import json
from types import SimpleNamespace

import pytest

from test_goal_persistence import control,decision,desk,finished,implementation
from test_implementation import runtime,submit
from test_project_work import MARK,measure,project,scoped,seen
from test_strategy import dashboard
from workspace_ai import auto,package_fetch

FILES={"pkg/new.py":"y='NEWCODE_551'\n"}


def stage(files):
    return json.dumps(dict(tool=dict(kind="implementation",name="stage",args=dict(files=files,command="check"))))


def scripted(project,verdicts,files=FILES,reader=None):
    """The worker proposes files once, and again after each request for revision."""
    left=list(verdicts)
    def reply(prompt,answer,n):
        task=prompt["identity"]["task"]
        facts=prompt.get("untrusted_tool_response") or {}
        if task=="decision":
            return json.dumps(left.pop(0)) if left else answer
        if task=="change-reader":
            return json.dumps(reader or dict(summary="Adds a constant.",concerns=[]))
        if task=="collect" and not facts.get("applied") and not facts.get("declined"):
            return stage(files if not facts else {"pkg/new.py":[{"old":"y='","new":"y='FIXED_"}]})
        return answer
    project.reply=reply


YES=dict(decision="approve",reason="It does what the goal asks.")


def test_a_goal_saves_files_without_the_owner(project):
    assert project.unlock(auto=True)["auto"] is True
    scripted(project,[YES])
    rid=project.goal()
    finished(project,rid)
    assert (project.root/"pkg/new.py").read_text()==FILES["pkg/new.py"]
    made=project.events(rid,"decision_made")
    assert [(d["by"],d["decision"],d["reason"]) for d in made]==[("orchestrator","approve",YES["reason"])]
    question=seen(project,"decision")[0]
    assert "NEWCODE_551" in question["proposal"]["pkg/new.py"] and question["host_facts"]["checks"]["passed"] is True
    assert not seen(project,"change-reader") and not project.ctl.policy.decisions.pending()


def test_the_orchestrator_sees_what_the_runs_printed(runtime,monkeypatch):
    log,asked=[],[]
    asking(runtime,log,auto=True,job=SimpleNamespace(objective="Check it"))
    log.append(dict(event="experiment",data=dict(command="python check.py",passed=True,files={"m.csv":"x"},
        output="Installing packages\nProcessing demo\nRunning python check.py\nAll values match")))
    monkeypatch.setattr(auto,"ask",lambda rt,name,objective,c,contract,data,parse:asked.append((contract,data)) or YES)
    details=dict(diffs={"a.py":"+x=1"},deleted=[],checks=dict(command="pytest",passed=True,tests=1))
    for back in ([],["again"]*auto.SENDBACKS):
        auto.changes(runtime,"w",details,set(),dict(sendbacks=back))
    assert asked[0][1]["recorded_runs"]==[dict(command="python check.py",passed=True,kept_files=["m.csv"],output="python check.py\nAll values match")]
    assert "last round" not in asked[0][0] and "last round" in asked[1][0] and "revise" not in asked[1][0].split("}")[0]


def test_long_changes_go_through_a_reader(project):
    project.unlock(auto=True)
    files={"pkg/long.py":"".join(f"value_{i}={i}\n" for i in range(4000))}
    scripted(project,[YES],files,dict(summary="Adds 4000 constants.",concerns=["value_7 is wrong"]))
    rid=project.goal()
    finished(project,rid)
    read="".join(t for p in seen(project,"change-reader") for t in p["proposal"].values())
    assert "+value_0=0" in read and "+value_3999=3999" in read
    question=seen(project,"decision")[0]
    assert "proposal" not in question and "value_7 is wrong" in json.dumps(question["report"]) and "value_3999" not in json.dumps(question)


def test_a_revision_is_requested_and_is_not_the_owners_word(project):
    project.unlock(auto=True)
    scripted(project,[dict(decision="revise",reason="The name is wrong.",note="Rename the constant"),YES])
    rid=project.goal()
    finished(project,rid)
    assert "FIXED_" in (project.root/"pkg/new.py").read_text()
    second=seen(project,"collect")[1]
    assert second["untrusted_tool_response"]["changes_requested"]=="Rename the constant" and "The orchestrator reviewed" in second["broker"]["request"]
    assert not project.events(rid,"steer")
    assert seen(project,"decision")[1]["host_facts"]["earlier_requests_for_revision"]==["Rename the constant"]


def test_revisions_end_with_a_yes_or_no(project):
    project.unlock(auto=True)
    again=dict(decision="revise",reason="Not yet.",note="Again")
    scripted(project,[again]*auto.SENDBACKS+[again,dict(decision="decline",reason="It never got right.")])
    rid=project.goal()
    finished(project,rid)
    assert not (project.root/"pkg").exists() and len(project.events(rid,"changes_requested"))==auto.SENDBACKS
    assert project.events(rid,"changes_declined")[0]["note"]=="It never got right."


def test_without_a_usable_verdict_the_owner_decides(project):
    project.unlock(auto=True)
    scripted(project,[dict(decision="yes please",reason="x")]*3)
    rid=project.goal()
    token,detail=decision(project,rid)
    assert detail["kind"]=="apply_changes" and not (project.root/"pkg").exists()
    project.call("decision",token=token,approve=True)
    finished(project,rid)
    assert [d["by"] for d in project.events(rid,"decision_made")]==["owner"]


@pytest.mark.parametrize("why",["unread","long"])
def test_a_change_nobody_read_goes_to_the_owner(project,monkeypatch,why):
    project.unlock(auto=True)
    if why=="long":
        monkeypatch.setattr(auto,"PARTS",0)
    scripted(project,[YES],{"pkg/long.py":"".join(f"value_{i}={i}\n" for i in range(1500))},dict(summary=""))
    rid=project.goal()
    token,detail=decision(project,rid)
    assert detail["kind"]=="apply_changes" and not seen(project,"decision") and not (project.root/"pkg").exists()
    project.call("decision",token=token,approve=True)
    finished(project,rid)


@pytest.mark.parametrize("extra",[{},{"auto":False}])
def test_it_is_off_unless_the_owner_turned_it_on(project,extra):
    assert project.unlock(**extra)["auto"] is False
    scripted(project,[YES])
    rid=project.goal()
    token,_=decision(project,rid)
    assert not seen(project,"decision")
    project.call("decision",token=token,approve=True)
    finished(project,rid)


def test_an_older_approval_is_shown_again(project):
    project.unlock()
    shown=project.client.get("/operations",params=dict(pid="fixture-demo")).json()["operator"]
    assert shown["outdated"] is True
    project.unlock(auto=False)
    assert project.client.get("/operations",params=dict(pid="fixture-demo")).json()["operator"]["outdated"] is False


def test_judging_calls_have_no_web(project,monkeypatch):
    project.unlock(auto=True,open_web=True)
    web={}
    original=control.execute
    def execute(req,prompt,**k):
        web[req.task]=k["transport"].web
        return original(req,prompt,**k)
    monkeypatch.setattr(control,"execute",execute)
    scripted(project,[YES])
    finished(project,project.goal())
    assert web["collect"] is True and web["decision"] is False


def test_undo_restores_files_only_while_unchanged(project):
    project.unlock(auto=True)
    (project.root/"keep.md").write_text("old")
    scripted(project,[YES],{"pkg/new.py":"y=1\n","keep.md":"new","helper.py":{"delete":True}})
    rid=project.goal()
    finished(project,rid)
    name=project.events(rid,"changes_applied")[0]["undo"]
    assert (project.root/"keep.md").read_text()=="new" and not (project.root/"helper.py").exists()
    (project.root/"keep.md").write_text("mine")
    project.call("undo_changes",403,id=name)
    assert (project.root/"keep.md").read_text()=="mine" and (project.root/"pkg/new.py").exists()
    (project.root/"keep.md").write_text("new")
    project.call("undo_changes",id=name)
    assert (project.root/"keep.md").read_text()=="old" and MARK in (project.root/"helper.py").read_text() and not (project.root/"pkg").exists()
    assert project.events(rid,"changes_undone")
    project.call("undo_changes",422,id="../../x")


# ---- Packages, results and repeated work

def asking(rt,log,**extra):
    rt.log=lambda name,data:log.append(dict(event=name,data=data))
    rt.store.records=lambda rid,*names:[e for e in log if e["event"] in names]
    for k,v in extra.items():
        setattr(rt,k,v)
    return implementation.approve_packages(rt,"w",implementation.snapshot(rt.root,rt.m))


def test_the_same_packages_are_asked_once_per_goal(runtime):
    approve=asking(runtime,[])
    approve(dict(python=["numpy>=1"],npm=[],commands=[]))
    approve(dict(python=["numpy>=1"],npm=[],commands=[["pytest"]]))
    assert len(runtime.reviews)==1
    approve(dict(python=["numpy>=1","unknown-thing"],npm=[],commands=[]))
    assert len(runtime.reviews)==2


def test_only_new_packages_are_judged_in_auto_mode(runtime,monkeypatch):
    """Packages the project had before the change need no verdict. Without auto mode the owner is still asked."""
    scoped(runtime)
    runtime.auto=True
    heard,asked=[],[]
    def packages(rt,task,plan,had=()):
        heard.append(list(had))
        return dict(decision="decline",reason="Not needed")
    monkeypatch.setattr(auto,"packages",packages)
    monkeypatch.setattr(implementation,"snapshot",lambda root,m:base)
    runtime.policy.decisions.request=lambda proposal,*a:asked.append(proposal["python"])
    base={"requirements.txt":"numpy>=1.21\n","a.py":"x=1\n"}
    approve=implementation.approve_packages(runtime,"worker",base)
    approve(dict(python=["numpy>=1.21"],npm=[],commands=[]))
    assert not heard and not asked
    runtime.auto=False
    approve(dict(python=["numpy>=1.21"],npm=[],commands=[]))
    assert asked==[["numpy>=1.21"]] and not heard
    runtime.auto=True
    with pytest.raises(implementation.Refused,match="declined"):
        approve(dict(python=["numpy>=1.21","brand-new"],npm=[],commands=[]))
    assert heard[-1]==["numpy>=1.21"] and len(asked)==1


@pytest.mark.parametrize("verdict",["approve","decline"])
def test_the_orchestrator_answers_for_packages(runtime,monkeypatch,verdict):
    log=[]
    approve=asking(runtime,log,auto=True)
    monkeypatch.setattr(auto,"ask",lambda *a:dict(decision=verdict,reason="Because."))
    plan=dict(python=["numpy>=1"],npm=[],commands=[])
    if verdict=="decline":
        with pytest.raises(implementation.Refused,match="declined"):
            approve(plan)
    else:
        approve(plan)
    assert not runtime.reviews and any(e["event"]=="packages_approved" for e in log) is (verdict=="approve")


def test_results_cannot_be_retyped(runtime):
    scoped(runtime)
    log=[]
    asking(runtime,log)
    script="import os\nos.makedirs('results',exist_ok=True)\nopen('results/m.csv','w').write('acc\\n0.91\\n')\n"
    measure(runtime,{},script,["results/m.csv"])
    base=implementation.snapshot(runtime.root,runtime.m)
    send=lambda value:implementation.stage(runtime,"other",dict(command="check",files={"results/m.csv":value}),base,{},{})
    with pytest.raises(implementation.Refused,match="Never retype"):
        send("acc\n0.92\n")
    assert send({"result":"results/m.csv"})["applied"]
    assert (runtime.root/"results/m.csv").read_text()=="acc\n0.91\n"


def test_an_identical_experiment_is_not_repeated(runtime):
    scoped(runtime)
    log=[]
    asking(runtime,log)
    repair={}
    first=measure(runtime,repair,"print('once')\n",[])
    second=measure(runtime,repair,"print('once')\n",[])
    assert "repeated" in second and second["output"]==first["output"] and sum(e["event"]=="experiment_started" for e in log)==1
    assert "repeated" not in measure(runtime,repair,[{"old":"once","new":"changed"}],[])


@pytest.mark.parametrize("versions,wanted,chosen",[(["1.0","2.0rc1"],"leaf","1.0"),(["2.0rc1"],"leaf>=2.0rc1","2.0rc1"),(["1.0","2.0rc1"],"leaf>=2.0rc1","2.0rc1")])
def test_stable_packages_come_first(versions,wanted,chosen):
    def read(url):
        if url.endswith("/leaf/json"):
            return json.dumps(dict(releases={v:[dict(filename=f"leaf-{v}-py3-none-any.whl",url="https://files.pythonhosted.org/x")] for v in versions}))
        return json.dumps(dict(info=dict(requires_dist=[])))
    assert str(package_fetch.resolve([wanted],read)["leaf"][0])==chosen


# ---- A dropped connection must not leave the goal waiting for a click

def broken(monkeypatch,error,times):
    """Fail outside every call that already has its own recovery."""
    left=[times]
    choose=control.Runtime.choose
    def failing(self,task,choices,**k):
        if left[0] and task.id=="reconcile":
            left[0]-=1
            raise error
        return choose(self,task,choices,**k)
    monkeypatch.setattr(control.Runtime,"choose",failing)


def settled(project,rid,status):
    assert project.until(lambda:project.ctl.store.run(rid)[1]==status and rid not in project.ctl.active),project.ctl.store.run(rid)[1]


def test_a_broken_goal_continues_by_itself(desk,monkeypatch):
    monkeypatch.setattr(control.Controller,"REVIVALS",(.05,.05,.05))
    broken(monkeypatch,ConnectionError("Network away"),1)
    rid=desk.goal()
    settled(desk,rid,"answered")
    assert len(desk.events(rid,"goal_retry"))==1 and desk.events(rid,"goal_continued")[0]["from_checkpoint"]
    assert sum(p["identity"]["task"]=="collect" for p in desk.prompts)==1


def test_it_stops_trying_after_a_few_times(desk,monkeypatch):
    monkeypatch.setattr(control.Controller,"REVIVALS",(.05,.05))
    broken(monkeypatch,ConnectionError("Network away"),99)
    rid=desk.goal()
    assert desk.until(lambda:len(desk.events(rid,"goal_interrupted"))==3)
    settled(desk,rid,"blocked")
    assert len(desk.events(rid,"goal_retry"))==2


def test_a_missing_permission_is_not_retried(desk,monkeypatch):
    monkeypatch.setattr(control.Controller,"REVIVALS",(.05,))
    broken(monkeypatch,PermissionError("Not allowed"),99)
    rid=desk.goal()
    settled(desk,rid,"cancelled")
    assert not desk.events(rid,"goal_retry")


def test_turning_agents_off_stops_a_planned_retry(desk,monkeypatch):
    monkeypatch.setattr(control.Controller,"REVIVALS",(.6,))
    broken(monkeypatch,ConnectionError("Network away"),1)
    rid=desk.goal()
    assert desk.until(lambda:desk.events(rid,"goal_retry"))
    desk.call("operator_lock")
    import time
    time.sleep(1)
    assert desk.ctl.store.run(rid)[1]=="blocked" and not desk.events(rid,"goal_continued")


def test_a_download_survives_a_dropped_connection(monkeypatch):
    tries=[]
    def fetch(url):
        tries.append(url)
        if len(tries)<3:
            raise package_fetch.httpx.ReadTimeout("slow")
        return b"data"
    monkeypatch.setattr(package_fetch,"once",fetch)
    monkeypatch.setattr(package_fetch.time,"sleep",lambda s:None)
    assert package_fetch.download("https://pypi.org/x")==b"data" and len(tries)==3


def test_packages_install_through_the_real_download_path(tmp_path,monkeypatch):
    """Only the network is replaced. Everything between the plan and the saved wheel is the real code."""
    from contextlib import contextmanager
    from test_project_plan import registry
    _,blobs=registry()
    dropped=[]
    @contextmanager
    def stream(method,url,**k):
        if not dropped:
            dropped.append(url)
            raise package_fetch.httpx.ConnectError("away")
        yield SimpleNamespace(raise_for_status=lambda:None,iter_bytes=lambda:[blobs[url]])
    monkeypatch.setattr(package_fetch.httpx,"stream",stream)
    monkeypatch.setattr(package_fetch.time,"sleep",lambda s:None)
    names=package_fetch.fetch(dict(python=["demo"],node=[]),tmp_path,SimpleNamespace(gate=lambda:None))
    assert sorted(names)==["demo==1.0","leaf==1.0"] and len(list(tmp_path.glob("*.whl")))==2 and dropped


def test_a_run_that_keeps_failing_the_same_way_is_not_repeated(runtime):
    scoped(runtime)
    log=[]
    asking(runtime,log)
    for _ in range(2):
        # Every step of a goal starts with an empty memory of its own.
        assert not measure(runtime,{},"raise SystemExit('no data')\n",[],minutes=5)["passed"]
    with pytest.raises(implementation.Refused,match="failed 2 times the same way"):
        measure(runtime,{},"raise SystemExit('no data')\n",[],minutes=30)
    assert measure(runtime,{},"print('fixed')\n",[])["passed"]


def test_a_silent_subscription_check_does_not_ask_for_approval_again(project,monkeypatch):
    project.unlock(auto=True,remember_access=True)
    op=project.client.app.state.operator
    op.lock()
    monkeypatch.setattr(type(op),"PAUSES",(0,0))
    reader,silent=op.reader,[2]
    def answer(*a,**k):
        if silent[0]:
            silent[0]-=1
            raise TimeoutError
        return reader(*a,**k)
    monkeypatch.setattr(op,"reader",answer)
    project.call("operator_restore")
    assert op.release and not silent[0]
    op.lock()
    silent[0]=99
    project.call("operator_restore",422)
    assert not op.release


def test_a_corrected_long_change_is_judged_by_what_is_new(project):
    project.unlock(auto=True)
    files={"pkg/new.py":"y='NEWCODE_551'\n"+"".join(f"value_{i}={i}\n" for i in range(1500))}
    scripted(project,[dict(decision="revise",reason="Wrong name.",note="Rename the constant"),YES],files)
    rid=project.goal()
    finished(project,rid)
    first,second=seen(project,"decision")
    assert "report" in first and "changed_since_your_last_request" not in first
    new=second["changed_since_your_last_request"]["pkg/new.py"]
    assert "-y='NEWCODE_551'" in new and "+y='FIXED_NEWCODE_551'" in new and "value_900" not in new and "report" not in second
    assert len(seen(project,"change-reader"))==len(auto.parts({"x":"+"*sum(len(l)+1 for l in files["pkg/new.py"].splitlines(True))}))


def test_nothing_unread_is_called_already_judged():
    details=dict(diffs={"a.py":"D2","b.py":"B","c.csv":"C"},contents={"a.py":"x\nnew","b.py":"b"})
    judged={"a.py":dict(diff="D1",text="x\nold"),"b.py":dict(diff="B",text="b"),"gone.py":dict(diff="G",text="g")}
    found=auto.since_last(judged,details,details["diffs"])
    assert "+new" in found["a.py"] and "b.py" not in found and found["c.csv"]=="C" and "Taken out" in found["gone.py"]


def test_packages_with_odd_old_names_and_later_limits_are_resolved():
    def page(name,versions):
        def row(v):
            file=f"{name}-{v}-py3-none-any.whl"
            return dict(filename=file,url="https://files.pythonhosted.org/"+file,digests={},requires_python="")
        releases={v:[row(v)] for v in versions}
        releases["0.0.1"]=[dict(row("0.0.1"),filename=name+"-0.18-py36+-none-any.whl")]
        return json.dumps(dict(releases=releases)).encode()
    needs={"app/1.0":["base","tool"],"tool/1.0":["base<2"]}
    def read(url):
        what=url.removeprefix("https://pypi.org/pypi/").removesuffix("/json")
        return json.dumps(dict(info=dict(requires_dist=needs.get(what)))).encode() if "/" in what else page(what,["1.0","2.0"] if what=="base" else ["1.0"])
    assert {k:str(v[0]) for k,v in package_fetch.resolve(["app"],read).items()}=={"app":"1.0","base":"1.0","tool":"1.0"}
    with pytest.raises(ValueError,match="No compatible wheel|Conflicting"):
        package_fetch.resolve(["app","base>=2"],read)
