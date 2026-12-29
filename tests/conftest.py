"""Tests report a fixed 8 GiB of free memory, so other programs cannot decide the outcome.

No test asks the public malware list or starts the virus scanner. Tests of the scan replace these themselves.
The empty project folder is what scripts/setup.py creates.
"""
import pytest
from workspace_ai import console, control, governance, scan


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
def offline_scan(monkeypatch):
    monkeypatch.setattr(scan,"known",lambda packages:{})
    monkeypatch.setattr(scan,"virus",lambda folder:None)
