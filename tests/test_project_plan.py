"""Synthetic registries only. No public requests, provider calls or host installation."""
import base64
import hashlib
import io
import json
import tarfile
import zipfile

import pytest
from workspace_ai import package_fetch,project_plan,windows_box
from workspace_ai.control import Stop


def registry():
    blobs={}
    for package in ("leaf","demo"):
        path=f"{package}-1.0-py3-none-any.whl"
        base=f"{package}-1.0.dist-info"
        archive=io.BytesIO()
        contents={package+".py":"value=42\n",base+"/METADATA":f"Metadata-Version: 2.1\nName: {package}\nVersion: 1.0\n",
                  base+"/WHEEL":"Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
        contents[base+"/RECORD"]="".join(f"{name},,\n" for name in [*contents,base+"/RECORD"])
        with zipfile.ZipFile(archive,"w") as wheel:
            for name,text in contents.items():
                wheel.writestr(name,text)
        url="https://files.pythonhosted.org/"+path
        blobs[url]=archive.getvalue()
        entry=dict(filename=path,url=url,digests=dict(sha256=hashlib.sha256(blobs[url]).hexdigest()))
        prefix="https://pypi.org/pypi/"+package
        blobs[prefix+"/json"]=json.dumps({"releases":{"1.0":[entry]}}).encode()
        blobs[prefix+"/1.0/json"]=json.dumps(dict(info=dict(requires_dist=["leaf==1.0"] if package=="demo" else []))).encode()
    archive=io.BytesIO()
    with tarfile.open(mode="w:gz",fileobj=archive) as tgz:
        for name,data in [("package.json",b'{"name":"sample","version":"1.0.0"}'),
                          ("index.js",b'module.exports=42;')]:
            info=tarfile.TarInfo("package/"+name)
            info.size=len(data)
            tgz.addfile(info,io.BytesIO(data))
    url="https://registry.npmjs.org/sample/-/sample-1.0.0.tgz"
    blobs[url]=archive.getvalue()
    integrity="sha512-"+base64.b64encode(hashlib.sha512(blobs[url]).digest()).decode()
    package=dict(dependencies={"sample":"1.0.0"},scripts={"test":"node --test"})
    lock=dict(lockfileVersion=3,packages={"":package,"node_modules/sample":dict(version="1.0.0",integrity=integrity,resolved=url)})
    files={"requirements.txt":"demo==1.0","test_sample.py":"import demo, leaf\ndef test_it(): assert demo.value==leaf.value==42",
           "package.json":json.dumps(package),"package-lock.json":json.dumps(lock),
           "test.js":"require('node:test')('dep',()=>require('node:assert').strictEqual(require('sample'),42))"}
    return files,blobs


def test_sandbox_install(tmp_path,monkeypatch):
    files,blobs=registry()
    monkeypatch.setattr(package_fetch,"download",blobs.__getitem__)
    approvals=[]
    result=windows_box.verify(tmp_path,files,"check",Stop(),approve=approvals.append)
    assert approvals==[dict(python=["demo==1.0"],npm=["sample@1.0.0"],commands=[["pytest"],["node","--test"]])]
    assert result["passed"] and result["tests"]==2,result["output"]
    assert sorted(result["dependencies"])==["demo==1.0","leaf==1.0","sample@1.0.0"]
    assert not list(tmp_path.iterdir())


def test_approval_required(tmp_path,monkeypatch):
    files,_=registry()
    monkeypatch.setattr(package_fetch,"download",lambda url:pytest.fail("No download before approval"))
    with pytest.raises(PermissionError):
        windows_box.verify(tmp_path,files,"test",Stop())


@pytest.mark.parametrize("prefix",["https://files.","https://registry."])
def test_digest(tmp_path,monkeypatch,prefix):
    files,blobs=registry()
    blobs[next(key for key in blobs if key.startswith(prefix))]=b"changed"
    monkeypatch.setattr(package_fetch,"download",blobs.__getitem__)
    with pytest.raises(ValueError,match="mismatch"):
        package_fetch.fetch(project_plan.detect(files),tmp_path,Stop())


def test_detection():
    assert project_plan.detect({"src/main.py":""},requested="test")["commands"]==[["pytest"]]
    assert project_plan.detect({"src/main.py":""})["commands"]==[["check"]]
    plan=project_plan.detect({"pyproject.toml":'[project]\ndependencies=["sample>=1"]\n[dependency-groups]\ntest=["helper"]',
                              "requirements-dev.txt":"-r included.txt","included.txt":"another","tests/a_test.py":""})
    assert plan["python"]==["another","helper","sample>=1"]
    assert plan["commands"]==[["pytest"]]
    assert project_plan.detect({"test.js":""})["commands"]==[["node","--test"]]
    assert project_plan.detect({"test.js":""},["node","entry.js"])["commands"]==[["node","entry.js"]]
    for bad in ({"requirements.txt":"demo @ https://example.invalid/x"},
                {"package.json":'{"dependencies":{"pkg":"*"}}'},
                {"package.json":'{"scripts":{"test":"node app.js | bad"}}'}):
        with pytest.raises(ValueError):
            project_plan.detect(bad)


def test_combined_constraints():
    _,blobs=registry()
    key="https://pypi.org/pypi/leaf/json"
    data=json.loads(blobs[key])
    data["releases"]["2.0"]=[dict(data["releases"]["1.0"][0],filename="leaf-2.0-py3-none-any.whl")]
    blobs[key]=json.dumps(data).encode()
    result=package_fetch.resolve(["leaf>=1","leaf<2"],blobs.__getitem__)
    assert str(result["leaf"][0])=="1.0"


def test_reject_download(tmp_path,monkeypatch):
    files,_=registry()
    monkeypatch.setattr(package_fetch,"download",lambda url:pytest.fail("Rejected fetch"))
    def reject(plan):
        raise PermissionError("Rejected")
    with pytest.raises(PermissionError,match="Rejected"):
        windows_box.verify(tmp_path,files,"check",Stop(),approve=reject)
    assert not list(tmp_path.iterdir())
