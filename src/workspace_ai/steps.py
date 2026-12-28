"""Operator-only, one-checkpoint task releases in the existing operations ledger."""
import hashlib
import json
import time
import uuid

from langgraph.checkpoint.sqlite import SqliteSaver
from .config import Manifest
from .graph import Task
from .tools import lease


def encode(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS step_grants(
        id TEXT PRIMARY KEY, run TEXT, checkpoint TEXT, body TEXT, status TEXT, used INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS quota_observations(
        provider TEXT, observed REAL, remaining REAL, resets REAL, threshold REAL)""")


def event(db,rid,name,data):
    db.execute("INSERT INTO journal(run,event,payload,ts) VALUES(?,?,?,?)",
               (rid,name,encode(data),time.time()))


def quota(db,provider,heavy):
    row=db.execute("""SELECT observed,remaining,resets,threshold FROM quota_observations
        WHERE provider=? ORDER BY rowid DESC LIMIT 1""",(provider,)).fetchone()
    if not row:
        return dict(source="unknown",hold=False)
    observed,left,resets,threshold=row
    now=time.time()
    stale=now>=resets or now<observed or now-observed>900
    return dict(source="owner",remaining_percent=left,observed=observed,reset=resets,
                threshold=threshold,refresh_required=stale,
                hold=left<=0 or heavy and (stale or left<=threshold))


def observe(store,provider,remaining,resets,threshold=10):
    now=time.time()
    if (provider not in ("claude","codex","agy") or not 0<=remaining<=100 or
        not 0<=threshold<=100 or not now<resets<=now+18060):
        raise ValueError("Require a current five-hour window and percentages")
    with store.ledger.transaction() as db:
        db.execute("INSERT INTO quota_observations VALUES(?,?,?,?,?)",
                   (provider,now,remaining,resets,threshold))
        return quota(db,provider,True)


def predispatch(store,cp,record,rid,m):
    """Only a single scheduled work node with a proven zero-effect, closed predecessor."""
    state=record.checkpoint["channel_values"]
    jobs=state.get("__pregel_tasks",[])
    if (len(jobs)!=1 or jobs[0].node!="work" or not record.parent_config or
            [k for _,k,_ in record.pending_writes]!=["__error__"]):
        raise PermissionError("No isolated pre-dispatch failure")
    with store.ledger.transaction() as db:
        row=db.execute("SELECT body,status,used FROM step_grants WHERE run=? AND status!='issued' ORDER BY rowid DESC LIMIT 1",
                       (rid,)).fetchone()
        if not row or row[1:]!=("closed",0):
            raise PermissionError("Prior release uncertain or spent")
        prior=json.loads(row[0])
        marker=db.execute("SELECT max(seq) FROM journal WHERE run=? AND event='step_started' "
                          "AND json_extract(payload,'$.id')=?",(rid,prior["id"])).fetchone()[0]
        if not marker or db.execute("SELECT 1 FROM journal WHERE run=? AND seq>? AND event IN "
                "('step_charge','dispatch','authorization','transport','tool','retained','result','step_rejected')",
                (rid,marker)).fetchone():
            raise PermissionError("External effects cannot be excluded")
        key=str(state["iteration"])+":"+prior["task"]
        op=hashlib.sha256(f"{m.project.id}/{rid}/{key}".encode()).hexdigest()
        if db.execute("SELECT 1 FROM operations WHERE id=? OR (project=? AND status='pending')",
                      (op,m.project.id)).fetchone():
            raise PermissionError("Existing operation")
    parent=cp.get_tuple(record.parent_config)
    origin=cp.get_tuple(parent.parent_config) if parent and parent.parent_config else None
    if not origin or origin.checkpoint["id"]!=prior["checkpoint"] or prior["gate"]=="predispatch":
        raise PermissionError("Not an immediate child of the released checkpoint")
    original=origin.checkpoint["channel_values"]
    if (digest(original)!=prior["state_hash"] or state.get("selection")!=[prior["task"]] or
            any(state.get(k)!=original.get(k) for k in ("plan","manifest","run","iteration","outputs")) or
            Manifest.model_validate(state["manifest"])!=m):
        raise PermissionError("Original binding changed")
    task=next(t for t in state["plan"] if t["id"]==prior["task"])
    inputs={k:state["outputs"][str(state["iteration"])+":"+k] for k in task["needs"]}
    expected=dict(task=task,run=rid,manifest=state["manifest"],iteration=state["iteration"],inputs=inputs)
    if jobs[0].arg!=expected:
        raise PermissionError("Scheduled payload changed")
    # Only normalize the Send for hashing. LangGraph retains and executes the original.
    binding={**state,"__pregel_tasks":[dict(node="work",arg=jobs[0].arg)]}
    return m,record.checkpoint["id"],binding,dict(stage="predispatch",ticket=prior["id"],task=prior["task"])


def receipt(cp,rid,gate,checks):
    record=cp.get_tuple({"configurable":{"thread_id":rid}})
    if not record:
        raise PermissionError("Missing checkpoint")
    return dict(checkpoint=record.checkpoint["id"],state=digest(record.checkpoint["channel_values"]),
                gate=digest(gate),checks=digest(checks))


def latest_receipt(db,rid):
    saved=db.execute("SELECT payload FROM journal WHERE run=? AND event='checkpoint' ORDER BY seq DESC LIMIT 1",
                     (rid,)).fetchone()
    return json.loads(saved[0]) if saved else {}


def validate_resume(store,cp,rid,m,gate,checks):
    """Compare the durable graph interrupt with the ticket under the project lease."""
    record=cp.get_tuple({"configurable":{"thread_id":rid}})
    if not record or not gate or gate.get("stage") not in ("plan","wave","budget","judgment","accept","stalled"):
        raise PermissionError("Explicit waiting checkpoint required after interruption")
    state=record.checkpoint["channel_values"]
    interrupts=[x[0].value for _,key,x in record.pending_writes if key=="__interrupt__"]
    if (interrupts!=[{k:v for k,v in gate.items() if k!="ticket"}] or
            state["run"]!=rid or Manifest.model_validate(state["manifest"])!=m):
        raise PermissionError("Checkpoint identity mismatch")
    with store.ledger.transaction() as db:
        if latest_receipt(db,rid)!=receipt(cp,rid,gate,checks):
            raise PermissionError("Checkpoint or verification policy changed")
        if db.execute("SELECT 1 FROM operations WHERE project=? AND status='pending'",(m.project.id,)).fetchone():
            raise PermissionError("Uncertain operations")
        if db.execute("SELECT 1 FROM step_grants WHERE run=? AND (used>0 OR status IN ('issued','running'))",(rid,)).fetchone():
            raise PermissionError("Operator release required")


def validate_goal(store,cp,rid,m):
    """An interrupted goal continues only from its own saved state. True when one exists."""
    with store.ledger.transaction() as db:
        if (not db.execute("SELECT 1 FROM journal WHERE run=? AND event='goal'",(rid,)).fetchone()
                or db.execute("SELECT 1 FROM step_grants WHERE run=?",(rid,)).fetchone()
                or db.execute("SELECT 1 FROM operations WHERE project=? AND run!=? AND status='pending'",(m.project.id,rid)).fetchone()):
            raise PermissionError("Not a continuable goal")
    record=cp.get_tuple({"configurable":{"thread_id":rid}})
    if not record:
        return False
    state=record.checkpoint["channel_values"]
    if "run" not in state:
        # Interrupted before the first step was saved.
        return True
    if state["run"]!=rid or Manifest.model_validate(state["manifest"])!=m:
        raise PermissionError("Checkpoint identity mismatch")
    return True


def snapshot(store,rid,cp):
    m,status,gate=store.run(rid)
    record=cp.get_tuple({"configurable":{"thread_id":rid}})
    if record and status=="blocked":
        return predispatch(store,cp,record,rid,m)
    if not record or status!="waiting" or gate.get("stage") not in ("plan","wave","step","budget"):
        raise PermissionError("No stable worker checkpoint")
    state=record.checkpoint["channel_values"]
    interrupts=[x[0].value for _,key,x in record.pending_writes if key=="__interrupt__"]
    if (interrupts!=[{k:v for k,v in gate.items() if k!="ticket"}] or
            state["run"]!=rid or Manifest.model_validate(state["manifest"])!=m):
        raise PermissionError("Checkpoint identity mismatch")
    with store.ledger.transaction() as db:
        plan=db.execute("SELECT payload FROM journal WHERE run=? AND event='plan' ORDER BY seq DESC LIMIT 1",
                        (rid,)).fetchone()
        if not plan or json.loads(plan[0])!=state["plan"]:
            raise PermissionError("Plan integrity")
        if db.execute("SELECT 1 FROM journal WHERE run=? AND event='step_rejected'",(rid,)).fetchone():
            raise PermissionError("Prior deliverable rejected")
        if db.execute("SELECT 1 FROM operations WHERE project=? AND status='pending'",(m.project.id,)).fetchone():
            raise PermissionError("Reconcile uncertain effects first")
    return m,record.checkpoint["id"],state,gate


def verify(ctl,cp,rid,checkpoint,task_id):
    m,cid,state,gate=snapshot(ctl.store,rid,cp)
    policy=ctl.policy
    if gate["stage"]!="predispatch":
        current=receipt(cp,rid,gate,policy.checks(m))
        with ctl.store.ledger.transaction() as db:
            if latest_receipt(db,rid)!=current:
                raise PermissionError("Unbound checkpoint or changed checks")
    routes=getattr(policy,"released",())
    if m.execution.autonomy=="MANUAL":
        routes=getattr(policy,"confirmed_routes",routes)
    if (cid!=checkpoint or not getattr(policy,"profile_hash",None)
            or not routes or not policy.candidates(m)):
        raise PermissionError("Fresh hash-bound operator authorization required")
    outputs=state.get("outputs",{})
    if gate["stage"]=="predispatch" and gate["task"]!=task_id:
        raise PermissionError("Changed task")
    if gate["stage"]=="step":
        key=str(state["iteration"])+":"+gate["completed"]
        if state.get("boundary")!=gate["completed"] or not outputs.get(key,{}).get("validated"):
            raise PermissionError("Incomplete step checkpoint")
    task=next((Task.model_validate(x) for x in state["plan"] if x["id"]==task_id),None)
    prefix=str(state["iteration"])+":"
    if not task or prefix+task_id in outputs or any(
            not outputs.get(prefix+k,{}).get("validated") or outputs[prefix+k]["status"]!="returned" or
            task.require_verified_inputs and not outputs[prefix+k].get("independent_hash_match") for k in task.needs):
        raise PermissionError("Not a ready task")
    if gate["stage"]=="plan" and m.execution.autonomy=="MANUAL":
        raise PermissionError("First approve the manual plan to reach its wave gate")
    eligible=[c.model_dump() for c in policy.candidates(m) if (c.provider,c.model) in routes]
    if not eligible:
        raise PermissionError
    return dict(project=m.project.id,run=rid,checkpoint=cid,state_hash=digest(state),
                manifest=policy.profile_hash,profile=digest(m.model_dump()),task=task_id,
                permissions=m.permissions.model_dump(),scopes=sorted(policy.scopes(m)),routes=eligible,
                origins=sorted(policy.origins),resources=digest([policy.data_sources,
                {k:v.model_dump() for k,v in policy.shared.items()},policy.checks(m)]),
                host=policy.limits.model_dump(),original=m.execution.model_dump(),
                gate=gate["stage"],ticket=gate["ticket"],iteration=state["iteration"])


def issue(ctl,rid,checkpoint,task_id,*,expires,extra=1,retries=0,criteria=()):
    """Host API only. No project, HTTP or model supplied grants."""
    m=ctl.store.run(rid)[0]
    if (type(extra)!=int or type(retries)!=int or not 0<=retries<extra or
            extra>min(m.execution.task_runs,ctl.policy.limits.task_runs) or
            retries>min(m.execution.retries,ctl.policy.limits.retries) or
            not time.time()<expires<=getattr(ctl.policy,"expires",0) or
            any(c not in m.objectives.acceptance_criteria for c in criteria)):
        raise PermissionError("Invalid release bounds")
    with ctl.lock,lease(ctl.store.home/(m.project.id+".run.lock")),SqliteSaver.from_conn_string(
            str(ctl.store.home/"databases/graph.sqlite")) as cp:
        spec=verify(ctl,cp,rid,checkpoint,task_id)
        key=uuid.uuid4().hex
        spec.update(id=key,expires=expires,extra=extra,retries=retries,criteria=list(criteria))
        if spec["gate"]=="predispatch":
            with ctl.store.ledger.transaction() as db:
                old=json.loads(db.execute("SELECT body FROM step_grants WHERE id=?",(spec["ticket"],)).fetchone()[0])
                for k in ("project","run","manifest","profile","task","permissions","scopes","routes",
                          "origins","resources","host","original","criteria","extra","retries"):
                    if old[k]!=spec[k]:
                        raise PermissionError("Replacement cannot alter scope")
        if not time.time()<expires:
            raise PermissionError("Release expired")
        with ctl.store.ledger.transaction() as db:
            if db.execute("""SELECT 1 FROM step_grants WHERE run=? AND checkpoint=?
                    AND (used>0 OR status IN ('issued','running'))""",(rid,checkpoint)).fetchone():
                raise PermissionError("Prior grant must be reconciled or revoked")
            db.execute("INSERT INTO step_grants VALUES(?,?,?,?,?,0)",(key,rid,checkpoint,encode(spec),"issued"))
            event(db,rid,"step_issued",{k:v for k,v in spec.items() if k!="ticket"})
        ctl.steps[key]=encode(spec)
        return key


def check(db,spec,status):
    row=db.execute("SELECT body,status,used FROM step_grants WHERE id=?",(spec["id"],)).fetchone()
    if (not row or row[0]!=encode(spec) or row[1]!=status or time.time()>=spec["expires"]
            or row[2]>=spec["extra"]):
        raise PermissionError("Expired, spent, revoked or mismatched release")
    return row[2]


def start(ctl,key):
    with ctl.lock:
        if key not in ctl.steps:
            raise PermissionError("No local operator release")
        spec=json.loads(ctl.steps[key])
        rid=spec["run"]
        if rid in ctl.active:
            raise BlockingIOError
        with ctl.store.ledger.transaction() as db:
            check(db,spec,"issued")
        return ctl.spawn(rid,True,step=spec)


def activate(ctl,cp,spec):
    rid=spec["run"]
    actual=verify(ctl,cp,rid,spec["checkpoint"],spec["task"])
    if any(spec[k]!=v for k,v in actual.items()) or ctl.steps.get(spec["id"])!=encode(spec):
        raise PermissionError("Release binding changed")
    with ctl.store.ledger.transaction() as db:
        check(db,spec,"issued")
        db.execute("UPDATE step_grants SET status='running' WHERE id=?",(spec["id"],))
        event(db,rid,"step_started",dict(id=spec["id"],task=spec["task"]))


def close(store,key,status="closed"):
    with store.ledger.transaction() as db:
        row=db.execute("SELECT run,status,used FROM step_grants WHERE id=?",(key,)).fetchone()
        if not row or row[1] not in ("issued","running"):
            return
        db.execute("UPDATE step_grants SET status=? WHERE id=?",(status,key))
        event(db,row[0],"step_"+status,dict(id=key,used=row[2],active_remaining=0))


def revoke(ctl,key):
    with ctl.lock:
        close(ctl.store,key,"revoked")
        for stop in ctl.active.values():
            if getattr(stop,"step_key",None)==key:
                stop.change("cancel")


def recover(ctl,rid):
    """Operator recovery after a process exit. Never invoke a node or infer success."""
    m,status,_=ctl.store.run(rid)
    with ctl.lock,lease(ctl.store.home/(m.project.id+".run.lock")),SqliteSaver.from_conn_string(
            str(ctl.store.home/"databases/graph.sqlite")) as cp:
        if rid in ctl.active or status not in ("running","paused","waiting") or ctl.store.run(rid)[:2]!=(m,status):
            raise PermissionError
        record=cp.get_tuple({"configurable":{"thread_id":rid}})
        with ctl.store.ledger.transaction() as db:
            row=db.execute("SELECT id,body,used FROM step_grants WHERE run=? AND status IN ('issued','running')",
                           (rid,)).fetchone()
            if not row:
                raise PermissionError("No interrupted release")
            key,body,used=row
            spec=json.loads(body)
            pending=db.execute("SELECT 1 FROM operations WHERE project=? AND status='pending'",(m.project.id,)).fetchone()
            state=record.checkpoint["channel_values"] if record else {}
            gates=[x[0].value for _,k,x in record.pending_writes if k=="__interrupt__"] if record else []
            saved=latest_receipt(db,rid)
            safe=(not pending and len(gates)==1 and state["run"]==rid and Manifest.model_validate(state["manifest"])==m
                  and saved.get("checkpoint")==record.checkpoint["id"] and saved.get("state")==digest(state)
                  and saved.get("checks")==digest(ctl.policy.checks(m)))
            if used:
                output=state.get("outputs",{}).get(str(spec["iteration"])+":"+spec["task"],{})
                safe=safe and gates[0].get("stage")=="step" and gates[0].get("completed")==spec["task"] and (
                    state.get("boundary")==spec["task"] and output.get("validated") and output.get("status")=="returned")
            else:
                safe=safe and record.checkpoint["id"]==spec["checkpoint"] and digest(state)==spec["state_hash"]
            outcome="waiting" if safe else "blocked"
            gate=dict(gates[0],ticket=uuid.uuid4().hex) if safe else None
            if safe:
                event(db,rid,"checkpoint",dict(saved,gate=digest(gate)))
            db.execute("UPDATE runs SET status=?,stage=? WHERE id=?",(outcome,encode(gate),rid))
            db.execute("UPDATE step_grants SET status='recovered' WHERE id=?",(key,))
            event(db,rid,"step_recovery",dict(id=key,used=used,status=outcome,needs_reconciliation=not safe))
            return outcome


def running(db,spec):
    row=db.execute("SELECT body,status FROM step_grants WHERE id=?",(spec["id"],)).fetchone()
    return bool(row and row[0]==encode(spec) and row[1]=="running" and time.time()<spec["expires"])


def consume(db,spec,rid,task,provider,model):
    used=check(db,spec,"running")
    if (spec["run"]!=rid or spec["task"]!=task or
            not any((x["provider"],x["model"])==(provider,model) for x in spec["routes"])):
        raise PermissionError("Out of scope")
    db.execute("UPDATE step_grants SET used=used+1 WHERE id=?",(spec["id"],))
    event(db,rid,"step_charge",dict(id=spec["id"],task=task,provider=provider,model=model,
                                used=used+1,remaining=spec["extra"]-used-1))


if __name__=="__main__":
    import argparse
    from datetime import datetime
    from .control import Store
    parser=argparse.ArgumentParser(description="Record a five-hour subscription reading from the owner")
    parser.add_argument("provider")
    parser.add_argument("remaining",type=float)
    parser.add_argument("reset",type=datetime.fromisoformat,help="ISO timestamp with timezone")
    parser.add_argument("--threshold",type=float,default=10)
    args=parser.parse_args()
    if not args.reset.tzinfo:
        parser.error("Include a timezone offset")
    print(observe(Store(),args.provider,args.remaining,args.reset.timestamp(),args.threshold))
