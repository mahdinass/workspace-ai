from datetime import datetime, timezone
from workspace_ai.context import MemoryItem, context, Manifest


def test_context_boundaries():
    m = Manifest(project=dict(id="one", name="n", domain="d"),
                 objectives=dict(problem_definition="a", desired_outcome="b",
                                 acceptance_criteria=["c"]),
                 memory=dict(project_scope=True, domain_scope=True))
    item = MemoryItem(scope="project", project="one", domain="d", task_type="test",
                      knowledge_type="fact", source="ref", author="human", confidence=0.8,
                      created=datetime.now(timezone.utc), status="claim",
                      validity="active", content="relevant data")
    def select(*records):
        return context(m, "task", "relevant", records, grants={"domain","project","task"})
    assert not context(m,"task","relevant",[item],grants=set())
    for update in [dict(project="two"),dict(scope="task",task="other"),
                   dict(scope="domain"),dict(validity="disputed"),dict(conditions=["x"]),
                   dict(scope="global",status="verified")]:
        assert not select(item.model_copy(update=update))
    assert select(item,item)==[item]
    assert select(item.model_copy(update={"scope":"domain","status":"verified"}))
