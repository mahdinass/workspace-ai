"""What this project already learned from its own reviewed goals. The ledger is the only source of text.

The semantic index only suggests which passages matter. A passage reaches an agent only when it still
matches a reviewed answer in this project, so nothing written into the index can add or change content.
"""
import asyncio
import hashlib
import json
import math
import re
import threading

from .memory import local
from .reliability import redact

driver=local
COMMON=set("what from this that with your please project should these into have about would could which when where "
           "there their they them then than been will make made some more most each other using used also only".split())
PASSAGE=900
# The index loads its own local model for each request.
RESERVE=4096


def words(text):
    return set(re.findall(r"\w{3,}",text.casefold()))-COMMON


def passages(text):
    """Whole paragraphs where possible, in bounded pieces."""
    pieces=[]
    for block in re.split(r"\n\s*\n",text):
        block=block.strip()
        while len(block)>PASSAGE:
            cut=max(block.rfind(". ",0,PASSAGE),block.rfind("\n",0,PASSAGE))
            cut=cut+1 if cut>PASSAGE//3 else PASSAGE
            pieces.append(block[:cut].strip())
            block=block[cut:].strip()
        if pieces and len(pieces[-1])+len(block)+2<=PASSAGE:
            pieces[-1]+="\n\n"+block
        elif block:
            pieces.append(block)
    return [p for p in pieces if p]


def bank(project):
    return "goals-"+hashlib.sha256(json.dumps(["reviewed-goals",project]).encode()).hexdigest()[:32]


def mark(run,passage):
    return hashlib.sha256((run+"\n"+passage).encode()).hexdigest()


def reviewed(store,project,current):
    from . import workspace
    with store.ledger.transaction() as db:
        workspace.setup(db)
        return db.execute(f"""SELECT r.id,json_extract(g.payload,'$.text'),json_extract(a.payload,'$.summary'),date(a.ts,'unixepoch')
            FROM runs r JOIN journal g ON g.run=r.id AND g.event='goal'
            JOIN journal a ON a.run=r.id AND (a.event='goal_answer' AND r.status='answered' OR a.event='milestone_done')
            WHERE r.project=? AND r.id!=? AND r.id NOT IN ({workspace.GONE_RUNS})
            AND json_extract(g.payload,'$.memory_scope') IS NOT NULL ORDER BY a.seq DESC LIMIT 200""",
            (project,current)).fetchall()


def notes(store,project,current,terms,limit=4):
    """The owner's earlier corrections, so they do not have to repeat them."""
    from . import workspace
    with store.ledger.transaction() as db:
        workspace.setup(db)
        rows=db.execute(f"""SELECT j.payload FROM journal j JOIN runs r ON r.id=j.run
            JOIN journal g ON g.run=r.id AND g.event='goal'
            WHERE r.project=? AND r.id!=? AND r.id NOT IN ({workspace.GONE_RUNS}) AND j.event='steer'
            AND json_extract(g.payload,'$.memory_scope') IS NOT NULL ORDER BY j.seq DESC LIMIT 60""",(project,current)).fetchall()
    found=[]
    for raw, in rows:
        text=redact(json.loads(raw))[:400]
        if terms&words(text) and text not in found:
            found.append(text)
    return found[:limit]


def suggestions(project,query):
    """Marks proposed by the local semantic index, best first. Empty when it is unavailable."""
    found=[]
    for row in driver("recall",bank(project),query[:2048]):
        try:
            value=json.loads(row)["mark"]
        except (ValueError,TypeError,KeyError):
            continue
        if isinstance(value,str):
            found.append(value)
    return found


def recall(store,project,current,query,*,room=5000,semantic=True,report=lambda reason:None):
    terms=words(query)
    rows=reviewed(store,project,current)
    if not rows or not terms:
        return []
    entries=[dict(run=rid,date=day,question=title[:200],text=p) for rid,title,text,day in rows for p in passages(text)]
    seen={}
    for entry in entries:
        entry["words"]=words(entry["question"]+" "+entry["text"])
        for w in entry["words"]&terms:
            seen[w]=seen.get(w,0)+1
    # Rare shared words say more than common ones. Newer answers win ties.
    lexical=sorted((e for e in entries if e["words"]&terms),
                   key=lambda e:-sum(math.log(1+len(entries)/seen[w]) for w in e["words"]&terms))
    marks=[]
    if semantic:
        try:
            marks=suggestions(project,query)
        except Exception as exc:
            report(type(exc).__name__)
    by_mark={mark(e["run"],e["text"]):e for e in entries}
    score={}
    for ranking in (lexical,[by_mark[m] for m in marks if m in by_mark]):
        for position,entry in enumerate(ranking):
            score[id(entry)]=score.get(id(entry),0)+1/(20+position)
    ordered=sorted((e for e in entries if id(e) in score),key=lambda e:-score[id(e)])

    from mcp.server.mcpserver import MCPServer
    server=MCPServer("project-recall")

    @server.tool()
    def search_reviewed_answers() -> str:
        """Find passages related to the current request inside the approved project."""
        chosen=[]
        used={}
        left=room
        for entry in ordered:
            if used.get(entry["run"],0)>=2 or len(entry["text"])+260>left or len(chosen)>=6:
                continue
            used[entry["run"]]=used.get(entry["run"],0)+1
            left-=len(entry["text"])+260
            chosen.append(dict(run=entry["run"],date=entry["date"],question=redact(entry["question"]),excerpt=redact(entry["text"])))
        return json.dumps(chosen)

    result=asyncio.run(server.call_tool("search_reviewed_answers",{}))
    if result.is_error:
        raise ValueError("Local recall failed")
    return json.loads(result.content[0].text)


def remember(store,project,rid):
    """Index a reviewed answer after delivery. Failure only loses a search hint, never the answer."""
    def index():
        try:
            from .governance import free_mib
            if free_mib()<RESERVE:
                store.event(rid,"memory_index_skipped",dict(reason="Low memory. Keyword recall still finds this answer"))
                return
            rows=[r for r in reviewed(store,project,"") if r[0]==rid]
            count=0
            for _,title,text,_ in rows:
                for passage in passages(text)[:8]:
                    clean=redact(passage)
                    driver("retain",bank(project),json.dumps(dict(mark=mark(rid,passage),question=redact(title[:200]),
                                                                  passage=clean),ensure_ascii=False))
                    count+=1
            store.event(rid,"memory_indexed",dict(passages=count))
        except Exception as exc:
            try:
                store.event(rid,"memory_index_skipped",dict(reason=type(exc).__name__))
            except Exception:
                pass  # The store may already be closed. The answer itself is saved.
    thread=threading.Thread(target=index,daemon=True,name="goal-memory")
    thread.start()
    return thread
