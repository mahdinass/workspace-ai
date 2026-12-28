"""Dependency waves are scheduled exclusively by LangGraph."""
import hashlib
from pydantic import Field
from typing import TypedDict, Annotated
from graphlib import TopologicalSorter
from langgraph.graph import StateGraph, START, END
from langgraph.types import Send, interrupt
from .config import Strict, Slug, Text, Manifest
from .adapters import Request, Result
from .routing import Effort


# Stops for a goal that keeps working without getting closer.
SETBACKS=4
GOAL_ROUNDS=12
STALLED=4  # Reviews that may repeat an earlier verdict before a goal ends.


class Task(Strict):
    id: Slug
    role: Slug
    objective: Text
    needs: list[Slug] = []
    capability: Slug
    complexity: int = Field(default=1,ge=1,le=3)
    required_terms: list[Text] = []
    require_memory: bool = False
    require_evidence: bool = False
    require_verified_inputs: bool = False
    required_tools: list[Slug] = []
    context_chars: int = Field(default=1,ge=1)


class Candidate(Strict):
    provider: str
    model: str
    capabilities: list[Slug]
    tools: list[Slug] = []
    context_chars: int = Field(default=12000,ge=1)
    capacity: int
    efforts: list[Effort] = Field(default_factory=list, exclude_if=lambda x: not x)
    available: bool
    remaining: int | None = None


def select(task, candidates):
    eligible = [c for c in candidates if c.available and task.capability in c.capabilities
                and c.capacity >= task.complexity and (c.remaining is None or c.remaining > 0)]
    return min(eligible, key=lambda c: (c.capacity, c.provider, c.model), default=None)


def merge(a, b):
    return {**a, **b}


class State(TypedDict, total=False):
    manifest: dict
    run: str
    plan: list[dict]
    iteration: int
    outputs: Annotated[dict, merge]
    assessment: dict
    findings: dict
    status: str
    boundary: str
    selection: list[str]
    stalled: int
    priority: str
    setbacks: int


