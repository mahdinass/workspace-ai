"""Install a plugin from npm or PyPI in the .plugins folder of its project. Nothing in it runs before every file passed scan.py.

What starts later is exactly what was checked: no install scripts run and nothing is downloaded again.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from importlib.metadata import distributions
from pathlib import Path
from types import SimpleNamespace

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from . import package_fetch
from .goals import GoalError
from .project_plan import NPM_NAME

PLACE=".plugins"     # In the project folder, so that everything agents download stays with the project.
REGISTRY="https://registry.npmjs.org/"
PACKAGES=600


def run(args,folder,gate,**extra):
    """A step of the installer itself. It stops with the goal."""
    task=subprocess.Popen(args,cwd=folder,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),env={**os.environ,**extra})
    end=time.monotonic()+600
    try:
        while True:
            try:
                return task.wait(.2)==0
            except subprocess.TimeoutExpired:
                gate()
                if time.monotonic()>end:
                    return False
    finally:
        if task.poll() is None:
            task.kill()
            task.wait()


def pick(commands,wanted,name):
    """The command a package is started with, as npx and uvx choose it."""
    names=[wanted] if wanted else [name,*(commands if len(commands)==1 else [])]
    found=next((commands[n] for n in names if n in commands),None)
    if not found:
        raise GoalError("Say which command of "+name+" starts it: "+", ".join(sorted(commands)[:12]) if commands else name+" has no command to start")
    return found


def python(folder,spec,command,stop,remarks):
    try:
        wanted=Requirement(spec)
    except InvalidRequirement:
        wanted=None
    if not wanted or wanted.url or wanted.marker:
        raise GoalError("Name one PyPI package, such as demo or demo==1.2")
    wheels=folder/"wheels"
    wheels.mkdir()
    package_fetch.fetch(dict(python=[spec],node=[]),wheels,stop,remarks=remarks)
    home=folder/"env"
    files=[str(p) for p in sorted(wheels.iterdir())]
    if not (run([sys.executable,"-I","-m","venv",str(home)],folder,stop.gate) and run([str(home/"Scripts/python.exe"),"-I","-m","pip",
            "install","--no-index","--no-deps","--no-input","--disable-pip-version-check",*files],folder,stop.gate)):
        raise GoalError("The package could not be installed")
    shutil.rmtree(wheels,ignore_errors=True)
    name=canonicalize_name(wanted.name)
    scripts={e.name:str(home/"Scripts"/(e.name+".exe")) for d in distributions(path=[str(home/"Lib/site-packages")])
             if canonicalize_name(d.metadata["Name"])==name for e in d.entry_points if e.group=="console_scripts"}
    return [pick(scripts,command,wanted.name)]


def locked(entries):
    """The packages of an npm lock that this computer needs. Only the public registry is used."""
    rows=[]
    for path,entry in entries.items():
        if not path or entry.get("inBundle"):       # A bundled package is checked inside the one that holds it.
            continue
        blocked=lambda key,mine:(entry.get(key) or []) and ("!"+mine in entry[key] or mine not in entry[key] and any(not s.startswith("!") for s in entry[key]))
        if entry.get("optional") and (blocked("os","win32") or blocked("cpu","x64") or entry.get("libc")):
            continue
        name=entry.get("name") or path.split("node_modules/")[-1]
        version,integrity=entry.get("version",""),entry.get("integrity","")
        if (not re.fullmatch(r"node_modules/"+NPM_NAME+r"(?:/node_modules/"+NPM_NAME+r")*",path,re.I) or not re.fullmatch(NPM_NAME,name,re.I)
                or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.+-]+)?",version) or entry.get("link")
                or not str(entry.get("resolved","")).startswith(REGISTRY)):
            raise GoalError("This plugin needs a package from outside the public npm registry")
        if not re.fullmatch(r"sha512-[a-zA-Z0-9+/]{86}==",integrity):
            raise GoalError(name+" has no checksum that can be verified")
        rows.append(dict(name=name,version=version,path=path,integrity=integrity,
                         url=f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{version}.tgz"))
    if not 1<=len(rows)<=PACKAGES:
        raise GoalError("This plugin needs too many packages")
    return sorted(rows,key=lambda r:r["path"].count("node_modules/"))


def node(folder,spec,command,stop,remarks):
    found=re.fullmatch("("+NPM_NAME+r")(?:@([\w.^~<>=*+-]+))?",spec,re.I)
    program=shutil.which("node")
    npm=program and Path(program).with_name("node_modules")/"npm/bin/npm-cli.js"
    if not found:
        raise GoalError("Name one npm package, such as demo or demo@1.2.0")
    if not program or not npm.is_file():
        raise GoalError("Node is not installed on this computer")
    app=folder/"app"
    app.mkdir()
    (app/"package.json").write_text(json.dumps(dict(name="plugin",version="1.0.0",private=True,dependencies={found[1]:found[2] or "latest"})),encoding="utf-8")
    if not run([program,str(npm),"install","--package-lock-only","--ignore-scripts","--no-audit","--no-fund","--registry="+REGISTRY,
                "--userconfig="+str(folder/"none"),"--cache="+str(folder/"cache")],app,stop.gate):
        raise GoalError("npm could not find this package or what it needs")
    rows=locked(json.loads((app/"package-lock.json").read_text(encoding="utf-8")).get("packages",{}))
    archives,loose=folder/"archives",folder/"loose"
    archives.mkdir()
    package_fetch.fetch(dict(python=[],node=rows),archives,stop,place=loose,remarks=remarks)
    long=lambda p:"\\\\?\\"+str(p.resolve()) if os.name=="nt" else str(p)
    for index,row in enumerate(rows):
        inside=[p for p in (loose/str(index)).iterdir()]
        if len(inside)!=1 or not inside[0].is_dir():
            raise GoalError("The archive of "+row["name"]+" has an unknown form")
        target=app/row["path"]
        os.makedirs(long(target.parent),exist_ok=True)
        if target.exists():
            raise GoalError("The archive of "+row["name"]+" has an unknown form")
        os.rename(long(inside[0]),long(target))
    for spare in (archives,loose,folder/"cache"):
        shutil.rmtree(long(spare),ignore_errors=True)
    main=app/"node_modules"/found[1]
    about=json.loads((main/"package.json").read_text(encoding="utf-8"))
    commands=about.get("bin") or {}
    short=found[1].split("/")[-1]
    if isinstance(commands,str):
        commands={short:commands}
    start=(main/pick(commands,command,short)).resolve()
    if not start.is_relative_to(main.resolve()) or not start.is_file():
        raise GoalError("The command of "+found[1]+" does not exist")
    return [program,str(start)]


def install(project,kind,spec,command="",gate=lambda:None):
    """Returns how the plugin starts, its folder and remarks of the check. Raises scan.Blocked or GoalError."""
    base=project.resolve()/PLACE
    base.mkdir(exist_ok=True)
    if not (base/".gitignore").exists():
        (base/".gitignore").write_text("*\n",encoding="utf-8")
    folder=base/(re.sub(r"\W+","-",spec).strip("-")[:24]+"-"+uuid.uuid4().hex[:8])
    folder.mkdir()
    remarks=[]
    try:
        start=dict(npm=node,pypi=python)[kind](folder,spec,command,SimpleNamespace(gate=gate),remarks)
        return dict(start=start,folder=str(folder),remarks=remarks)
    except BaseException:
        discard(folder)
        raise


def discard(folder):
    """Remove one folder that install made."""
    folder=Path(folder)
    if folder.parent.name==PLACE and re.search(r"-[0-9a-f]{8}$",folder.name) and folder.resolve()==folder:
        shutil.rmtree("\\\\?\\"+str(folder) if os.name=="nt" else folder,ignore_errors=True)
