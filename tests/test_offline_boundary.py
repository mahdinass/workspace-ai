"""An in-process contract test. Nothing outside pytest temporary storage is used."""
from datetime import datetime, timezone
from hashlib import sha256

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from workspace_ai.adapters import execute
from workspace_ai.config import Manifest, Limits
from workspace_ai.context import MemoryItem, context
from workspace_ai.governance import evidence
from workspace_ai.graph import build, Candidate
from workspace_ai.state import Ledger


@pytest.mark.parametrize("correct", [False, True])
def test_claim_is_not_verification(tmp_path, correct):
    m = Manifest(project=dict(id="p", domain="tests", name="unit"),
                 memory=dict(project_scope=True),
                 objectives=dict(problem_definition="unit",desired_outcome="check",
                                 acceptance_criteria=["digest"]),
                 execution=dict(retries=0))
    record = MemoryItem(project="p", domain="tests", scope="project",
                        task_type="check", knowledge_type="fact", author="fixture",
                        status="verified", validity="active", confidence=1.0,
                        created=datetime.now(timezone.utc), source="ref",content="digest")
    def plan(manifest, findings):
        return [dict(id="check",role="review",objective="digest",capability="check")]

    def routes():
        return [Candidate(provider="codex",model="unavailable",capabilities=["check"],
                          capacity=1,available=True,remaining=0),
                Candidate(provider="claude",model="fixture",capabilities=["check"],
                          capacity=2,available=True)]

    def worker(req,task,inputs):
        assert req.model=="fixture"
        items=context(m,task.id,task.objective,
                      [record.model_copy(update={"project":"q"}),record],grants={"project"})
        assert items==[record]
        def replay(args,data,emit):
            assert data==b"digest"
            emit(b'{"type":"result","result":"I passed"}')
            return 0
        return execute(req,items[0].content,transport=replay)

    def review(objectives,outputs):
        return evidence(tmp_path,{"digest":{"observed":sha256(b"valid").hexdigest()}})

    (tmp_path/"observed").write_bytes(b"valid" if correct else b"invalid")
    ledger=Ledger(tmp_path/"ops.sqlite")
    config={"configurable":{"thread_id":"offline"}}
    with SqliteSaver.from_conn_string(str(tmp_path/"cp.sqlite")) as saver:
        graph=build(saver,ledger,plan,routes,worker,review,limits=Limits(free_ram_mib=0))
        result=graph.invoke({"run":"r","manifest":m.model_dump()},config)
        assert result["__interrupt__"][0].value["stage"]=="plan"
        result=graph.invoke(Command(resume=True),config)
        if correct:
            assert result["__interrupt__"][0].value["stage"]=="accept"
            result=graph.invoke(Command(resume=False),config)
        assert result["status"]=="unverified"
    with ledger.transaction() as connection:
        # No attribution for either rejected human acceptance or a bad independent digest.
        assert connection.execute("select outcome from metrics").fetchall()==[(None,)]
    assert not ledger.pending()
