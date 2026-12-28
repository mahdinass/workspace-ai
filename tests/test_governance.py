import pytest
from workspace_ai.governance import Governor,evidence
from workspace_ai.state import Ledger
from workspace_ai.config import Limits
from hashlib import sha256


def test_capacity(tmp_path):
    g=Governor(Ledger(tmp_path/"l.db"),Limits(concurrency=1,free_ram_mib=0))
    with g.slot("agy"):
        with pytest.raises(BlockingIOError):
            with g.slot("codex"):
                pytest.fail()
    g.exhausted("agy",60)
    with pytest.raises(BlockingIOError):
        with g.slot("agy"):
            pytest.fail()
    assert g.report("ml","research")==[]


def test_review(tmp_path):
    (tmp_path/"x").write_bytes(b"correct")
    criteria={"one":{"x":sha256(b"correct").hexdigest()},"two":{"x":"bad"},"three":{}}
    assert evidence(tmp_path,criteria)=={"one":"passed","two":"failed","three":"human"}
