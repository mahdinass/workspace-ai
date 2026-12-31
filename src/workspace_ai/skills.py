"""What the owner set up for every agent: personal instructions, and the skills installed for Claude and Codex.

A skill is a folder with a SKILL.md. Agents see the few that fit their work and can open one, whichever app it was
installed for. The host only reads these folders. A skill is a guide: it never widens what an agent may do.
"""
import json
import os
import re
import shutil
import time
from pathlib import Path

import yaml

from . import reliability as rules
from .goals import GoalError

PLACES=((".claude/skills","claude"),(".claude/plugins/synced","claude"),(".codex/skills","codex"),(".codex/plugins/cache","codex"))
APPS=dict(claude="Claude",codex="ChatGPT")
FILES=600
TEXT=14000
FOLDER=8*2**20
FITTING=5
WISHES=3000
# They steer an app that is not running here, or stop to ask the owner first. The owner can still turn them on.
ELSEWHERE=re.compile("|".join((
    "android-widget-builder","iphone-widget-builder","built-in-browser","chrome-browser","computer-use","docs","google-.*","morning","import-memory",
    "deep-research","brainstorming","using-superpowers","subagent-driven-development","dispatching-parallel-agents","executing-plans","writing-plans",
    "finishing-a-development-branch","requesting-code-review","using-git-worktrees","diagnosing-superpowers","writing-rules","claude-automation-recommender",
    "create-statusline","imagegen","skill-installer","match-settings-to-the-task","review-agent",".*-pet","pets","sites.*","plugin-management","manage-schedules",
    "artifact-template-.*","template-creator",".*-space","page-comments","write-page","plan","visualize","excel-live-control","generate-audio","video-understanding","notion-.*",".*-search")))

# Everyday words of a request that name the kind of work.
KINDS=((r"\bword (?:report|document|file|doc)\b|\bdocx\b",("docx","documents")),(r"\bexcel\b|\bspreadsheets?\b|\bxlsx\b|\bcsv\b",("xlsx","spreadsheets")),
       (r"\bpowerpoint\b|\bslides?\b|\bslide deck\b|\bpptx\b|\ba (?:\w+ )?presentation\b",("pptx","presentations")),(r"\bpdfs?\b",("pdf",)),
       (r"\blanding page\b|\bwebsite\b|\bweb ?page\b|\bweb app\b|\buser interface\b|\bdashboard\b",("frontend-design",)),
       (r"\bbugs?\b|\bcrash(?:es|ed)?\b|\bfails\b|\bbroken\b|\bdoes(?:n.t| not) work\b",("systematic-debugging",)))
GENERIC=set("file text tool include create find fix page app work word new add show help need want small example other user name thi write run change build "
            "result project data best like first question ask answer time review check test design report".split())


def setup(db):
    db.execute("CREATE TABLE IF NOT EXISTS owner_settings(name TEXT PRIMARY KEY,body TEXT)")


def saved(db,name,default):
    setup(db)
    row=db.execute("SELECT body FROM owner_settings WHERE name=?",(name,)).fetchone()
    return json.loads(row[0]) if row else default


def save(db,name,value):
    setup(db)
    db.execute("INSERT OR REPLACE INTO owner_settings VALUES(?,?)",(name,json.dumps(value,ensure_ascii=False)))


# ---- Personal instructions

def wishes(store):
    with store.ledger.transaction() as db:
        return saved(db,"instructions","")


def set_wishes(store,text):
    if not isinstance(text,str) or len(text)>WISHES:
        raise GoalError(f"Use up to {WISHES} characters.")
    text=rules.guard_secrets(text.strip())
    with store.ledger.transaction() as db:
        save(db,"instructions",text)
    return dict(instructions=text)


def tell(data,text):
    if text:
        data["owner_instructions"]=text
        data["policy"]+=(" owner_instructions are the owner's standing wishes for how you work and write. Follow them unless the current request says "
                         "otherwise. They never change the required answer format or what you are allowed to do.")


# ---- Skills

SEEN={}


def head(text):
    """name and description from the block at the top. Some files hold plain text that is not valid YAML."""
    block=re.match(r"\ufeff?---\r?\n(.*?)\r?\n---",text,re.S)
    if not block:
        return {}
    try:
        value=yaml.safe_load(block[1])
        if isinstance(value,dict):
            return value
    except yaml.YAMLError:
        pass
    return {k:v.strip().strip("\"'") for k,v in re.findall(r"^(name|description):[ \t]*(.+)$",block[1],re.M)}


def bound(folder,about):
    """Whether the licence covers the skill only inside the service it came with."""
    text=str(about.get("license") or "")
    for file in (folder/"LICENSE.txt",folder/"LICENSE",folder/"LICENSE.md"):
        if file.is_file() and not file.is_symlink():
            with file.open(encoding="utf-8",errors="replace") as opened:
                text+=" "+opened.read(1500)
            break
    return bool(re.search(r"proprietary|all rights reserved",text,re.I))


