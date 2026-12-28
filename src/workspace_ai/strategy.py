"""Local scheduling estimates and replayable, project-bound workflow templates."""
import json
import math
import re
import time
from collections import defaultdict

from . import reliability, steps


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS allowance_history(
        provider TEXT, account TEXT, observed REAL, remaining REAL, reset REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS strategies(
        project TEXT PRIMARY KEY, mode TEXT, template TEXT, priority TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS templates(
        project TEXT, manifest TEXT, fingerprint TEXT, run TEXT, uses INTEGER,
        PRIMARY KEY(project,manifest,fingerprint))""")
    db.execute("""CREATE TABLE IF NOT EXISTS workflow_trials(
        run TEXT PRIMARY KEY, project TEXT, manifest TEXT, fingerprint TEXT,
        accepted INTEGER, calls INTEGER, iterations INTEGER)""")
    db.execute("CREATE INDEX IF NOT EXISTS workflow_scope ON workflow_trials(project,manifest,fingerprint)")


def observe(db, provider, account, left, reset, now):
    setup(db)
    db.execute("DELETE FROM allowance_history WHERE provider=? AND observed<?", (provider, now-86400))
    db.execute("INSERT INTO allowance_history VALUES(?,?,?,?,?)", (provider,account,now,left,reset))


def forecast(db, provider, account, now):
    # Never combine windows across a reset, account change or observed refill.
    rows = db.execute("""SELECT observed,remaining,reset FROM allowance_history
        WHERE provider=? AND account=? AND observed BETWEEN ? AND ?
        ORDER BY rowid DESC LIMIT 300""", (provider,account,now-21600,now)).fetchall()
    if not rows:
        return None
    at,left,reset = rows[0]
    if now-at >= 900 or reset <= now:
        return None
    start,initial = at,left
    for t,value,end in rows[1:]:
        if abs(end-reset)>60 or value<initial or t>=start:
            break
        start,initial = t,value
    rate = (initial-left)*3600/(at-start) if at-start>=300 else 0
    depletion = at+left*3600/rate if rate>0 else None
    return dict(provider=provider, remaining=left, reset=reset, observed=at,
                hourly=round(rate,2) if rate else None, depletion=depletion,
                pressure=left<=10 or bool(depletion and depletion<reset))


def rank_memory(rows, task):
    terms = set(re.findall(r"\w{4,}", task.objective.lower()))
    def score(row):
        words = set(re.findall(r"\w{4,}",row["content"].lower()))
        return (row.get("status") in ("verified","human"),len(words & terms),
                row.get("confidence") or 0, -len(row["content"]))
    return sorted(rows,key=score,reverse=True)


def repair_lessons(db, project):
    """Learn counts only. A previous agent's text can never become an instruction."""
    counts=defaultdict(lambda:defaultdict(int))
    rows=db.execute("""SELECT j.payload FROM journal j JOIN runs r ON j.run=r.id
        WHERE r.project=? AND r.status IN ('accepted','blocked') AND j.event='validation'
        AND NOT EXISTS(SELECT 1 FROM operations o WHERE o.run=r.id AND o.status='pending')
        ORDER BY j.seq DESC LIMIT 300""",(project,))
    for raw, in rows:
        item=json.loads(raw)
        if item.get("outcome")!="invalid" or not item.get("response_hash"):
            continue
        kind=item.get("diagnostic",{}).get("stage")
        if kind in ("schema","identity","content","semantic","dependency"):
            counts[item.get("role"),item.get("capability")][kind]+=1
    return [dict(role=role,capability=cap,stage=k,occurrences=n)
            for (role,cap),errors in counts.items() for k,n in errors.items() if n>=2]


def critical_order(ready, plan, priority):
    """Prefer the requested branch, then the longest remaining dependency chain."""
    by_id={t["id"]:t for t in plan}
    depth={}
    def length(key):
        if key not in depth:
            depth[key]=1+max((length(k) for k,t in by_id.items() if key in t["needs"]),default=0)
        return depth[key]
    preferred=set()
    def mark(key):
        if key in by_id and key not in preferred:
            preferred.add(key)
            for parent in by_id[key]["needs"]:
                mark(parent)
    mark(priority)
    return sorted(ready,key=lambda t:(t["id"] not in preferred,-length(t["id"])))


def options(db, m):
    row=db.execute("SELECT mode,template,priority FROM strategies WHERE project=?",(m.project.id,)).fetchone()
    mode,template,priority=row or ("balanced",None,None)
    # Old dashboards saved NULL even when only the work style was changed.
    # Keep a distinct explicit opt-out for future runs.
    if m.execution.autonomy not in ("GUIDED","MANUAL") or template=="fresh":
        return dict(mode=mode,template=None,priority=None)
    return dict(mode=mode,template=template or "recommended",priority=priority)


def reset_plan(db,project):
    db.execute("""UPDATE strategies SET template=CASE WHEN template='fresh' THEN 'fresh' END,
                  priority=NULL WHERE project=?""",(project,))


def validated_template(db,m,key):
    if m.execution.autonomy not in ("GUIDED","MANUAL"):
        raise PermissionError
    row=db.execute("""SELECT t.run,r.manifest FROM templates t JOIN runs r ON r.id=t.run AND r.project=t.project
        WHERE t.project=? AND t.manifest=? AND t.fingerprint=? AND r.status='accepted'
        AND NOT EXISTS(SELECT 1 FROM operations o WHERE o.run=r.id AND o.status='pending')""",
        (m.project.id,steps.digest(m.model_dump()),key)).fetchone()
    if not row or type(m).model_validate_json(row[1])!=m:
        raise PermissionError("Workflow scope changed")
    plan=last_plan(db,row[0])
    if not plan or steps.digest(plan)!=key:
        raise PermissionError("Workflow changed")
    return reliability.validate_plan(plan)


def last_plan(db,rid):
    row=db.execute("SELECT payload FROM journal WHERE run=? AND event='plan' ORDER BY seq DESC LIMIT 1",(rid,)).fetchone()
    return json.loads(row[0]) if row else []


def learn(db,rid):
    from .config import Manifest
    row=db.execute("""SELECT manifest,status FROM runs WHERE id=? AND status IN ('accepted','unverified','blocked')
        AND NOT EXISTS(SELECT 1 FROM operations WHERE run=? AND status='pending')""",(rid,rid)).fetchone()
    if not row:
        return
    m=Manifest.model_validate_json(row[0])
    plan=last_plan(db,rid)
    if not plan or m.execution.autonomy not in ("GUIDED","MANUAL"):
        return
    reliability.guard(json.dumps(plan,ensure_ascii=False))
    reliability.validate_plan(plan)
    key=steps.digest(plan)
    pid,scope=m.project.id,steps.digest(m.model_dump())
    count=db.execute("SELECT count(*) FROM calls WHERE run=?",(rid,)).fetchone()[0]
    cycles=db.execute("SELECT count(*) FROM journal WHERE run=? AND event='plan'",(rid,)).fetchone()[0]
    inserted=db.execute("INSERT OR IGNORE INTO workflow_trials VALUES(?,?,?,?,?,?,?)",
                        (rid,pid,scope,key,int(row[1]=="accepted"),count,cycles)).rowcount
    if not inserted or row[1]!="accepted":
        return
    db.execute("""INSERT INTO templates VALUES(?,?,?,?,1) ON CONFLICT(project,manifest,fingerprint)
        DO UPDATE SET uses=uses+1, run=excluded.run""",(pid,scope,key,rid))


def recommended(db,m):
    if m.execution.autonomy not in ("GUIDED","MANUAL"):
        return None
    # Require repeat, first-cycle acceptance and no known unsuccessful completions.
    # Ranking minimizes observed calls. Every reuse still requires plan approval.
    row=db.execute("""SELECT fingerprint FROM workflow_trials WHERE project=? AND manifest=?
        GROUP BY fingerprint HAVING count(*)>=2 AND min(accepted)=1 AND max(iterations)=1 AND min(calls)>0
        ORDER BY avg(calls),count(*) DESC,fingerprint LIMIT 1""",
        (m.project.id,steps.digest(m.model_dump()))).fetchone()
    return row[0] if row else None


def library(db,m,preferred=None,pinned=None):
    rows=db.execute("""SELECT t.fingerprint,t.run,t.uses,count(*),avg(w.calls)
        FROM templates t JOIN workflow_trials w USING(project,manifest,fingerprint)
        WHERE t.project=? AND t.manifest=? GROUP BY t.fingerprint
        ORDER BY (t.fingerprint IN (?,?)) DESC,t.uses DESC,t.rowid DESC LIMIT 12""",
        (m.project.id,steps.digest(m.model_dump()),preferred,pinned)).fetchall()
    return [dict(key=k,run=r,uses=n,trials=trials,mean_calls=round(avg,1),
                 tasks=[dict(id=t["id"],role=t["role"],objective=t["objective"],needs=t["needs"])
                 for t in last_plan(db,r)]) for k,r,n,trials,avg in rows]


def configure(store,m,mode,template,priority):
    if mode not in ("balanced","conserve","thorough"):
        raise ValueError
    with store.ledger.transaction() as db:
        if template=="recommended":
            if priority is not None or m.execution.autonomy not in ("GUIDED","MANUAL"):
                raise ValueError
        elif template not in (None,"fresh"):
            tasks=validated_template(db,m,template)
            if priority is not None and priority not in {t.id for t in tasks}:
                raise ValueError
        elif priority is not None:
            raise ValueError
        db.execute("INSERT OR REPLACE INTO strategies VALUES(?,?,?,?)",(m.project.id,mode,template,priority))
        return options(db,m)


def benchmark(db,project):
    """Compare the early winner against peers on later observed attempts only."""
    groups=defaultdict(lambda:defaultdict(list))
    for role,cap,level,target,p,model,effort,passed,tokens in db.execute("""
        SELECT role,capability,complexity,target,provider,model,effort,passed,tokens
        FROM routing_samples WHERE project=? ORDER BY rowid DESC LIMIT 2000""",(project,)):
        groups[role,cap,level,target][p,model,effort].append((passed,tokens))
    results=[]
    def evaluate(rows):
        wins=sum(v for v,_ in rows)
        cost=round(sum(t for _,t in rows)/wins) if wins and all(t for _,t in rows) else None
        return dict(success=wins/len(rows),tokens=cost,count=len(rows))
    for (role,cap,level,target),arms in groups.items():
        eligible={key:rows for key,rows in arms.items() if len(rows)>=6}
        if len(eligible)<2:
            continue
        def score(key):
            train=evaluate(eligible[key][3:])
            return (train["success"],-(train["tokens"] or math.inf))
        winner=max(eligible,key=score)
        test=evaluate(eligible[winner][:3])
        peers=evaluate([v for k,rows in eligible.items() if k!=winner for v in rows[:3]])
        better=test["success"]>peers["success"] or (test["success"]==peers["success"] and
            bool(test["tokens"] and peers["tokens"] and test["tokens"]<peers["tokens"]))
        results.append(dict(role=role,capability=cap,complexity=level,target=target,provider=winner[0],
                            model=winner[1],effort=winner[2],recent=test,peers=peers,confirmed=better))
    return results
