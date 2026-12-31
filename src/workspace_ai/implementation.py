"""Source snapshots, bounded model views and approval-gated application."""
import difflib
import hashlib
import json
from pathlib import Path
import re
import tempfile
import uuid

from .config import checked_path, patiently
from .reliability import guard_secrets
from .broker import ChangesRequested
from . import auto
from .tools import lease
from .windows_box import verify


SKIP={"secrets","credentials","node_modules","venv","__pycache__","build","dist","target","vendor","coverage","env","backups"}
EXT=set(".py .pyi .js .jsx .ts .tsx .mjs .cjs .css .html .json .toml .xml .yaml .yml .md .txt .csv .sql .ini .cfg .rs .go .java .c .cpp .h .cs .sh .vue .svelte .graphql .lock "
        ".tex .bib .sty .cls .bst .rst .ipynb .r .rmd .qmd .jl .m .svg".split())
DATA=set(".parquet .npz .npy .feather .arrow .h5 .hdf5 .xlsx .xls .gz .zip .pkl .joblib .png .jpg .jpeg .tif .tiff .wav .tsv .dat .sqlite .db".split())
ASSETS=set(".png .jpg .jpeg .pdf .parquet .npz .npy .feather .xlsx".split())
RESULTS={".csv",".tsv",".json",".jsonl"}
EXPERIMENTS=8


class Refused(PermissionError):
    """A proposed edit was refused before anything ran. The agent may correct it."""


def allowed(name,m):
    path=Path(name)
    return ("/".join(path.parts)==name and "\\" not in name
        and not any(p.startswith(".") or p.lower() in SKIP for p in path.parts)
        and not re.search(r"(?i)(?:secret|credentials?|password|private[-_]?key|token|\.env\b)",path.name)
        and path.name.lower() not in {"agents.md","project.yaml","sitecustomize.py","usercustomize.py"}
        and name.lower()!=m.entrypoints.get("instructions","").replace("\\","/").lower()
        and (path.suffix.lower() in EXT or path.name in {"Makefile","Dockerfile"}))


def target(root,m,name,*,asset=False):
    if not (allowed(name,m) or asset and Path(name).suffix.lower() in ASSETS and allowed(name+".txt",m)):
        raise Refused("Unsupported editing path")
    path=checked_path(root,name)
    if not any(path.is_relative_to(checked_path(root,p)) for p in m.permissions.readable_paths):
        raise Refused("Outside readable scope")
    # New folders are created with an approved change. Links were already rejected for every ancestor.
    existing=next(p for p in path.parents if p.exists())
    if not existing.is_dir() or (path.exists() and (not path.is_file() or path.stat().st_nlink!=1)):
        raise Refused("Expected a regular file inside project folders")
    return path


def clean(text):
    if not isinstance(text,str) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u202a-\u202e\u2066-\u2069]|\r(?!\n)",text):
        raise ValueError("Expected plain text")
    return guard_secrets(text)


def snapshot(root,m):
    names=m.implementation_files
    if (m.execution_profile!="implementation" or not names
            or len({name.casefold() for name in names})!=len(names)):
        raise ValueError("Choose distinct files or project folders")
    files={}
    def include(name):
        path=target(root,m,name)
        try:
            files[name]=clean(path.read_bytes().decode("utf-8")) if path.exists() else None
        except PermissionError:
            raise PermissionError(name+" looks like it contains a password or key. Move it out of the project files first") from None
    def scan(folder):
        for path in sorted(folder.iterdir()):
            if (path.name.startswith(".") or path.name.lower() in SKIP
                    or path.is_symlink() or path.is_junction()):
                continue
            name=path.relative_to(root).as_posix()
            if path.is_dir():
                scan(checked_path(root,name))
            elif allowed(name,m):
                include(name)
    for name in names:
        path=checked_path(root,name)
        if path.is_dir():
            if any(part.startswith(".") or part.lower() in SKIP for part in path.relative_to(root).parts):
                raise PermissionError
            if not any(path.is_relative_to(checked_path(root,p)) for p in m.permissions.readable_paths):
                raise PermissionError
            scan(path)
        else:
            include(name)
    if len(set(n.casefold() for n in files))!=len(files):
        raise ValueError("Duplicate paths")
    return files


RESULT_TEXT=(".csv",".tsv",".json",".jsonl",".log")


