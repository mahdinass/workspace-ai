"""Checks what agents want to download. Fixed rules only, no model decides anything here.

1. The public OSV list of known malware, by exact name and version, before anything is fetched.
2. The rules of GuardDog on the unpacked files. Only a high risk score blocks.
3. A virus scan by Windows Defender.

Files are unpacked as data. Nothing in a package runs before it passed.
"""
import functools
import os
import re
import stat
import subprocess
import tarfile
import time
import zipfile
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

import httpx

RULES=Path(__file__).with_name("guarddog")/"rules"
OSV="https://api.osv.dev/v1/querybatch"
UNPACKED=2*2**30
FILES=60000
SETTLED=timedelta(days=7)
SKIPPED=("ini","md","rst","txt","lock","json","yaml","yml","toml","xml","html","csv","sql","pdf","doc","docx","ppt","pptx","xls",
         "xlsx","odt","changelog","readme","makefile","dockerfile","pkg-info","d.ts")
C_STYLE=(".js",".jsx",".mjs",".cjs",".ts",".tsx",".go",".rs")


class Blocked(ValueError):
    """Something looks malicious. The text names it and is safe to show."""


def known(packages):
    """packages: (ecosystem, name, version). Returns those that are listed as malware, with their report."""
    found={}
    for start in range(0,len(packages),500):
        part=packages[start:start+500]
        body=dict(queries=[dict(package=dict(ecosystem=e,name=n),version=v) for e,n,v in part])
        for delay in (1,4,None):
            try:
                answer=httpx.post(OSV,json=body,trust_env=False,follow_redirects=False,timeout=25)
                answer.raise_for_status()
                rows=answer.json()["results"]
                if len(rows)!=len(part):
                    raise ValueError
                break
            except (httpx.HTTPError,ValueError,KeyError,TypeError):
                if delay is None:
                    raise Blocked("The list of known malware could not be reached, so nothing was downloaded. Try again later") from None
                time.sleep(delay)
        for package,row in zip(part,rows):
            ids=[v["id"] for v in (row or {}).get("vulns",[]) if v["id"].startswith("MAL-")]
            if ids:
                found[package]=ids[0]
    return found


def unpack(path,name,target):
    """Write the files of a wheel or npm archive below target. Links and paths that lead elsewhere are refused."""
    room=[UNPACKED,FILES]
    def write(inner,size,source):
        parts=PurePosixPath(inner.replace("\\","/")).parts
        if not parts or any(p in ("..","/") or ":" in p for p in parts):
            raise Blocked("The archive "+name+" tries to write outside its folder")
        room[0]-=size
        room[1]-=1
        if min(room)<0:
            raise Blocked("The archive "+name+" is too large to check")
        out=target.joinpath(*parts)
        out.parent.mkdir(parents=True,exist_ok=True)
        with out.open("wb") as f:
            while block:=source.read(2**20):
                f.write(block)
    try:
        if name.endswith((".whl",".zip")):
            with zipfile.ZipFile(path) as z:
                for row in z.infolist():
                    if row.is_dir():
                        continue
                    if stat.S_ISLNK(row.external_attr>>16):
                        raise Blocked("The archive "+name+" contains a link")
                    with z.open(row) as f:
                        write(row.filename,row.file_size,f)
        else:
            with tarfile.open(path,mode="r:*") as t:
                for row in t:
                    if row.isdir():
                        continue
                    if not row.isfile():
                        raise Blocked("The archive "+name+" contains a link")
                    write(row.name,row.size,t.extractfile(row))
    except (zipfile.BadZipFile,tarfile.TarError,EOFError,OSError,RuntimeError,NotImplementedError) as exc:
        raise Blocked("The archive "+name+" could not be opened for checking") from exc


@functools.cache
def rules():
    """All rules compiled once, with what each one says about itself."""
    import yara
    facts={}
    for path in sorted(RULES.glob("*.yar")):
        text=path.read_text(encoding="utf-8")
        value=lambda key:(re.search(key+r'\s*=\s*"(.+?)"',text) or ["",""])[1]
        limit=re.search(r"max_hits\s*=\s*(\d+)",text)
        globs=lambda key:[p.strip() for p in value(key).split(",") if p.strip()]
        facts[path.stem]=dict(identifies=value("identifies"),severity=value("severity"),specificity=value("specificity"),
            sophistication=value("sophistication"),tactics=globs("mitre_tactics"),limit=int(limit[1]) if limit else None,
            include=globs("path_include"),exclude=globs("path_exclude"),description=value("description"))
    return yara.compile(filepaths={k:str(RULES/(k+".yar")) for k in facts}),facts


def commented(data,offset,suffix):
    line=data[data.rfind(b"\n",0,offset)+1:offset+1].lstrip()
    before=data[max(0,offset-4096):offset]
    if suffix in (".py",".pyx",".pyi"):
        return line.startswith(b"#") or before.count(b'"""')%2==1 or before.count(b"'''")%2==1
    return suffix in C_STYLE and (line.startswith(b"//") or before.rfind(b"/*")>before.rfind(b"*/"))


