"""Integration invariants using the template in memory, never a real project."""
import json
from pathlib import Path
import pytest
from workspace_ai.config import Manifest
from workspace_ai.console import ROOT
from workspace_ai.governance import Governor
from workspace_ai.state import Ledger
from workspace_ai.config import Limits


def test_template():
    folder=ROOT/"_system/templates/project"
    source=(folder/"PROJECT.yaml").read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        Manifest.model_validate_json(source)
    for field in ("PROJECT_ID","PROJECT_NAME","DOMAIN","PROBLEM","OUTCOME"):
        source=source.replace("{{"+field+"}}","check")
    with pytest.raises(ValueError):
        Manifest.model_validate_json(source)
    m=Manifest.model_validate_json(source.replace("{{CRITERION}}","valid"))
    assert all((folder/file).is_file() for file in m.entrypoints.values())
    assert not m.permissions.desktop and not m.permissions.browser
    assert not m.permissions.writable_paths and not m.permissions.external_services
    assert m.verification.final_human_approval and m.models.authentication=="subscription_only"


def test_review_replay(tmp_path):
    ledger=Ledger(tmp_path/"check.sqlite")
    governor=Governor(ledger,Limits())
    ledger.claim("op","p","r")
    with ledger.transaction() as db:
        db.execute("INSERT INTO metrics(operation) VALUES('op')")
    governor.assess("op",True)
    governor.assess("op",True)
    with pytest.raises(ValueError):
        governor.assess("op",False)

