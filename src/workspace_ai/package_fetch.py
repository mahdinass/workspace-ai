"""Fetch inert artifacts after approval. No host installation, project URLs or subprocesses."""
import base64
import hashlib
import json
import re
from urllib.parse import urlsplit

import httpx
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import sys_tags
from packaging.utils import canonicalize_name,parse_wheel_filename
import sys
import time


def download(url):
    """A dropped connection is tried again. Checksums are verified by the caller either way."""
    for delay in (2,10,30,None):
        try:
            return once(url)
        except httpx.TransportError:
            if delay is None:
                raise
            time.sleep(delay)


def once(url):
    parts=urlsplit(url)
    if parts.scheme!="https" or parts.netloc not in {"pypi.org","files.pythonhosted.org","registry.npmjs.org"}:
        raise ValueError("Unexpected registry")
    with httpx.stream("GET",url,trust_env=False,follow_redirects=False,timeout=25) as response:
        response.raise_for_status()
        data=bytearray()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data)>256*1024**2:
                raise ValueError("Package too large")
        return bytes(data)


def resolve(requirements,read):
    tags={t:i for i,t in enumerate(sys_tags())}
    python=".".join(map(str,sys.version_info[:3]))
    pending=[Requirement(s) for s in requirements]
    selected={}
    constraints={}
    seen=set()
    while pending:
        req=pending.pop(0)
        if req.url:
            raise ValueError("Unsupported dependency URL")
        name=canonicalize_name(req.name)
        if name not in constraints:
            constraints[name]=[other.specifier for other in pending if canonicalize_name(other.name)==name]
        constraints[name].append(req.specifier)
        if name not in selected:
            metadata=json.loads(read(f"https://pypi.org/pypi/{name}/json"))
            candidates=[]
            for version,rows in metadata["releases"].items():
                for row in rows:
                    filename=row["filename"]
                    if (row.get("yanked") or not re.fullmatch(r"[\w.+-]+\.whl",filename)
                            or not SpecifierSet(row.get("requires_python") or "").contains(python)):
                        continue
                    package,v,_,wheel_tags=parse_wheel_filename(filename)
                    ranks=[tags[t] for t in wheel_tags if t in tags]
                    if package==name and ranks and all(v in spec for spec in constraints[name]):
                        candidates.append((v,-min(ranks),filename,row))
            if not candidates:
                raise ValueError("No compatible wheel for "+name)
            # A release candidate is chosen only when nothing stable fits.
            candidates=[c for c in candidates if not c[0].is_prerelease] or candidates
            version,_,filename,row=max(candidates,key=lambda c:c[:3])
            if urlsplit(row["url"]).netloc!="files.pythonhosted.org":
                raise ValueError("Unexpected wheel origin")
            info=json.loads(read(f"https://pypi.org/pypi/{name}/{version}/json"))["info"]
            selected[name]=(version,filename,row,info.get("requires_dist") or [])
        version,_,_,deps=selected[name]
        if version not in req.specifier:
            raise ValueError("Conflicting wheel constraints for "+name)
        for extra in {""}|req.extras:
            if (name,extra) in seen:
                continue
            seen.add((name,extra))
            for spec in deps:
                dep=Requirement(spec)
                if not dep.marker or dep.marker.evaluate({"extra":extra}):
                    pending.append(dep)
    return selected


def fetch(plan,folder,stop):
    def read(url):
        stop.gate()
        return download(url)
    wheels=resolve(plan["python"],read)
    for _,filename,row,_ in wheels.values():
        data=read(row["url"])
        if hashlib.sha256(data).hexdigest()!=row["digests"]["sha256"]:
            raise ValueError("Wheel digest mismatch")
        with (folder/filename).open("xb") as f:
            f.write(data)
    for index,row in enumerate(plan["node"]):
        data=read(row["url"])
        if hashlib.sha512(data).digest()!=base64.b64decode(row["integrity"][7:],validate=True):
            raise ValueError("npm integrity mismatch")
        (folder/f"{index}.tgz").write_bytes(data)
    return [name+"=="+str(value[0]) for name,value in wheels.items()]