def data_preview(files,limit=3000,start=1200):
    """Long result files are shown by their beginning. An agent can open the rest."""
    return {name:{"offset":0,"excerpt":text[:start],"characters":len(text)}
            if isinstance(text,str) and len(text)>limit and name.lower().endswith(RESULT_TEXT) else text for name,text in files.items()}


def context(files,objective,budget,first=()):
    """Keep the full snapshot on the controller. Truncation never implies a writable full copy."""
    words=set(re.findall(r"[a-z0-9_]{3,}",objective.lower()))
    def score(name):
        parts=set(re.findall(r"[a-z0-9_]+",name.lower()))
        return (name.lower() not in objective.lower(),first.index(name) if name in first else len(first),-len(parts&words),name)
    result={}
    for name in sorted(files,key=score):
        if budget<100:
            break
        text=files[name]
        size=len(json.dumps(name))+len(json.dumps(text,ensure_ascii=False))+5
        if size>budget and text and isinstance(text,str):
            pos=next((match.start() for match in re.finditer(r"\w+",text) if match.group().lower() in words),0)
            length=min(len(text),max(80,budget//2))
            start=max(0,pos-length//3)
            text={"offset":start,"excerpt":text[start:start+length],"characters":len(text)}
            size=len(json.dumps(name))+len(json.dumps(text,ensure_ascii=False))+5
        if size<=budget:
            result[name]=text
            budget-=size
    return result


def edit_notebook(before,value):
    """Change cells by number, without the agent ever handling stored outputs."""
    book=json.loads(before) if before is not None else dict(cells=[],metadata={},nbformat=4,nbformat_minor=5)
    cells=book["cells"]
    def cell(kind,source):
        if kind not in ("code","markdown") or not isinstance(source,str):
            raise ValueError("A cell needs type code or markdown and its source")
        extra=dict(execution_count=None,outputs=[]) if kind=="code" else {}
        ids=dict(id=hashlib.sha256((str(len(cells))+source).encode()).hexdigest()[:8]) if (book.get("nbformat"),book.get("nbformat_minor",0))>=(4,5) else {}
        return dict(cell_type=kind,metadata={},source=source.splitlines(True),**ids,**extra)
    for edit in value:
        fields=set(edit) if isinstance(edit,dict) else set()
        place=next((edit[k] for k in ("cell","insert","remove") if k in fields),None)
        if type(place) is not int or place<0:
            raise ValueError("Name notebook cells by their number")
        if fields=={"cell","source"} and place<len(cells) and isinstance(edit["source"],str):
            cells[place]["source"]=edit["source"].splitlines(True)
            if cells[place]["cell_type"]=="code":
                cells[place].update(outputs=[],execution_count=None)
        elif fields=={"insert","type","source"} and place<=len(cells):
            cells.insert(place,cell(edit["type"],edit["source"]))
        elif fields=={"remove"} and place<len(cells):
            cells.pop(place)
        else:
            raise ValueError("Use cell and source, insert with type and source, or remove")
    return clean(json.dumps(book,ensure_ascii=False,indent=1)+"\n")


def apply_edit(before,value):
    if "[removed]" in json.dumps(value) and "[removed]" not in (before or ""):
        raise ValueError("Leave text shown as [removed] untouched and use exact replacements around it")
    if value=={"delete":True}:
        if before is None:
            raise ValueError("Only an existing file can be deleted")
        return None
    if isinstance(value,str):
        return clean(value)
    if isinstance(value,list) and value and all(isinstance(e,dict) and {"cell","insert","remove"}&set(e) for e in value):
        return edit_notebook(before,value)
    if not isinstance(value,list) or not value or before is None:
        raise ValueError("Expected text or exact replacements")
    for edit in value:
        if (not isinstance(edit,dict) or set(edit)!={"old","new"} or not edit["old"]
                or before.count(edit["old"])!=1):
            raise ValueError("Each search must match exactly once")
        before=before.replace(edit["old"],edit["new"],1)
    return clean(before)


def raw(content):
    return content if isinstance(content,bytes) else content.encode()


def seal(content):
    return hashlib.sha256(raw(content)).hexdigest() if content is not None else None


def replace(path,old,new):
    if old is not None and path.read_bytes()!=raw(old):
        raise PermissionError("Source changed")
    if new is None:
        path.unlink(missing_ok=old is None)
        return
    path.parent.mkdir(parents=True,exist_ok=True)
    stream=tempfile.NamedTemporaryFile(dir=path.parent,delete=False)
    temp=Path(stream.name)
    try:
        with stream:
            stream.write(raw(new))
        if old is None:
            temp.rename(path)  # Windows refuses an existing destination.
        else:
            patiently(lambda: temp.replace(path))
    finally:
        temp.unlink(missing_ok=True)


def required_scripts(files):
    try:
        scripts=json.loads(files.get("package.json") or "{}").get("scripts",{})
    except (AttributeError,ValueError):
        return set()
    if not isinstance(scripts,dict):
        return set()
    return {k for k in ("test","typecheck","lint","build") if isinstance(scripts.get(k),str)
            and scripts[k].strip() and "Error: no test specified" not in scripts[k]}


def diagnose(result):
    output=result.get("output","")
    if result.get("exit_code")==124:
        return "Sandbox limit reached. Check for watch mode, hangs or excessive output."
    if result["command"] in ("dependencies","discovery") or ("Installing packages" in output and "Running " not in output):
        return "Installation failed. Check requirements, wheel compatibility, lock integrity and package versions."
    if "ModuleNotFoundError" in output or "Cannot find module" in output:
        return "Missing import. Check module paths and declared dependencies."
    if result.get("error")=="Download blocked":
        return "The malware check stopped this download. Use another package or do without it."
    if "FAILED " in output or "AssertionError" in output or "not ok " in output:
        return "Test failure. Trace the failed expectation to the implementation."
    return "Command failed. Check arguments, configuration and source diagnostics."


def drafted(rt,edits,base,view,repair):
    """Apply the requested edits to the retained draft. Nothing is written to the project."""
    m=rt.m
    root=rt.policy.folder(m)
    current=repair.get("draft",base)
    if snapshot(root,m)!=base:
        raise PermissionError("Scope or source changed")
    if view is not None:
        for name,value in edits.items():
            if current.get(name) is not None and isinstance(value,str) and current[name] not in (value,view.get(name)):
                raise ValueError("Use exact replacements for partial files and files you have not opened")
    for name in edits.keys()-base.keys():
        path=target(root,m,name)
        if path.exists() or not any(path.is_relative_to(checked_path(root,p)) for p in m.implementation_files):
            raise Refused("Outside approved scope")
    staged={**current,**{n:apply_edit(current.get(n),t) for n,t in edits.items()}}
    if len({n.casefold() for n in staged})!=len(staged):
        raise Refused("Duplicate edit")
    return staged


def listed(base):
    """Packages that the project's own list has before this change."""
    from .project_plan import detect,summary
    try:
        plan=summary(detect({k:v for k,v in base.items() if v is not None},(),"check"))
    except (ValueError,KeyError,TypeError,AttributeError):
        return set()
    return {*plan["python"],*plan["npm"]}


def approve_packages(rt,task,base):
    m=rt.m
    def approve(plan):
        wanted=plan["python"]+plan["npm"]
        if not set(wanted)<=auto.cleared(rt):
            free=getattr(rt,"full",False)
            had=listed(base)
            # The project asked for these before the change, so there is nothing to judge. The download is still scanned.
            own=getattr(rt,"auto",False) and set(wanted)<=had
            answer=auto.packages(rt,task,plan,[p for p in wanted if p in had]) if getattr(rt,"auto",False) and not free and not own else None
            if answer and answer["decision"]!="approve":
                raise Refused("The orchestrator declined these packages. "+answer["reason"][:150])
            if not answer and not free and not own:
                rt.policy.decisions.request(dict(kind="package_download",project=m.project.id,run=rt.rid,
                                                 task=task,**plan),rt.stop,rt.patience())
            rt.log("packages_approved",dict(task=task,packages=wanted,by="scan" if free else "project" if own else "orchestrator" if answer else "owner"))
        rt.stop.gate()
        if not rt.policy.candidates(m) or snapshot(rt.policy.folder(m),m)!=base:
            raise PermissionError("Release or project changed")
    return approve


def scanned(rt,task,result):
    """Record what the check of a download found. The owner sees a line in the chat when something was stopped."""
    if result.get("error")=="Download blocked":
        rt.log("scan_note",dict(task=task,summary="A download was blocked. "+result["output"]+"."))
    elif result.get("scan"):
        rt.log("download_checked",dict(task=task,**result.pop("scan")))


def experiment(rt,task,args,base,view,repair):
    """Run the draft for longer in the sealed sandbox. Results stay outside the project until approved."""
    from .windows_box import validate_command
    from .project_view import View
    from .governance import free_mib
    m=rt.m
    root=rt.policy.folder(m)
    if (not isinstance(args,dict) or not {"files","run","keep"}<=set(args) or set(args)-{"files","run","keep","minutes"}
            or not isinstance(args["files"],dict)):
        raise Refused("Supply files, run and keep")
    run,keep,minutes=args["run"],args["keep"],args.get("minutes",30)
    if isinstance(run,str):
        import shlex
        try:
            run=shlex.split(run)
        except ValueError:
            run=[]
    if isinstance(run,list) and run and isinstance(run[0],str):
        run=["python",*run[1:]] if run[0] in ("python3","py","python.exe") else ["python",*run] if run[0].endswith(".py") else run
    if isinstance(run,list) and run and run[0] in ("pytest","unittest"):
        run=["python","-m",*run]
    if isinstance(run,list) and run and run[0]=="-m":
        run=["python",*run]
    while isinstance(run,list) and len(run)>2 and run[0]=="python" and run[1] in ("-u","-B"):
        run=["python",*run[2:]]
    module=isinstance(run,list) and len(run)>2 and run[1]=="-m"
    if (not isinstance(run,list) or not 2<=len(run)<=20 or any(not isinstance(a,str) for a in run) or run[0]!="python"
            or not (run[1].endswith(".py") or module and re.fullmatch(r"\w+(\.\w+)*",run[2]))):
        rt.log("run_refused",dict(task=task,form=type(run).__name__,length=len(run) if isinstance(run,(list,str)) else None,
            start=[str(a)[:40] for a in run[:3]] if isinstance(run,list) else None))
        raise Refused('Give run as one command without shell operators: ["python","folder/script.py","argument"] or '
                      '["python","-m","package.module","argument"]. For several steps write one script that does them all')
    if type(minutes) is not int or not 1<=minutes<=120:
        raise Refused("Use 1 to 120 minutes")
    if not isinstance(keep,list) or len(keep)>20 or any(not isinstance(k,str) for k in keep):
        raise Refused("List up to 20 result paths to keep")
    for name in keep:
        target(root,m,name,asset=True)
    validate_command(run)
    if not rt.policy.candidates(m):
        raise PermissionError("Release expired")
    rt.stop.gate()
    if repair.get("experiments",0)>=EXPERIMENTS:
        raise Refused("No experiment runs remain. Finish with the results you have")
    staged=drafted(rt,args["files"],base,view,repair)
    script=run[2].replace(".","/") if module else run[1].replace("\\","/").removeprefix("./")
    if script not in ("pytest","unittest") and not any(staged.get(n) is not None for n in ([p+script+e for p in ("","src/") for e in (".py","/__main__.py")] if module else [script])):
        raise Refused("The script to run is not in the draft. Include it in files")
    repair["draft"]=staged
    data={}
    if m.permissions.readable_paths:
        room=2**30
        for name,size in View(root,m).other.items():
            if Path(name).suffix.lower() in DATA and size<=room:
                data[name]=checked_path(root,name)
                room-=size
    same=seal(json.dumps([sorted((n,seal(t)) for n,t in staged.items()),run,sorted(keep),sorted((n,p.stat().st_size,p.stat().st_mtime_ns)
                          for n,p in data.items())]))
    if same in repair.get("measured",{}):
        return dict(experiment=dict(repair["measured"][same],runs_left=EXPERIMENTS-repair["experiments"],
            repeated="You already ran exactly this. These are its results, and it was not run again. Continue with your assignment."))
    # Agents of a later step start fresh, so the goal's own record decides whether this was tried before.
    earlier=[e["data"] for e in rt.store.records(rt.rid,"experiment")] if hasattr(rt.store,"records") else []
    failed=[r for r in earlier if r.get("key")==same and not r["passed"]]
    if len(failed)>=2 and failed[-1]["output"][-300:]==failed[-2]["output"][-300:]:
        raise Refused("This exact run already failed "+str(len(failed))+" times the same way, so it was not started. It ended with: "
                      +failed[-1]["output"][-300:]+" Change the code or the command, or finish and report this as a blocker")
    repair["experiments"]=repair.get("experiments",0)+1
    number=repair["experiments"]
    rt.log("experiment_started",dict(task=task,number=number,command=" ".join(run),minutes=minutes))
    memory=max(1024,min(8192,free_mib()-1536))
    results={}
    outcome=verify(rt.store.home,staged,"check",rt.stop,run,approve_packages(rt,task,base),repair,
                   timeout=minutes*60,memory=memory,data=data,keep=keep,results=results,tail=8000)
    scanned(rt,task,outcome)
    rt.stop.gate()
    folder=rt.store.home/"experiments"/m.project.id/rt.rid/(task+"-"+str(number)+"-"+uuid.uuid4().hex[:8])
    for name,content in results.items():
        path=folder/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(content)
    repair.setdefault("results",{}).update(results)
    view={}
    room=24000
    for name,content in results.items():
        try:
            text=clean(content.decode("utf-8")) if Path(name).suffix.lower() in EXT else None
        except (ValueError,PermissionError):
            text=None
        if text is None:
            view[name]=dict(bytes=len(content),note="Kept. Its content is not shown")
        else:
            part=text[:min(8000,room)]
            room-=len(part)
            view[name]=dict(bytes=len(content),text=part,**({"truncated":True} if len(part)<len(text) else {}))
    record=dict(task=task,number=number,command=outcome["command"],passed=outcome["passed"],exit_code=outcome.get("exit_code"),
                seconds=outcome.get("seconds"),memory_mib=memory,output=outcome["output"],dependencies=outcome.get("dependencies",[]),
                files={n:seal(c) for n,c in results.items()},missing=[k for k in keep if k not in results],key=same,folder=str(folder) if results else None)
    rt.log("experiment",record)
    facts={k:v for k,v in record.items() if k not in ("task","folder","dependencies","key")}
    facts.update(files=view,runs_left=EXPERIMENTS-number,saving=(
        'To put a result into the project, stage {"path":{"result":"path"}} for it with your code changes.'))
    if outcome["passed"]:
        repair.setdefault("measured",{})[same]=facts
    return dict(experiment=facts)


def measured(rt):
    """Files that experiments of this goal really produced, newest last. Checked against the recorded hash."""
    found={}
    records=getattr(rt.store,"records",None)
    for event in records(rt.rid,"experiment") if records else []:
        row=event["data"]
        for name,digest in row["files"].items():
            path=Path(row["folder"])/name
            if row["passed"] and path.is_file():
                content=path.read_bytes()
                if seal(content)==digest:
                    found.setdefault(name,[]).append(content)
    return found


def even(content):
    return raw(content).replace(b"\r\n",b"\n")


def stage(rt,task,args,base,view=None,repair=None):
    m=rt.m
    root=rt.policy.folder(m)
    if not isinstance(args,dict) or set(args)!={"files","command"} or not isinstance(args["files"],dict):
        raise Refused("Supply only files and command")
    session=repair
    if repair is None:
        repair={}
    edits=dict(args["files"])
    assets=dict(repair.get("assets",{}))
    produced=measured(rt)
    for name,value in args["files"].items():
        if isinstance(value,dict) and set(value)=={"result"}:
            content=repair.get("results",{}).get(value["result"]) or (produced.get(value["result"]) or [None])[-1]
            if content is None:
                raise Refused("No experiment kept that result")
            if Path(name).suffix.lower() in EXT:
                edits[name]=clean(content.decode("utf-8"))
                view={**view,name:repair.get("draft",base).get(name)} if view is not None else None
            else:
                target(root,m,name,asset=True)
                if not any(checked_path(root,name).is_relative_to(checked_path(root,p)) for p in m.implementation_files):
                    raise Refused("Outside approved scope")
                assets[name]=content
                del edits[name]
    repair["assets"]=assets
    staged=drafted(rt,edits,base,view,repair)
    changed={n:t for n,t in staged.items() if t!=base.get(n)}
    genuine={n for n,t in changed.items() if t is not None and any(even(t)==even(c) for c in produced.get(n,[]))}
    for name in changed.keys()&produced.keys()-genuine:
        if changed[name] is not None and Path(name).suffix.lower() in RESULTS:
            raise Refused(f'{name} differs from what the experiment produced. Never retype results. Leave it out or stage {{"result":"{name}"}}')
    before={n:base.get(n) for n in changed}
    for name,content in assets.items():
        path=target(root,m,name,asset=True)
        before[name]=path.read_bytes() if path.exists() else None
        if before[name]!=content:
            changed[name]=content
    command=args["command"]
    if command not in ("check","test"):
        raise Refused("Use check or test")
    if repair.get("command")=="test":
        command="test"
    if command=="check" and any(Path(n).match("test*.py") or Path(n).match("*_test.py") for n in staged):
        command="test"
    if not rt.policy.candidates(m):
        raise PermissionError("Release expired")
    rt.stop.gate()
    required=repair.setdefault("required",required_scripts(base))
    scripts=required_scripts(staged)
    missing=required-scripts
    if missing and not m.implementation_command:
        result=dict(command="package.json",passed=False,tests=None,error="Missing checks",
                    output="Restore required scripts: "+", ".join(sorted(missing)))
    else:
        required.update(scripts)
        result=verify(rt.store.home,staged,command,rt.stop,m.implementation_command,approve_packages(rt,task,base),session)
        scanned(rt,task,result)
    receipt=dict(task=task,command=result["command"],checks=result,
                 hashes={n:seal(t) for n,t in changed.items()})
    history=repair.setdefault("history",[])
    if not result["passed"]:
        result["diagnosis"]=diagnose(result)
        history.append(result["diagnosis"])
        repair.update(draft=staged,command=command)
    if history:
        receipt["repairs"]=history.copy()
    if repair.get("escalations"):
        receipt["escalations"]=repair["escalations"].copy()
    rt.log(("staged" if changed else "checks_passed") if result["passed"] else "checks_failed",receipt)
    if not result["passed"] or not changed:
        return dict(receipt,applied=False)
    diffs={}
    for name,text in changed.items():
        if isinstance(text,bytes):
            diffs[name]=("Replaces" if before[name] is not None else "New")+f" result file from an experiment, {len(text)} bytes\n"
            continue
        old=before[name]
        diff=difflib.unified_diff((old or "").splitlines(True),(text or "").splitlines(True),
                                 "a/"+name if old is not None else "/dev/null","b/"+name if text is not None else "/dev/null")
        diffs[name]="".join(line if line.endswith("\n") else line+"\n\\ No newline at end of file\n" for line in diff)
    details=dict(receipt,kind="apply_changes",run=rt.rid,project=m.project.id,diffs=diffs,
                 deleted=[n for n,t in changed.items() if t is None],
                 contents={n:t for n,t in changed.items() if isinstance(t,str)})
    genuine|={n for n in assets if n in changed and assets[n] in [*produced.get(n,[]),*repair.get("results",{}).values()]}
    answer=auto.changes(rt,task,details,genuine,repair) if getattr(rt,"auto",False) else None
    if not answer and getattr(rt,"full",False):
        answer=dict(decision="approve",reason="The checks passed and no model could judge the change just now. You can undo it.")
        rt.log("decision_made",dict(kind="apply_changes",by="orchestrator",task=task,files=sorted(changed),**answer))
    if answer and answer["decision"]=="revise":
        rt.log("changes_requested",dict(receipt,note=answer["note"],by="orchestrator"))
        repair.update(draft=staged,command=command)
        return dict(receipt,applied=False,changes_requested=answer["note"],auto=True)
    if answer and answer["decision"]=="decline":
        rt.log("changes_declined",dict(receipt,note=answer["reason"]))
        return dict(receipt,applied=False,declined=answer["reason"])
    try:
        if not answer:
            rt.policy.decisions.request(details,rt.stop,rt.patience())
            rt.log("decision_made",dict(kind="apply_changes",by="owner",task=task,files=sorted(changed),decision="approve"))
    except ChangesRequested as reply:
        rt.log("changes_requested",dict(receipt,note=str(reply)))
        repair.update(draft=staged,command=command)
        return dict(receipt,applied=False,changes_requested=str(reply))
    except PermissionError:
        rt.log("changes_rejected",receipt)
        return dict(receipt,applied=False,rejected=True)
    rt.stop.gate()
    with lease(rt.store.home/(m.project.id+".write.lock")):
        if not rt.policy.candidates(m) or snapshot(root,m)!=base:
            raise PermissionError("Approval expired or files changed")
        done=[]
        # Recorded first, so an interruption between two files can be recognized later.
        rt.log("changes_applying",dict(task=task,before={n:seal(before[n]) for n in changed},
                                       after={n:seal(t) for n,t in changed.items()}))
        saved=keep(rt,task,before,changed)
        place=lambda name:target(root,m,name,asset=isinstance(changed[name],bytes))
        fresh=sorted({p for n,t in changed.items() if t is not None for p in checked_path(root,n).parents if not p.exists()},
                     key=lambda p:-len(p.parts))
        try:
            for name,text in changed.items():
                rt.stop.gate()
                if isinstance(text,bytes) and seal(place(name).read_bytes() if place(name).exists() else None)!=seal(before[name]):
                    raise PermissionError("Source changed")
                replace(place(name),before[name],text)
                done.append(name)
        except Exception:
            for name in reversed(done):
                replace(place(name),changed[name],before[name])
            for folder in fresh:
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
            rt.log("changes_restored",dict(task=task))
            raise
    rt.log("changes_applied",dict(receipt,undo=saved,by="orchestrator" if answer else "owner"))
    # What the independent reviewer reads. The agent's own description is not evidence of the edit.
    rt.log("change_diff",dict(task=task,diffs={n:d[:60000] for n,d in diffs.items()}))
    return dict(receipt,applied=True)


def keep(rt,task,before,changed):
    """Copy the old files before the first write, so a saved batch can be taken back."""
    name=uuid.uuid4().hex
    folder=rt.store.home/"replaced"/rt.m.project.id/name
    folder.mkdir(parents=True)
    rows=[]
    for index,path in enumerate(changed):
        if before[path] is not None:
            (folder/str(index)).write_bytes(raw(before[path]))
        rows.append(dict(path=path,before=seal(before[path]),after=seal(changed[path])))
    (folder/"list.json").write_text(json.dumps(dict(run=rt.rid,task=task,files=rows)),encoding="utf-8")
    return name


def undo(home,root,m,name):
    """Take back one saved batch, only while every file is still exactly as that batch left it."""
    if not re.fullmatch("[0-9a-f]{32}",name):
        raise ValueError
    folder=checked_path(home,"replaced/"+m.project.id+"/"+name)
    record=json.loads((folder/"list.json").read_text(encoding="utf-8"))
    with lease(home/(m.project.id+".write.lock")):
        rows=[]
        for index,row in enumerate(record["files"]):
            path=target(root,m,row["path"],asset=Path(row["path"]).suffix.lower() in ASSETS)
            old=(folder/str(index)).read_bytes() if row["before"] else None
            now=path.read_bytes() if path.exists() else None
            if seal(old)!=row["before"] or seal(now)!=row["after"]:
                raise PermissionError(row["path"]+" changed since then")
            rows.append((path,now,old))
        done=[]
        try:
            for path,now,old in rows:
                replace(path,now,old)
                done.append((path,now,old))
        except Exception:
            for path,now,old in reversed(done):
                replace(path,old,now)
            raise
        for path,_,old in rows:
            for parent in path.parents:
                if old is not None or parent==root or not parent.is_dir() or any(parent.iterdir()):
                    break
                parent.rmdir()
    return record


def settle_changes(rt):
    """After an interruption, compare approved writes with the files. Never guess or finish them."""
    with rt.store.ledger.transaction() as db:
        row=db.execute("""SELECT event,payload FROM journal WHERE run=? AND event IN
            ('changes_applying','changes_applied','changes_restored') ORDER BY seq DESC LIMIT 1""",(rt.rid,)).fetchone()
    if not row or row[0]!="changes_applying":
        return
    data=json.loads(row[1])
    root=rt.policy.folder(rt.m)
    current={}
    for name in data["after"]:
        path=target(root,rt.m,name,asset=True)
        current[name]=hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
    if current==data["after"]:
        rt.log("changes_applied",dict(task=data["task"],command="Recovered after interruption",
                                      hashes=data["after"],checks=dict(passed=True,tests=None,output="")))
    elif current==data["before"]:
        rt.log("changes_restored",dict(task=data["task"]))
    else:
        raise PermissionError("An approved change was only partly written. Review: "+", ".join(sorted(current)))
