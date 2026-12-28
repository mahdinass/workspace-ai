"""Pure discovery from approved source snapshots."""
import json
from pathlib import PurePosixPath
import re
import shlex
import tomllib

from packaging.requirements import Requirement


def python_requirements(files):
    pending=[p for p in files if re.fullmatch(r"requirements(?:[-_.](?:dev|test|tests))?\.txt",p)
             or p in ("requirements/base.txt","requirements/dev.txt","requirements/test.txt")]
    seen=set()
    values=[]
    while pending:
        path=pending.pop()
        if path in seen:
            continue
        seen.add(path)
        for line in files[path].splitlines():
            line=line.split("#",1)[0].strip()
            if line.startswith(("-r ","--requirement ")):
                child=str(PurePosixPath(path).parent/line.split(maxsplit=1)[1])
                if child not in files:
                    raise ValueError("Missing included requirements file")
                pending.append(child)
            elif line:
                values.append(line)
    doc=tomllib.loads(files.get("pyproject.toml",""))
    project=doc.get("project",{})
    values.extend(project.get("dependencies",[]))
    for group in ("test","tests","dev"):
        values.extend(project.get("optional-dependencies",{}).get(group,[]))
        values.extend(doc.get("dependency-groups",{}).get(group,[]))
    if "poetry" in doc.get("tool",{}) and not values:
        raise ValueError("Poetry-only dependencies are unsupported")
    requirements=[]
    for item in values:
        if not isinstance(item,str):
            raise ValueError("Expected a named Python requirement")
        req=Requirement(item)
        if req.url:
            raise ValueError("Direct Python URLs and VCS dependencies are disabled")
        if not req.marker or req.marker.evaluate():
            requirements.append(str(req))
    return sorted(set(requirements))


NPM_NAME=r"(?:@[a-z0-9_-][a-z0-9_.-]*/)?[a-z0-9_-][a-z0-9_.-]*"


def node_packages(files,package):
    direct={**package.get("dependencies",{}),**package.get("devDependencies",{})}
    if not direct:
        return []
    lock=json.loads(files.get("package-lock.json","{}"))
    entries=lock.get("packages",{})
    root=entries.get("",{})
    if lock.get("lockfileVersion") not in (2,3) or direct!={**root.get("dependencies",{}),**root.get("devDependencies",{})}:
        raise ValueError("Node dependencies need a matching package-lock.json v2 or v3")
    rows=[]
    for path,entry in entries.items():
        if not path:
            continue
        if not re.fullmatch(r"node_modules/"+NPM_NAME+r"(?:/node_modules/"+NPM_NAME+r")*",path):
            raise ValueError("Unsupported Node workspace or package path")
        platforms=entry.get("os",[])
        if platforms and ("!win32" in platforms or ("win32" not in platforms and any(not s.startswith("!") for s in platforms))):
            if entry.get("optional"):
                continue
            raise ValueError("Node package unavailable on Windows")
        name=path.split("node_modules/")[-1]
        version=entry.get("version","")
        integrity=entry.get("integrity","")
        if (not re.fullmatch(r"\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?",version)
                or not re.fullmatch(r"sha512-[a-zA-Z0-9+/]{86}==",integrity)
                or entry.get("link") or entry.get("hasInstallScript")):
            raise ValueError("Node packages require SHA-512 integrity and no install hooks")
        url=f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{version}.tgz"
        if entry.get("resolved",url)!=url:
            raise ValueError("Only public npm tarballs are supported")
        rows.append(dict(name=name,version=version,path=path,url=url,integrity=integrity))
    if not all("node_modules/"+name in entries for name in direct):
        raise ValueError("Incomplete Node lock")
    return rows


def detect(files,custom=(),requested="check"):
    files={k:v for k,v in files.items() if v is not None}
    requirements=python_requirements(files)
    package=json.loads(files.get("package.json","{}"))
    node=node_packages(files,package)
    commands=[]
    if custom:
        commands.append(list(custom))
    else:
        pytests=any(PurePosixPath(n).match("test*.py") or n.endswith("_test.py") for n in files)
        if (pytests or "pytest.ini" in files or "[tool.pytest" in files.get("pyproject.toml","")
                or (requested=="test" and not package and any(n.endswith(".py") for n in files))):
            commands.append(["pytest"])
        elif any(name.endswith(".py") for name in files):
            commands.append(["check"])
        scripts=package.get("scripts",{})
        for key in ("typecheck","lint","test","build"):
            script=scripts.get(key)
            if not script or "Error: no test specified" in script:
                continue
            for piece in script.split("&&"):
                args=shlex.split(piece)
                if not args or not re.fullmatch(r"[A-Za-z0-9_.-]+",args[0]) or re.search(r"[|;<>\x60$]",piece):
                    raise ValueError("Unsupported shell syntax in package.json")
                if args[0]=="vitest" and "run" not in args:
                    args.insert(1,"run")
                commands.append(args if args[0]=="node" else ["node-bin",*args])
        js=[n for n in files if n.endswith((".js",".cjs",".mjs"))]
        if (not scripts.get("test") or "Error: no test specified" in scripts["test"]) and js:
            if any(re.search(r"(^|/)(?:tests?/|test[.-])|\.(test|spec)\.",n) for n in js):
                commands.append(["node","--test"])
            elif not any(cmd[0] in ("node","node-bin") for cmd in commands):
                commands.extend(["node","--check",n] for n in sorted(js))
        if not commands:
            commands=[["check"]]
    return dict(python=requirements,node=node,commands=commands)


def summary(plan):
    return dict(python=plan["python"],npm=[r["name"]+"@"+r["version"] for r in plan["node"]],
                commands=plan["commands"])