def build(checkpoint, ledger, planner, candidates, worker, reviewer, *, limits=None, router=select):
    from .governance import Governor
    from .config import Limits
    governor = Governor(ledger, limits or Limits())
    runtime=getattr(worker,"__self__",None)
    managed=hasattr(runtime,"prepare")
    continuous=bool(getattr(runtime,"continuous",False))
    goal=getattr(runtime,"goal",None)
    def rounds(s):
        """Each milestone has its own allowance of rounds."""
        return s["iteration"]-getattr(runtime,"base",0)
    def phase(number):
        if hasattr(runtime,"iteration"):
            runtime.iteration=number

    def plan(s):
        phase(s.get("iteration",0)+1)
        m = Manifest.model_validate(s["manifest"])
        if managed:
            # A revision may keep finished work that nobody disputed.
            runtime.prior={k:v for k,v in current(s).items() if v and v.get("validated")} if (
                goal and continuous and s.get("plan") and s.get("findings")) else {}
            runtime.carried={}
        tasks = [Task.model_validate(t) for t in planner(m, s.get("findings", {}))]
        deps = {t.id: t.needs for t in tasks}
        if not tasks or len(tasks) != len(deps) or any(set(t.needs)-deps.keys() for t in tasks):
            raise ValueError("Invalid task IDs or dependencies")
        list(TopologicalSorter(deps).static_order())
        iteration = s.get("iteration", 0)+1
        if not continuous and len(tasks) + len(s.get("outputs", {})) > m.execution.project_runs:
            return {"status": "blocked"}
        carried={f"{iteration}:{k}":v for k,v in runtime.carried.items()} if managed else {}
        return {"iteration": iteration, "plan": [t.model_dump() for t in tasks], "status": "planned", "outputs": carried}

    def approve(s):
        mode = Manifest.model_validate(s["manifest"]).execution.autonomy
        if not goal and mode in ("GUIDED", "MANUAL"):
            decision=interrupt({"stage": "plan", "tasks": s["plan"]})
            if continuous and decision=="challenge":
                return {"status":"replan","findings":{"plan":"Try a different decomposition."}}
            if continuous and isinstance(decision,dict) and decision.get("priority") in {t["id"] for t in s["plan"]}:
                return {"status":"running","priority":decision["priority"]}
            if decision is not True:
                return {"status": "cancelled"}
        return {"status": "running","priority":""}

    def current(s):
        return {t["id"]: s.get("outputs", {}).get(f"{s['iteration']}:{t['id']}") for t in s["plan"]}

    def ready_tasks(s,results):
        return [t for t in s["plan"] if not results[t["id"]] and all(
            results[k] and results[k]["status"]=="returned" and
            (not t.get("require_verified_inputs") or results[k].get("independent_hash_match"))
            for k in t["needs"])]

    def wave(s):
        results = current(s)
        if s.get("boundary"):
            completed=s["boundary"]
            if not results[completed] or results[completed]["status"]!="returned":
                return {"status":"blocked"}
            gate=dict(stage="step",completed=completed,
                      ready=[t["id"] for t in ready_tasks(s,results)])
            if interrupt(gate) is not True:
                return {"status":"cancelled"}
            if not managed or not runtime.step:
                raise PermissionError("Step authorization required")
        if all(v and v["status"]=="returned" for v in results.values()):
            return {"status":"review"}
        if not ready_tasks(s,results):
            broken=[k for k,v in results.items() if v and v["status"]!="returned"]
            if goal and continuous and broken and s.get("setbacks",0)<SETBACKS:
                # One failed assignment changes the plan. It does not end the goal.
                reasons={k:", ".join(results[k].get("errors",[])) or "stopped" for k in broken}
                runtime.log("goal_replan",dict(failed=reasons,setback=s.get("setbacks",0)+1))
                return {"status":"replan","setbacks":s.get("setbacks",0)+1,"findings":{
                    "failed_assignments":"; ".join(f"{k} ({v})" for k,v in reasons.items())+
                    ". Use a different and smaller decomposition or method."}}
            if hasattr(runtime,"log"):
                runtime.log("dependency_block",dict(category="dependency",blocked={
                    t["id"]:t["needs"] for t in s["plan"] if not results[t["id"]]},
                    failed=[k for k,v in results.items() if v and v["status"]!="returned"]))
            return {"status":"blocked"}
        if not s.get("boundary") and Manifest.model_validate(s["manifest"]).execution.autonomy == "MANUAL":
            if interrupt({"stage": "wave", "completed": [k for k,v in results.items() if v]}) is not True:
                return {"status": "cancelled"}
        if managed:
            if runtime.resume_gate and runtime.resume_gate.get("stage")=="budget":
                gate={k:v for k,v in runtime.resume_gate.items() if k!="ticket"}
                runtime.resume_gate=None
                if interrupt(gate) is not True:
                    return {"status":"cancelled"}
            maximum=min(governor.limits.concurrency,runtime.m.execution.concurrency)
            ready=ready_tasks(s,results)
            if continuous and s.get("priority"):
                runtime.strategy=dict(runtime.strategy,priority=s["priority"])
            selected,reason=runtime.prepare(ready,maximum)
            if not selected:
                interrupt(dict(stage="budget",reason=reason,ready=[t["id"] for t in ready]))
                raise BlockingIOError(reason)
            return {"status":"running","boundary":"","selection":selected}
        return {"status": "running"}

    def dispatch(s):
        if s["status"] != "running":
            return {"review":"verify","replan":"plan"}.get(s["status"],END)
        results = current(s)
        ready = ready_tasks(s,results)
        if managed:
            ready=[t for t in ready if t["id"] in s["selection"]]
        maximum = min(governor.limits.concurrency, Manifest.model_validate(s["manifest"]).execution.concurrency)
        jobs = []
        for t in ready[:maximum]:
            job = dict(task=t, run=s["run"], manifest=s["manifest"], iteration=s["iteration"],
                       inputs={k: results[k] for k in t["needs"]})
            # Single-step releases have their own exact, checkpoint-bound payload.
            if managed and not runtime.step and t["id"] in runtime.wave_routes:
                job["route"] = runtime.wave_routes[t["id"]]
            jobs.append(Send("work", job))
        return jobs

    def work(job):
        phase(job["iteration"])
        task = Task.model_validate(job["task"])
        m = Manifest.model_validate(job["manifest"])
        if managed and runtime.step and task.id!=runtime.step["task"]:
            raise PermissionError
        choices = candidates()
        if managed and job.get("route"):
            choices = [c for c in choices if (c.provider,c.model)==tuple(job["route"])]
        route = router(task, choices)
        key = f"{job['iteration']}:{task.id}"
        # An owner-continued goal never reuses the claim of an interrupted attempt.
        epoch = getattr(runtime,"epoch",0)
        op = hashlib.sha256((f"{m.project.id}/{job['run']}/{key}"+(f"/{epoch}" if epoch else "")).encode()).hexdigest()
        blocked = {"outputs": {key: {"status": "blocked", "operation": op}}}
        if not route:
            return blocked
        req = Request(project=m.project.id, task=task.id, run=job["run"],
                      provider=route.provider, model=route.model)
        try:
            if managed:
                runtime.job.op=op
                runtime.job.claimed=False
                runtime.job.upgrade=None
                req,raw=runtime.leased(governor,req,task,lambda request:worker(request,task,job["inputs"]))
                result=Result.model_validate(raw)
                if not runtime.job.claimed:
                    return blocked
            else:
                with governor.slot(req.provider,waits_for_quota=continuous):
                    if not ledger.claim(op, req.project, req.run):
                        return blocked
                    result = Result.model_validate(worker(req, task, job["inputs"]))
        except BlockingIOError:
            if managed and getattr(runtime.job,"op",None)==op and runtime.job.claimed:
                ledger.finish(op,"failed","Stopped before another dispatch")
            return blocked
        except Exception as exc:
            # This worker stopped. An uncertain external call has its own claim.
            if managed and getattr(runtime.job,"op",None)==op and runtime.job.claimed:
                ledger.finish(op,"failed",type(exc).__name__)
            raise
        # The controller binds effort separately on each validated attempt.
        if managed and runtime.job.upgrade:
            req=req.model_copy(update={"model":runtime.job.upgrade})
        if (result.request.model_copy(update={"effort": None}) if managed else result.request) != req:
            raise ValueError("Mismatched task")
        governor.record(op, m, task, result)
        ledger.finish(op, "completed" if result.status == "returned" else "failed", key)
        change={"outputs": {key: result.model_dump(exclude={"session"})}}
        if managed and runtime.step:
            change["boundary"]=task.id
        return change

    def verify(s):
        phase(s["iteration"])
        m = Manifest.model_validate(s["manifest"])
        return {"assessment":reviewer(m.objectives,current(s))}

    def review(s):
        m = Manifest.model_validate(s["manifest"])
        findings = dict(s["assessment"])
        if goal:
            criteria=runtime.brief.objectives.acceptance_criteria
            if (continuous and all(findings.get(c)=="supported" for c in criteria) and runtime.fresh_guidance()
                    and rounds(s)<GOAL_ROUNDS):
                return {"status":"replan","stalled":0,"findings":{"guidance":"The owner added guidance during review. Follow user_updates."}}
            if all(findings.get(c)=="supported" for c in criteria):
                runtime.recheck(current(s))
                if continuous and runtime.advance(current(s),s["iteration"]):
                    # This milestone passed its own independent review. The goal goes on with the next one.
                    return {"status":"replan","stalled":0,"setbacks":0,"findings":{}}
                return {"status":"answered","findings":findings}
            if getattr(runtime,"review_unusable",False):
                # Several reviewers gave no usable reply. Redoing finished work would not change that.
                return {"status":"unverified","findings":findings}
            stalled=s.get("stalled",0)+1 if findings==s.get("findings") else 0
            if stalled>=(STALLED if continuous else 2) or rounds(s)>=GOAL_ROUNDS or (not continuous and s["iteration"]>=min(m.execution.iterations,governor.limits.iterations)):
                return {"status":"unverified","findings":findings}
            return {"status":"replan","findings":findings,"stalled":stalled}
        criteria = m.objectives.acceptance_criteria
        human = [c for c in criteria if findings.get(c) == "human"]
        if human:
            decisions = interrupt({"stage":"judgment","criteria":human})
            for c in human:
                findings[c]="passed" if isinstance(decisions,dict) and decisions.get(c) is True else "unverified"
            if "unverified" in findings.values():
                return {"status":"unverified","findings":findings}
        passed = all(findings.get(c) == "passed" for c in criteria)
        if passed:
            status = "human"
        elif not continuous and (findings == s.get("findings") or s["iteration"] >= min(
                m.execution.iterations, m.execution.retries+1, m.execution.task_runs,
                governor.limits.iterations, governor.limits.retries+1, governor.limits.task_runs)):
            status = "unverified"
        else:
            status = "replan"
        stalled=s.get("stalled",0)+1 if findings==s.get("findings") else 0
        if continuous and status=="replan" and stalled>=2:
            if interrupt(dict(stage="stalled",findings=findings,
                              reason="Three reviews returned the same findings. Approve a new approach or reject to stop.")) is not True:
                status="unverified"
            stalled=0
        return {"status": status, "findings": findings,"stalled":stalled}

    def final(s):
        accepted = interrupt({"stage":"accept", "findings":s["findings"]})
        if continuous and accepted=="challenge":
            return {"status":"replan","findings":{k:"challenge" for k in s["findings"]}}
        if accepted is True:
            if hasattr(runtime,"recheck"):
                runtime.recheck(current(s))
            if len(current(s))==1:
                m=Manifest.model_validate(s["manifest"])
                key=next(iter(current(s)))
                op=hashlib.sha256(f"{m.project.id}/{s['run']}/{s['iteration']}:{key}".encode()).hexdigest()
                governor.assess(op,True)
        return {"status":"accepted" if accepted is True else "unverified"}

    graph = StateGraph(State)
    for node in (plan, approve, wave, work, verify, review, final):
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", lambda s: END if s["status"] == "blocked" else "approve")
    graph.add_conditional_edges("approve", lambda s: {"running":"wave","replan":"plan"}.get(s["status"],END))
    graph.add_conditional_edges("wave", dispatch)
    graph.add_edge("work", "wave")
    graph.add_edge("verify", "review")
    graph.add_conditional_edges("review", lambda s: {"human":"final","replan":"plan"}.get(s["status"], END))
    graph.add_conditional_edges("final",lambda s:"plan" if s["status"]=="replan" else END)
    return graph.compile(checkpointer=checkpoint)
