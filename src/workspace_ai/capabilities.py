"""Host-owned procedures. Only fixed registry keys may cross project boundaries."""
import json
import re

# Name, task keywords, procedure. Ordered from specific to general.
SKILLS = {
    "strategic-planning": ("", "Map criteria to independent tasks and explicit dependencies."),
    "completion-audit": ("", "Check each criterion against independent evidence and flag gaps."),
    "context-compression": ("", "Merge duplicate claims while preserving sources and disagreements."),
    "debugging": ("debug bug exception crash regression", "Isolate the smallest failing case and check the suspected cause."),
    "test-generation": ("tests test coverage pytest", "Specify inputs and expected outcomes for normal and boundary cases."),
    "code-review": ("review audit", "Trace changes for regressions and cite concrete failure paths."),
    "code-implementation": ("code implement refactor python", "Keep changes scoped and preserve existing interfaces."),
    "fact-verification": ("verify validate fact", "Check each claim against its source and flag uncertainty."),
    "document-analysis": ("document pdf report", "Separate quoted evidence from interpretation and retain locations."),
    "data-analysis": ("data table statistics calculate", "Check units, missing values and denominators before drawing conclusions."),
    "research": ("research search sources", "Compare independent sources and disclose missing evidence."),
    "task-delivery": ("", "Check the requested deliverable against its acceptance criteria."),
}
ROLES = {"planner":"strategic-planning","reviewer":"completion-audit","synthesis":"context-compression"}
CHECKS = {
    "compact": "Use one concise statement per distinct finding.",
    "repair": "Before returning, check for missing evidence and contract violations.",
}


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS skill_trials(
        run TEXT, iteration INTEGER, task TEXT, attempt INTEGER, skill TEXT, variant TEXT,
        PRIMARY KEY(run,iteration,task,attempt))""")
    db.execute("CREATE TABLE IF NOT EXISTS shared_procedures(skill TEXT PRIMARY KEY, variant TEXT)")


def record(db,run):
    for raw, in db.execute("SELECT payload FROM journal WHERE run=? AND event='context' ORDER BY seq",(run,)):
        row=json.loads(raw)
        if row.get("skill") in SKILLS and row.get("variant") in ("base",*CHECKS):
            db.execute("INSERT OR REPLACE INTO skill_trials VALUES(?,?,?,?,?,?)",
                       (run,row["iteration"],row["task"],row["attempt"],row["skill"],row["variant"]))


def history(db,project):
    rows=db.execute("""SELECT skill,provider,model,effort,variant,count(*),sum(passed),
        CASE WHEN count(tokens)=count(*) THEN avg(tokens) END
        FROM routing_samples JOIN skill_trials USING(run,iteration,task,attempt)
        WHERE project=? GROUP BY skill,provider,model,effort,variant""",(project,))
    groups={}
    for skill,provider,model,effort,variant,n,w,t in rows:
        groups.setdefault((skill,provider,model,effort),{})[variant]=(n,w,t)
    return groups


def decide(stats,shared=None):
    # A bounded trial uses normal assignments only. Never run extra inference.
    n,w,t=stats.get("base",(0,0,None))
    variant=next((k for k in CHECKS if k in stats),None)
    if not variant:
        if n>=3:
            variant="compact" if n==w else "repair"
        elif shared in CHECKS:
            variant=shared
        else:
            return "base","collecting"
    count,passed,cost=stats.get(variant,(0,0,None))
    if count-passed>=2:
        return "base","rolled back"
    if count<3:
        return variant,"trial"
    if n<3:
        return "base","measuring baseline"
    if passed*n>w*count or (passed*n==w*count and cost and t and cost<t):
        return variant,"proven"
    return "base","retained baseline"


def procedure(skill,variant):
    return SKILLS[skill][1]+(" "+CHECKS[variant] if variant in CHECKS else "")


def select(task,role,req,allowed,groups,shared):
    words=set(re.findall("[a-z]+",(task.role+" "+task.capability+" "+task.objective).lower()))
    skill=ROLES.get(role)
    if not skill:
        skill=next((k for k,(keys,_) in SKILLS.items() if words.intersection(keys.split())),
                   "research" if role in ("research","evidence") else "task-delivery")
    if allowed and skill not in allowed:
        return None
    stats=groups.get((skill,req.provider,req.model,req.effort),{})
    variant,_=decide(stats,shared.get(skill))
    return dict(name=skill,version="1."+variant,method=procedure(skill,variant))


def shared_rules(db):
    return {k:v for k,v in db.execute("SELECT skill,variant FROM shared_procedures")
            if k in SKILLS and v in CHECKS}


def learning(db,project):
    for (skill,provider,model,effort),stats in history(db,project).items():
        variant,state=decide(stats)
        yield dict(skill=skill,provider=provider,model=model,effort=effort,variant=variant,
                   state=state,stats=stats,method=procedure(skill,variant))


def share(store,m,skill,variant):
    if skill not in SKILLS:
        raise ValueError
    with store.ledger.transaction() as db:
        if variant is None:
            db.execute("DELETE FROM shared_procedures WHERE skill=?",(skill,))
        elif variant in CHECKS and any(r["skill"]==skill and r["variant"]==variant and r["state"]=="proven"
                                       for r in learning(db,m.project.id)):
            db.execute("INSERT OR REPLACE INTO shared_procedures VALUES(?,?)",(skill,variant))
        else:
            raise PermissionError
    return {"updated":True}


def report(db,m):
    from .tools import SERVERS, permitted
    return dict(skills={k:v for k,(_,v) in SKILLS.items() if not m.capabilities.skills or k in m.capabilities.skills},
                servers=[dict(name=name,kind=kind,actions=sorted(actions),eligible=permitted(m,kind),
                              granted=name in m.capabilities.mcp_servers) for kind,(name,actions) in SERVERS.items()]
                +[dict(name="project-desktop",kind="preview",actions=["preview"],eligible=False,
                       granted="project-desktop" in m.capabilities.mcp_servers)],
                learning=list(learning(db,m.project.id)),shared=shared_rules(db))