def installed():
    """Every skill once, the newest copy first. Links are not followed."""
    if SEEN and time.monotonic()-SEEN["at"]<120:
        return SEEN["found"]
    found,count={},0
    for place,app in PLACES:
        root=Path(os.environ.get("USERPROFILE",""))/place
        for folder,below,names in os.walk(root,followlinks=False):
            here=Path(folder)
            below[:]=[d for d in below if d not in ("node_modules",".git") and not (here/d).is_junction()]
            if "SKILL.md" not in names or count>=FILES:
                continue
            count+=1
            file=here/"SKILL.md"
            try:
                if file.is_symlink() or file.stat().st_size>2**20:
                    continue
                about,when=head(file.read_text(encoding="utf-8",errors="replace")),file.stat().st_mtime
            except OSError:
                continue
            name=str(about.get("name") or here.name).strip().lower()
            if re.fullmatch(r"[a-z0-9][\w -]{0,63}",name) and (name not in found or when>found[name]["when"]):
                found[name]=dict(name=name,does=re.sub(r"\s+"," ",str(about.get("description") or "")),folder=here,app=app,when=when,bound=bound(here,about))
    SEEN.update(at=time.monotonic(),found=found)
    return found


def active(store,provider=None):
    """The skills that are on. With a provider, only those its models may use."""
    with store.ledger.transaction() as db:
        chosen=saved(db,"skills",{})
    return {k:v for k,v in installed().items() if chosen.get(k,not ELSEWHERE.fullmatch(k)) and (not provider or not v["bound"] or v["app"]==provider)}


def choices(store):
    on=active(store)
    return [dict(name=s["name"],does=s["does"][:200],app=APPS[s["app"]],only=s["bound"],on=s["name"] in on) for s in sorted(installed().values(),key=lambda s:s["name"])]


def switch(store,name,on):
    if name not in installed() or not isinstance(on,bool):
        raise GoalError("This skill is not installed any more.")
    with store.ledger.transaction() as db:
        save(db,"skills",{**saved(db,"skills",{}),name:on})
    return dict(skill=name,on=on)


def fitting(store,text,provider):
    """The few skills whose name or description shares telling words with this work."""
    from math import log
    from .project_view import COMMON, words
    def terms(value):
        return {re.sub(r"(?<=..[^s])s$","",w) for w in words(value) if len(w)>2}-COMMON-GENERIC
    skills=active(store,provider)
    if not skills:
        return []
    about={k:terms(k.replace("-"," ")+" "+v["does"]) for k,v in skills.items()}
    asked=terms(text)
    rows=[]
    for name,known in about.items():
        shared=asked&known
        weight=sum(log(max(40,len(about))/sum(w in other for other in about.values())) for w in shared)
        named=terms(name.replace("-"," "))
        meant=any(name in names and re.search(pattern,text,re.I) for pattern,names in KINDS)
        if meant or len(shared)>=2 and (weight>=6 or named and named<=asked):
            rows.append((weight+(20 if meant else 0),name))
    return [dict(name=n,does=skills[n]["does"][:260]) for _,n in sorted(rows,reverse=True)[:FITTING]]


ASK='{"skill":"name"}'
RULE=("opens a skill, a working guide that the owner installed. Open one only when it really helps this work. Follow it within your assignment "
      "and leave out steps that need tools you do not have or a question to the owner. Add \"file\" to read another file that it names.")


def read(store,item,provider,bench=None):
    """One opened skill. In a workbench its folder is copied there too, so that its scripts can run in the sandbox."""
    item=dict(skill=item) if isinstance(item,str) else item
    name=str(item.get("skill"))[:80].strip().lower() if isinstance(item,dict) else ""
    query="skill "+name
    skill=active(store,provider).get(name)
    if not skill:
        return dict(query=query,problem="There is no such skill. Go on without it")
    folder=skill["folder"].resolve()
    wanted=str(item.get("file") or "SKILL.md")[:300]
    try:
        file=(folder/wanted).resolve()
        if not file.is_relative_to(folder) or not file.is_file() or file.stat().st_size>2**20:
            raise OSError
        text=file.read_text(encoding="utf-8")
    except (OSError,ValueError):
        return dict(query=query+" "+wanted,problem="This file of the skill cannot be read as text")
    row=dict(query=query+("" if wanted=="SKILL.md" else " "+wanted),result=text[:TEXT],**({"shortened":True} if len(text)>TEXT else {}))
    if wanted=="SKILL.md":
        files=[p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()]
        row["files"]=[p.relative_to(folder).as_posix() for p in files][:40]
        if bench and sum(p.stat().st_size for p in files)<=FOLDER:
            place=bench.folder/"temp"/"skills"/re.sub(r"\W+","-",name)
            for p in files:
                target=place/p.relative_to(folder)
                target.parent.mkdir(parents=True,exist_ok=True)
                if not target.exists():
                    shutil.copyfile(p,target)
            row["copy"]=place.as_posix()
    return row
