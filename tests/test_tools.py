import asyncio
import pytest
from workspace_ai.tools import lease, Supervised, server


def test_exclusive(tmp_path):
    path=tmp_path/"lease"
    with lease(path):
        with pytest.raises(OSError):
            with lease(path):
                pytest.fail()
    with lease(path):
        pass


def test_denied():
    assert server("desktop").env["ANONYMIZED_TELEMETRY"]=="false"
    with pytest.raises(PermissionError):
        asyncio.run(Supervised().action(None,"desktop","Snapshot",{},None))
