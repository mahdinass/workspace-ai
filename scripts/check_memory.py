"""Test separate workers against recovery data only."""
import uuid
from datetime import datetime,timezone
from workspace_ai.memory import local,Memory
from workspace_ai.context import MemoryItem
from workspace_ai.config import Manifest

prefix="offline-"+uuid.uuid4().hex+"-"
def driver(op,bank,text):
    return local(op,prefix+bank,text,rehearsal=True)

m=Manifest(project=dict(id="unit",domain="testing",name="fixture"),
    objectives=dict(problem_definition="test",desired_outcome="test",acceptance_criteria=["typed"]),
    memory=dict(project_scope=True))
item=MemoryItem(project="unit",domain="testing",task_type="unit",scope="project",
    knowledge_type="observation",author="human",confidence=1.0,status="observed",validity="active",
    source="controlled fixture",created=datetime.now(timezone.utc),content="A train travels on steel rails.")
Memory(m,{"project"},driver).retain(item,approved=True)
hits=Memory(m,{"project"},driver).search("Which vehicle uses railroad tracks?")
assert hits and hits[0]["content"]==item.content and hits[0]["source"]==item.source
print("Independent retain and recall workers passed")
