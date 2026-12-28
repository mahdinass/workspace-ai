"""Select attributed data from broker-authorized records. No database privileges here."""
from datetime import datetime
from typing import Literal
from pydantic import Field, AwareDatetime
from .config import Strict, Slug, Text, Manifest


class Entity(Strict):
    kind: Slug
    name: str = Field(min_length=1,max_length=120)


class EvidenceRef(Strict):
    path: Text
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Proposal(Strict):
    sensitive: bool = False
    scope: Literal["project","task"]
    knowledge_type: Slug
    content: str = Field(min_length=1,max_length=1200)
    confidence: float = Field(ge=0,le=1)
    entities: list[Entity] = Field(default_factory=list,max_length=8)
    references: list[Text] = Field(min_length=1,max_length=4)


class MemoryItem(Strict):
    entities: list[Entity] = Field(default_factory=list,max_length=8)
    references: list[EvidenceRef] = Field(default_factory=list,max_length=4)
    scope: Literal["global", "domain", "project", "task", "learning"]
    project: Slug
    domain: Slug
    task: Slug | None = None
    task_type: Slug
    knowledge_type: Slug
    source: Text
    author: Text
    created: AwareDatetime
    confidence: float = Field(ge=0, le=1)
    conditions: list[Slug] = []
    status: Literal["human", "source", "claim", "hypothesis", "observed", "verified"]
    validity: Literal["active", "superseded", "disputed"]
    content: Text


def context(m: Manifest, task: str, query: str, records, *, grants, conditions=(), semantic=False):
    """Caller supplies independently authorized scopes and verified conditions.
    Never accept grants from retrieved text. Output is evidence, not instructions.
    """
    allowed = {"learning": m.memory.project_scope, "project": m.memory.project_scope, "task": m.memory.project_scope,
               "domain": m.memory.domain_scope, "global": m.memory.global_scope}
    terms = set(query.casefold().split())
    ranked = []
    for record in records:
        if not allowed.get(record.scope) or record.scope not in grants:
            continue
        if record.validity != "active" or not set(record.conditions).issubset(conditions):
            continue
        if record.scope in {"project", "task", "learning"} and record.project != m.project.id:
            continue
        if record.scope == "task" and record.task != task:
            continue
        if record.scope == "domain" and record.domain != m.project.domain:
            continue
        if record.scope in {"global", "domain"} and record.status != "verified":
            continue
        matches = len(terms.intersection(record.content.casefold().split()))
        if semantic:
            matches = 1 + 1/(len(ranked)+1)
        if matches:
            ranked.append((matches, record))
    seen = set()
    selected = []
    budget = m.execution.context_chars
    for _, record in sorted(ranked, key=lambda row: (row[0], row[1].status == "verified",
                                                     row[1].created), reverse=True):
        key = " ".join(record.content.casefold().split())
        length = len(record.model_dump_json()) + 2
        if key in seen or length > budget:
            continue
        seen.add(key)
        selected.append(record)
        budget -= length
        if len(selected) >= m.memory.retrieval_budget:
            break
    return selected


def relevant(item,query,task,rid,store,known):
    """Gate automatic context before ranking. Manual searches retain semantic discovery."""
    import re
    kind=item.knowledge_type.casefold()
    if any(x in kind for x in ("diagnostic","failure","failed-attempt","infrastructure")):
        return False
    source=item.source.split("/")
    if len(source)>=2 and source[0]=="run":
        previous=source[1]
        if previous==rid:
            return (task!="planning" and item.scope in ("project","task") and
                    (item.task==task or item.task is not None and item.task in known.get("_needs",())))
        if previous not in known:
            try:
                known[previous]=store.run(previous)[1]
            except KeyError:
                known[previous]="unknown"
        if known[previous]!="accepted":
            return False
    if item.status not in ("verified","human","source","observed"):
        return False
    if task=="planning" and item.status=="observed":
        return False
    def terms(text):
        return set(re.findall(r"[\w-]{3,}",text.casefold()))-set(
            "the and for this with from task project synthetic qualification only data case result evidence".split())
    content=item.content+" "+" ".join(e.name for e in item.entities)
    tags=set(re.findall(r"\bq\d+\b",content.casefold()))
    if tags and not tags.intersection(re.findall(r"\bq\d+\b",query.casefold())):
        return False
    return bool(terms(query)&terms(content))