def suspicion(folder):
    """The GuardDog score of one unpacked package, from 0 to 10, and what weighed most."""
    from .guarddog.risk_engine import Finding,Level,calculate_risk_score,form_risks_from_findings
    compiled,facts=rules()
    hits={k:[] for k in facts}
    level=lambda text:Level(text) if text in ("low","medium","high") else Level.MEDIUM
    for root,dirs,files in os.walk(folder):
        dirs.sort()
        for name in sorted(files):
            path=Path(root,name)
            where=os.path.relpath(path,folder)
            def wanted(k):
                f=facts[k]
                if f["limit"] is not None and len(hits[k])>=f["limit"]:
                    return False
                if not (any(fnmatch(where,p) for p in f["include"]) if f["include"] else not name.lower().endswith(SKIPPED)):
                    return False
                return not any(fnmatch(where,p) or fnmatch(name,p) for p in f["exclude"])
            if not any(map(wanted,facts)):
                continue
            data=path.read_bytes()
            for match in compiled.match(data=data,timeout=120):
                k=match.namespace
                if not wanted(k):
                    continue
                seen={code for _,code in hits[k]}
                for item in (i for s in match.strings for i in s.instances):
                    if commented(data,item.offset,path.suffix.lower()):
                        continue
                    code=bytes(item.matched_data[:200])
                    if code in seen:
                        continue
                    seen.add(code)
                    hits[k].append((where,code))
                    if facts[k]["limit"] is not None and len(hits[k])>=facts[k]["limit"]:
                        break
    findings=[Finding(rule_name=k,file_path=where,identifies=f["identifies"],severity=level(f["severity"]),mitre_tactics=f["tactics"],
                      specificity=level(f["specificity"]),sophistication=level(f["sophistication"]),max_hits=f["limit"],
                      message=f["description"]) for k,f in facts.items() if f["identifies"] for where,_ in hits[k]]
    risks=form_risks_from_findings(findings)
    score=calculate_risk_score(risks)
    order=("high","medium","low")
    top=sorted(risks,key=lambda r:(order.index(r.severity.value),order.index(r.specificity.value)))
    return score.score,score.label.value=="high_risk",list(dict.fromkeys((r.threat_finding.message,r.threat_finding.file_path) for r in top))[:3]


@functools.cache
def popular(ecosystem):
    import json
    path=RULES.parent/("top_pypi_packages.json" if ecosystem=="PyPI" else "top_npm_packages.json")
    return frozenset(json.loads(path.read_text(encoding="utf-8"))["packages"])


def settled(item):
    """A well-known package whose release has been public for a while. Stolen releases are usually found within days."""
    if item["name"] not in popular(item["ecosystem"]):
        return False
    try:
        at=datetime.fromisoformat(item["published"]())
        return datetime.now(timezone.utc)-at>=SETTLED
    except (KeyError,ValueError,TypeError,httpx.HTTPError):
        return False


def virus(folder):
    """Windows Defender on the unpacked files. It only reports, it does not remove anything."""
    program=Path(os.environ.get("ProgramFiles",""))/"Windows Defender/MpCmdRun.exe"
    missed="Windows Defender could not check the files"
    try:
        done=subprocess.run([str(program),"-Scan","-ScanType","3","-File",str(folder),"-DisableRemediation"],capture_output=True,
                            text=True,errors="replace",timeout=900,stdin=subprocess.DEVNULL,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    except (OSError,subprocess.TimeoutExpired):
        return missed
    if done.returncode==0:
        return None
    if done.returncode!=2 or "hr = 0x" in done.stdout:
        return missed
    name=re.search(r"Threat\s*:\s*(\S.*)",done.stdout)
    raise Blocked("Windows Defender found "+(name[1].strip()[:80] if name else "a threat"))


def refuse_known(packages):
    listed=known(packages)
    if listed:
        raise Blocked("Listed as malware: "+", ".join(f"{n} {v} ({report})" for (_,n,v),report in list(listed.items())[:5]))


def inspect(items,place,gate=lambda:None):
    """items: ecosystem, name, version, path of its archive and published(). Unpacks each below place, numbered.

    Raises Blocked, or returns remarks worth recording."""
    # The prefix lets Windows handle the deep folders of npm packages.
    place=Path("\\\\?\\"+str(Path(place).resolve())) if os.name=="nt" else Path(place)
    remarks=[]
    for number,item in enumerate(items):
        gate()
        target=place/str(number)
        target.mkdir(parents=True)
        unpack(item["path"],Path(item["path"]).name,target)
        _,high,why=suspicion(target)
        if high:
            what=f"{item['name']} {item['version']}"
            text,where=why[0]
            reason=text.removeprefix("Detects ").split(":")[0]+" in "+PurePosixPath(where.replace("\\","/")).name
            if not settled(item):
                raise Blocked(f"{what} looks malicious: {reason}"[:400])
            remarks.append(f"{what} is well known, so a suspicious pattern did not stop it: {reason}"[:400])
    gate()
    missed=virus(str(place).removeprefix("\\\\?\\"))
    return remarks+([missed] if missed else [])
