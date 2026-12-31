"""Tests report a fixed 8 GiB of free memory, so other programs cannot decide the outcome.

No test asks the public malware list or starts the virus scanner. Tests of the scan replace these themselves.
The empty project folder is what scripts/setup.py creates.
"""
import pytest
from workspace_ai import apps,console,control,governance,package_fetch,scan,skills,vault


@pytest.fixture(autouse=True,scope="session")
def steady_memory():
    (console.ROOT/"Projects").mkdir(parents=True,exist_ok=True)
    before=governance.free_mib
    governance.free_mib=lambda:8192
    if hasattr(control,"free_mib"):
        control.free_mib=governance.free_mib
    yield
    governance.free_mib=before


@pytest.fixture(autouse=True)
def offline_scan(monkeypatch,tmp_path_factory):
    monkeypatch.setattr(vault,"HOME",tmp_path_factory.mktemp("keys"))
    monkeypatch.setattr(package_fetch,"HOME",tmp_path_factory.mktemp("downloads"))
    monkeypatch.setattr(scan,"known",lambda packages:{})
    monkeypatch.setattr(scan,"virus",lambda folder:None)


@pytest.fixture(autouse=True)
def requests_only(monkeypatch):
    """Making a private project copy takes seconds. Tests of the agents' own tools turn it on."""
    monkeypatch.setattr(control.Runtime,"own_tools",False)


@pytest.fixture(autouse=True)
def nobody_elses_setup(monkeypatch):
    """The skills on this computer and the apps of its accounts stay out of the tests."""
    def closed():
        raise AssertionError("A test may not open the owner's apps")
    monkeypatch.setattr(skills,"PLACES",())
    monkeypatch.setattr(skills,"SEEN",{})
    monkeypatch.setattr(apps,"RECENT",{})
    monkeypatch.setattr(apps,"LINES",dict(codex=lambda *a:closed(),claude=lambda *a:closed()))
