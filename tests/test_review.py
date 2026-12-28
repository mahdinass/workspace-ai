import hashlib
import subprocess
import pytest
from pathlib import Path
from workspace_ai.worktrees import propose
from workspace_ai.control import Controller,Store
from test_controller import config,Fixture,wait


def test_isolated_patch(tmp_path):
    git=r"C:\Program Files\Git\cmd\git.exe"
    root=tmp_path/"fixture"
    root.mkdir()
    def call(*args):
        subprocess.check_call([git,"-c","core.hooksPath=NUL","-c","user.name=test",
                               "-c","user.email=unit@localhost",*args],cwd=root)
    call("init","-q")
    source=root/"unit.py"
    source.write_bytes(b"x=1")
    call("add","unit.py")
    call("commit","--no-gpg-sign","-qm","fixture")
    base=hashlib.sha256(source.read_bytes()).hexdigest()
    for value in ("x=2","x=3"):
        item=propose(root,tmp_path,"unit.py",value,base)
        assert (Path(item["worktree"])/"unit.py").read_text()==value
        assert source.read_bytes()==b"x=1"
    with pytest.raises(PermissionError):
        propose(root,tmp_path,"unit.py","x=4","old")


def test_report_and_review(tmp_path):
    store=Store(tmp_path)
    (tmp_path/"witness").write_bytes(b"test")
    c=Controller(store,Fixture(tmp_path))
    rid=c.begin(config("AUTONOMOUS"))
    assert wait(c,rid)[1]=="waiting"
    report=store.report(rid)
    assert report["criteria"]=={"proof":"passed"} and not report["remaining_risks"]
    store.ledger.claim("uncertain","p",rid)
    with pytest.raises(PermissionError):
        c.reconcile(rid,"uncertain","cancelled","observed")
    c.control(rid,"cancel")
    assert store.report(rid)["remaining_risks"]
    c.reconcile(rid,"uncertain","cancelled","observed")
    assert not store.ledger.pending()
    assert store.report(rid)["status"]=="cancelled"
