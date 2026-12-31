"""Fetch inert artifacts and check them. No host installation or project URLs."""
import base64
import hashlib
import json
import re
import tempfile
from pathlib import Path
from urllib.parse import quote,urlsplit

import httpx
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import sys_tags
from packaging.utils import InvalidWheelFilename, canonicalize_name,parse_wheel_filename
import sys
import time

from . import scan
from .providers import STATE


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


HOME=STATE/"downloads"
KEEP=30         # Days without use


def stored(url,digest,read):
    """A file that was downloaded before, found by the checksum its registry publishes and hashed again on every use."""
    path=HOME/digest
    try:
        data=path.read_bytes()
        if hashlib.sha256(data).hexdigest()==digest:
            path.touch()
            return data
    except OSError:
        pass
    data=read(url)
    if hashlib.sha256(data).hexdigest()!=digest:
        raise ValueError("Wheel digest mismatch")
    try:
        HOME.mkdir(parents=True,exist_ok=True)
        for old in HOME.iterdir():
            if old.stat().st_mtime<time.time()-KEEP*86400:
                old.unlink(missing_ok=True)
        with tempfile.NamedTemporaryFile(dir=HOME,delete=False) as part:
            part.write(data)
        Path(part.name).replace(path)
    except OSError:         # Two goals can store the same file at once, and a full disk only costs the reuse.
        pass
    return data


class Conflict(ValueError):
    """A later package needs another version of one that was already chosen."""


def resolve(requirements,read):
    """The newest wheels that fit together. After a conflict the search starts again with what it learned."""
    pages,learned={},{}
    def once(url):
        if url not in pages:
            pages[url]=read(url)
        return pages[url]
    for _ in range(20):
        try:
            return choose(requirements,once,learned)
        except Conflict as exc:
            name,needs=exc.args[1:]
            if needs in learned.setdefault(name,[]):
                break
            learned[name].append(needs)
    raise ValueError("Conflicting wheel constraints")


def choose(requirements,read,learned):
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
            constraints[name]=learned.get(name,[])+[other.specifier for other in pending if canonicalize_name(other.name)==name]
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
                    try:
                        package,v,_,wheel_tags=parse_wheel_filename(filename)
                    except InvalidWheelFilename:        # Old releases, such as one of pydantic, can have odd names.
                        continue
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
            raise Conflict("Conflicting wheel constraints for "+name,name,req.specifier)
        for extra in {""}|req.extras:
            if (name,extra) in seen:
                continue
            seen.add((name,extra))
            for spec in deps:
                dep=Requirement(spec)
                if not dep.marker or dep.marker.evaluate({"extra":extra}):
                    pending.append(dep)
    return selected


def npm_published(name,version):
    return json.loads(download("https://registry.npmjs.org/"+quote(name,safe="@")))["time"][version]


def fetch(plan,folder,stop,place=None,remarks=None):
    """Download into folder and check everything. place keeps the unpacked files, numbered with wheels first."""
    def read(url):
        stop.gate()
        return download(url)
    wheels=resolve(plan["python"],read)
    scan.refuse_known([("PyPI",name,str(v[0])) for name,v in wheels.items()]+[("npm",r["name"],r["version"]) for r in plan["node"]])
    items=[]
    for name,(version,filename,row,_) in wheels.items():
        digest=row["digests"]["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}",digest):
            raise ValueError("Wheel digest mismatch")
        data=stored(row["url"],digest,read)
        with (folder/filename).open("xb") as f:
            f.write(data)
        items.append(dict(ecosystem="PyPI",name=name,version=str(version),path=folder/filename,
                          published=lambda row=row:row["upload_time_iso_8601"]))
    for index,row in enumerate(plan["node"]):
        data=read(row["url"])
        if hashlib.sha512(data).digest()!=base64.b64decode(row["integrity"][7:],validate=True):
            raise ValueError("npm integrity mismatch")
        (folder/f"{index}.tgz").write_bytes(data)
        items.append(dict(ecosystem="npm",name=row["name"],version=row["version"],path=folder/f"{index}.tgz",
                          published=lambda row=row:npm_published(row["name"],row["version"])))
    if items:
        with tempfile.TemporaryDirectory(dir=folder.parent,prefix="check-",ignore_cleanup_errors=True) as spare:
            found=scan.inspect(items,place or Path(spare),stop.gate)
        if remarks is not None:
            remarks.extend(found)
    return [name+"=="+str(value[0]) for name,value in wheels.items()]
