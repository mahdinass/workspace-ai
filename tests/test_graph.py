from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from workspace_ai.graph import build, Candidate, Result
from workspace_ai.state import Ledger
import pytest

def state(mode="GUIDED"):
    return {"run":"r", "manifest":{"project":{"id":"p","domain":"x","name":"t"},
            "execution":{"autonomy":mode},"objectives":{"acceptance_criteria":["x"],
            "problem_definition":"x","desired_outcome":"x"}}}


def plan(m, findings):
    return [dict(id=i, role="check", capability="check", objective="x", needs=deps)
            for i,deps in [("a",[]),("b",[]),("c",["a","b"])]]


def candidates():
    return [Candidate(provider="agy", model="fixture", capabilities=["check"],
                      capacity=2, available=True)]


def worker(req, task, inputs):
    assert set(inputs) == set(task.needs)
    return Result(request=req,status="returned",summary="claim",elapsed=0)


def test_restart(tmp_path):
    cfg = {"configurable":{"thread_id":"test"}}
    path = str(tmp_path/"cp.sqlite")
    def graph(cp):
        return build(cp, Ledger(tmp_path/"op.db"), plan, candidates, worker,
                     lambda o, results: {"x":"passed"} if len(results)==3 else {})
    with SqliteSaver.from_conn_string(path) as cp:
        assert graph(cp).invoke(state(), cfg)["__interrupt__"]
    with SqliteSaver.from_conn_string(path) as cp:
        g=graph(cp)
        out=g.invoke(Command(resume=True),cfg)
        assert len(out["outputs"])==3 and out["__interrupt__"]
        assert g.invoke(Command(resume=True),cfg)["status"]=="accepted"


@pytest.mark.parametrize("mode", ["AUTONOMOUS","HIGH_AUTONOMY"])
def test_stagnation(tmp_path,mode):
    with SqliteSaver.from_conn_string(":memory:") as cp:
        g=build(cp,Ledger(tmp_path/"op.db"),plan,candidates,worker,lambda *_:{"x":"failed"})
        out=g.invoke(state(mode),{"configurable":{"thread_id":"test"}})
        assert out["status"]=="unverified" and out["iteration"]==2
