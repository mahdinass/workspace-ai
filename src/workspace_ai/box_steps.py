"""Standalone entry point copied into and run exclusively by Windows AppContainer."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile


def install_node(package,archive):
    dest=Path(package["path"])
    dest.mkdir(parents=True,exist_ok=True)
    with tarfile.open(archive,"r:gz") as src:
        for member in src:
            if member.isdir():
                continue
            parts=member.name.split("/")
            if (not member.isfile() or parts[0]!="package" or len(parts)<2
                    or any(p in ("",".","..","node_modules") or p.endswith((" ","."))
                           or ":" in p or "\\" in p or Path(p).is_reserved() for p in parts)):
                raise ValueError("Unsafe npm member")
            target=dest.joinpath(*parts[1:])
            target.parent.mkdir(parents=True,exist_ok=True)
            with src.extractfile(member) as stream,target.open("xb") as out:
                shutil.copyfileobj(stream,out)
    doc=json.loads((dest/"package.json").read_text(encoding="utf8"))
    if doc["name"]!=package["name"] or doc["version"]!=package["version"]:
        raise ValueError("Package identity mismatch")
    bins=doc.get("bin",{})
    if isinstance(bins,str):
        bins={doc["name"].split("/")[-1]:bins}
    return {k:str(dest/v) for k,v in bins.items() if len(dest.parts)<=3 and "node_modules" not in dest.parts[1:]}


def main():
    runtime=Path(__file__).parent
    root=runtime.parent
    packages=root/"packages"
    plan=json.loads((runtime/"steps.json").read_text(encoding="utf8"))
    tmp=root/"temp"
    site=tmp/"installed"
    if plan["python"] or plan["node"]:
        print("Installing packages",flush=True)
    if plan["python"]:
        # pip receives only local, hash-checked wheels. Never run builds or resolve URLs.
        # On Windows a 0700 mkdir builds an explicit user ACL that excludes the
        # AppContainer SID. Inherit the disposable temp directory ACL instead.
        code="""import os,runpy,sys
mkdir=os.mkdir
def make(path,mode=0o777,**kw):
    if mode==0o700:
        mode=0o777
    return mkdir(path,mode,**kw)
os.mkdir=make
sys.path.insert(0,sys.argv.pop(1))
runpy.run_module("pip",run_name="__main__")
"""
        argv=[sys.executable,"-I","-S","-c",code,str(next(runtime.glob("pip-*.whl"))),
              "--isolated","--disable-pip-version-check","install","--no-index","--no-deps","--no-compile",
              "--no-cache-dir","--only-binary=:all:","--target",str(site),*map(str,packages.glob("*.whl"))]
        subprocess.run(argv,check=True)
    bins={}
    for i,row in enumerate(plan["node"]):
        bins.update(install_node(row,packages/f"{i}.tgz"))
    os.environ["PYTHONPATH"]=os.pathsep.join([str(site),str(Path.cwd()/"src")])
    os.environ["CI"]="true"
    for args in plan["commands"]:
        print("Running",subprocess.list2cmdline(args),flush=True)
        if args[0]=="node-bin":
            if args[1] not in bins:
                raise ValueError("Missing local Node command")
            args=["node",bins[args[1]],*args[2:]]
        if args[0]=="node":
            if "--test" in args:
                if not any(a.startswith("--test-isolation") for a in args):
                    args.insert(1,"--test-isolation=none")
                if not any(a.startswith("--test-reporter") for a in args):
                    args.insert(1,"--test-reporter=tap")
            argv=[str(runtime/"node.exe"),"--preserve-symlinks","--preserve-symlinks-main",*args[1:]]
        else:
            if args[0]=="pytest":
                args=["python","-m","pytest",*args[1:]]
            if args[:3]==["python","-m","pytest"]:
                args.extend(["-s","-p","no:cacheprovider","--basetemp="+str(tmp/"pytest")])
            if args[0]=="check":
                args=["python","-c","import compileall,json,tomllib,pathlib; p=pathlib.Path('.'); "
                      "[json.loads(f.read_text(encoding='utf8')) for f in p.rglob('*.json') if 'node_modules' not in f.parts]; "
                      "[tomllib.loads(f.read_text(encoding='utf8')) for f in p.rglob('*.toml') if 'node_modules' not in f.parts]; "
                      "raise SystemExit(not compileall.compile_dir('.',quiet=1))"]
            if args[0]!="python":
                raise ValueError("Unknown runner")
            argv=[sys.executable,*args[1:]]
        result=subprocess.run(argv)
        if result.returncode:
            return result.returncode
    return 0


if __name__=="__main__":
    raise SystemExit(main())
