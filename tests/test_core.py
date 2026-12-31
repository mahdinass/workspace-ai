import pytest
from concurrent.futures import ThreadPoolExecutor
from workspace_ai.config import Manifest, Permissions, Execution, Models, Objectives, checked_path
from workspace_ai.state import Ledger


@pytest.mark.parametrize("path", ["../etc", "C:foo", r"\\host\file", "/abs", "x:ads",
                                  "nul.txt", "x./a", r"a\..\b", "a/*"])
def test_escape(path):
    with pytest.raises(ValueError):
        Permissions(writable_paths=[path])


def test_limits(tmp_path):
    assert checked_path(tmp_path, "src/file") == tmp_path / "src/file"
    assert Execution(concurrency=4).concurrency == 4
    with pytest.raises(ValueError):
        Execution(concurrency=0)
    with pytest.raises(ValueError):
        Models(authentication="api")
    with pytest.raises(ValueError):
        Objectives(problem_definition="a", desired_outcome="b", acceptance_criteria=[])
    assert Manifest.model_json_schema()["additionalProperties"] is False


def test_crash_and_backup(tmp_path):
    path = tmp_path / "ops.db"
    ledger = Ledger(path)
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(lambda _: ledger.claim("op", "p", "r"), range(8))) == 1
    recovered = Ledger(path)
    assert recovered.pending() == [("op",)]
    assert not recovered.claim("op", "p", "r")
    copy = tmp_path / "copy.db"
    recovered.backup(copy)
    with pytest.raises(FileExistsError):
        recovered.backup(copy)
    assert Ledger(copy).pending() == [("op",)]
    recovered.finish("op", "completed", "ref")
    assert not Ledger(path).pending()
    with pytest.raises(ValueError):
        recovered.finish("op", "completed", "ref")


def test_a_file_that_is_read_right_now_is_replaced_a_moment_later(tmp_path):
    import threading
    from workspace_ai.config import patiently
    path,new=tmp_path/"a",tmp_path/"b"
    path.write_text("old")
    new.write_text("new")
    held=path.open()
    with pytest.raises(PermissionError):
        patiently(lambda:new.replace(path),.1)
    threading.Timer(.2,held.close).start()
    patiently(lambda:new.replace(path))
    assert path.read_text()=="new"
