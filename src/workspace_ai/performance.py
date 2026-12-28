"""Project-local outcomes for model and effort selection. No provider calls."""
import json
import math
from collections import defaultdict

from . import diagnostics
from .routing import EFFORTS, effort_for


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS routing_samples(
        project TEXT, run TEXT, iteration INTEGER, task TEXT, attempt INTEGER,
        role TEXT, capability TEXT, complexity INTEGER, target INTEGER,
        provider TEXT, model TEXT, effort TEXT, passed INTEGER, tokens INTEGER,
        PRIMARY KEY(run,iteration,task,attempt))""")
    db.execute("CREATE INDEX IF NOT EXISTS routing_project ON routing_samples(project)")


def token_count(provider, usage):
    totals = diagnostics.tokens(provider, usage)
    inputs, outputs = totals["input_total"], totals["output"]
    if provider == "agy":
        # Only a reported total is comparable when cache accounting is unknown.
        total = (usage or {}).get("total_tokens")
    else:
        total = inputs + outputs if None not in (inputs, outputs) else None
    return total if type(total) is int and 0 < total < 2**63 else None


def record(db, run, status):
    """Credit the accepted cycle only. Never treat an outage as a quality failure."""
    if status not in ("accepted", "blocked"):
        return
    row = db.execute("SELECT project FROM runs WHERE id=? AND status=?", (run, status)).fetchone()
    if not row or db.execute("SELECT 1 FROM operations WHERE run=? AND status='pending'", (run,)).fetchone():
        return
    disputed = set()
    for raw, in db.execute("SELECT payload FROM journal WHERE run=? AND event='verification'", (run,)):
        review = json.loads(raw)
        if review.get("method") == "separate reviewer context":
            disputed.update((review["iteration"], task) for task in review.get("disputed", []))
    last_row = db.execute("SELECT payload FROM journal WHERE run=? AND event='validation' ORDER BY seq DESC LIMIT 1",
                          (run,)).fetchone()
    if not last_row:
        return
    last = json.loads(last_row[0]).get("iteration")
    for raw, in db.execute("SELECT payload FROM journal WHERE run=? AND event='validation' ORDER BY seq", (run,)):
        e = json.loads(raw)
        if (not e.get("response_hash") or e.get("role") == "coordinator" or "target" not in e
                or e.get("confirmed_model") not in (None, e["requested_model"])):
            continue
        passed = e["outcome"] == "validated" and status == "accepted" and e["iteration"] == last
        invalid = (e["outcome"] == "invalid" and e.get("diagnostic", {}).get("stage")
                   in ("schema", "identity", "content", "semantic", "dependency"))
        contradicted = (status == "accepted" and e["iteration"] != last and e["outcome"]=="validated"
                        and (e["iteration"], e["task"]) in disputed)
        if not (passed or invalid or contradicted):
            continue
        db.execute("""INSERT OR IGNORE INTO routing_samples VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (row[0], run, e["iteration"], e["task"], e["attempt"], e["role"], e["capability"],
                    e["complexity"], e["target"], e["provider"], e["requested_model"],
                    e.get("requested_effort"), int(passed), token_count(e["provider"], e.get("reported_tokens"))))


def summary(db, project):
    # Recent observations keep old performance from dominating after a model update.
    rows = db.execute("""WITH recent AS (
        SELECT *, row_number() OVER (PARTITION BY role,capability,complexity,target,provider,model,effort
                                     ORDER BY rowid DESC) AS position
        FROM routing_samples WHERE project=?)
        SELECT role,capability,complexity,target,provider,model,effort,count(*),sum(passed),
               count(tokens),total(tokens) FROM recent WHERE position<=40
        GROUP BY role,capability,complexity,target,provider,model,effort ORDER BY role,model,effort""", (project,))
    return [dict(role=r, capability=c, complexity=d, target=t, provider=p, model=m, effort=e,
                 attempts=n, accepted=a, tokens_per_success=round(total/a) if a and known==n else None)
            for r,c,d,t,p,m,e,n,a,known,total in rows]


class History:
    def __init__(self, rows):
        self.groups = defaultdict(dict)
        for row in rows:
            key = tuple(row[k] for k in ("role","capability","complexity","target"))
            self.groups[key][row["provider"], row["model"], row["effort"]] = row

    def estimate(self, task, role, target, route, adaptive):
        default = effort_for(route, target)
        group = self.groups.get((role, task.capability, task.complexity, target))
        if not adaptive or not group:
            return default, 0, None
        # Keep strategic decisions at high effort. On routine work, consider
        # higher effort only after failures or demonstrated better results.
        key = (route.provider, route.model)
        base = group.get((*key, default), {})
        levels = [default]
        if target < 3:
            for level in route.efforts:
                if level == default:
                    continue
                if ((*key,level) in group or
                        (base.get("attempts",0) >= 3 and (
                            (level == "low" and target == 2) or
                            (level == EFFORTS[target] and base["accepted"] < base["attempts"])))):
                    levels.append(level)
        costs = [r["tokens_per_success"] for r in group.values()
                 if r["attempts"] >= 3 and r["tokens_per_success"]]
        def score(level):
            row = group.get((*key,level), {})
            n, a = row.get("attempts",0), row.get("accepted",0)
            # Four prior successes and one prior miss moderate small samples.
            quality = (a+4)/(n+5)
            cost = row.get("tokens_per_success")
            penalty = 0
            if n >= 3 and costs:
                # Unknown cost cannot win a tie by appearing free.
                penalty = min(.12, .04 * math.log2((cost or max(costs))/min(costs)))
            return quality - .8 - penalty
        level = max(levels,key=score)
        # Occasionally compare an under-sampled equivalent during ordinary
        # work. Never issue an extra call or buy a higher effort to explore.
        total = sum(r["attempts"] for r in group.values())
        if target < 3 and route.capacity == target and total % 6 == 0:
            for choice in levels:
                sample = group.get((*key,choice), {})
                if (choice in (default,"low") and sample.get("attempts",0) < 3
                        and sample.get("accepted",0) == sample.get("attempts",0)):
                    return choice, .25, dict(sample, comparison=True)
        row = group.get((*key,level))
        return level, round(score(level), 5), row
