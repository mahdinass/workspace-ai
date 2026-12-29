"""Deterministic routing policy. Model and effort eligibility belong to the host."""
import re
from typing import Literal


Effort = Literal["light", "low", "medium", "high", "extra", "xhigh", "extra_high"]
EFFORTS = ("low", "medium", "high")
LEVELS = ("light","low","medium","high","extra","xhigh","extra_high")


def strength(level):
    return {None:0,"light":1,"low":1,"medium":2,"high":3,"extra":4,"xhigh":4,"extra_high":4,"max":5}[level]
STRATEGIC = re.compile(
    r"\b(architect(?:ure|ural)?|redesign|strateg(?:y|ic)|trade[- ]?offs?|"
    r"root cause|resolve conflicts?|prove correctness)\b", re.I)


def suggested_capacity(model):
    """Editable suggestions for new authorizations, never a source of permissions."""
    words = set(re.split(r"[^a-z0-9]+", model.lower()))
    if words & {"haiku", "mini", "nano", "flash", "lite", "luna"}:
        return 1
    if words & {"opus", "astra", "neon", "pro"}:
        return 3
    return 2


def catalog_efforts(entries):
    result = {}
    for item in entries:
        if not item.get("hidden") and item.get("model"):
            supported = {x.get("reasoningEffort") for x in item.get("supportedReasoningEfforts") or []
                         if isinstance(x, dict)}
            result[item["model"]] = [level for level in LEVELS if level in supported and level!="extra"]
    return result


def demand(task, role, iteration=1):
    """Return a target tier and explanation. Declared complexity is a hard floor."""
    if role == "planner":
        return 3, "Strategic planning"
    if role in ("reviewer", "synthesis") and iteration > 1:
        return 3, "Reassessment after a disputed result"
    if task.complexity == 3:
        return 3, "High task complexity"
    if STRATEGIC.search(task.objective):
        return 3, "Design or reasoning task"
    if role in ("synthesis", "correction") or len(task.needs) >= 2:
        return 2, "Integration or correction"
    if task.complexity == 2:
        return 2, "Intermediate task complexity"
    return 1, "Routine independent check" if role == "reviewer" else "Focused assignment"


def planning_options(routes):
    """Keep duplicate models and provider identifiers out of the planning prompt."""
    options = []
    for route in routes:
        item = route.model_dump(include={"capacity", "tools", "capabilities", "context_chars"})
        if item not in options:
            options.append(item)
    return options


def effort_for(route, target, correction=False):
    """Use only reviewed levels. A bounded validation repair can raise effort."""
    if not route.efforts:
        return None
    desired = min(3, target + int(correction))
    return min(route.efforts, key=lambda e: (abs(strength(e)-desired),strength(e)))


def fixed_effort(model):
    suffix=model.rsplit("-",1)[-1]
    return suffix if model.startswith("gemini-") and suffix in (*EFFORTS,"xhigh","max") else None


def repair_upgrade(current, effort, candidates, choose, *, cross=False):
    """Only a worker with transferable slots can select another provider."""
    prior=strength(fixed_effort(current.model) or effort)
    groups={}
    for candidate in candidates:
        if ((not cross and candidate.provider!=current.provider) or "implementation" not in candidate.tools
                or candidate.context_chars<current.context_chars or candidate.capacity<current.capacity):
            continue
        fixed=fixed_effort(candidate.model)
        best=fixed or max(candidate.efforts,key=strength,default=None)
        level=strength(best)
        stronger=candidate.capacity>current.capacity
        if level<prior or (not stronger and level==prior):
            continue
        # Prefer a stronger high-reasoning model. Break ties with the adaptive router.
        rank=(stronger and level>=3,stronger and level>prior,stronger,level>=3,candidate.capacity,level)
        groups.setdefault(rank,[]).append(candidate)
    for rank in sorted(groups,reverse=True):
        selected=choose(groups[rank])
        if selected:
            return selected,None if fixed_effort(selected.model) else max(selected.efforts,key=strength,default=None)
    return None


def operating_tier(capacity,target,row,group):
    # Operating cost for focused work never changes the reviewed capability ceiling.
    if target!=1 or capacity==3 or not row or row["attempts"]<5:
        return capacity
    if row["accepted"]*5<row["attempts"]*4:
        return 2
    costs=[r["tokens_per_success"] for r in group.values() if r["attempts"]>=5
           and r["accepted"]*5>=r["attempts"]*4 and r["tokens_per_success"]]
    cost=row.get("tokens_per_success")
    if cost and costs and len(costs)>1:
        return 1 if cost<=min(costs)*1.15 else 2
    return capacity


def wave_limit(maximum,ready,free,floor,mode):
    if mode=="conserve":
        return 1
    # Reserve the host floor, then allow one extra simultaneous call per free GiB.
    return max(1,min(maximum,ready,1+max(0,free-floor)//1024))


def newest(model):
    """Equal in every measured respect, the later release of a family goes first."""
    import re
    version=[-int(n) for n in re.findall(r"\d+",model)][:3]
    return tuple(version+[0]*(3-len(version)))


def select(task, role, target, choices, settings, preference, used, allowance, history=None, forecasts=None, planned=None, comparisons=()):
    key = role if role in ("coordinator", "planner", "research", "synthesis", "reviewer") else "worker"
    selected = settings["roles"].get(key)
    mode = settings["mode"]
    if mode == "manual":
        choices = [c for c in choices if selected == [c.provider, c.model]]

    def rank(c):
        learned = all(preference.get(k) == v for k, v in dict(
            category=task.capability, complexity=task.complexity, role=task.role,
            provider=c.provider, model=c.model).items())
        remaining = allowance.get(c.provider)
        desired = EFFORTS[target - 1]
        # Antigravity also publishes fixed-effort IDs. Keep the exact reviewed
        # model instead of inventing a base ID or overriding its native effort.
        variant = fixed_effort(c.model) if c.provider=="agy" else None
        exceptional=mode=="adaptive" and target==3 and (settings.get("strategy",{}).get("mode")=="thorough"
                    or task.complexity==3 and (task.require_verified_inputs or len(task.needs)>=3))
        mismatch = abs((*EFFORTS,"xhigh","max").index(variant)+1-target) if variant else 0
        if exceptional and c.provider=="agy":
            mismatch=0 if variant=="xhigh" else 1+mismatch
        effort,performance,row = history.estimate(task, role, target, c, mode=="adaptive") if history else (None,0,None)
        tier=c.capacity
        if mode=="adaptive" and history and row and not row.get("comparison"):
            tier=operating_tier(c.capacity,target,row,history.groups.get((role,task.capability,task.complexity,target),{}))
        if mode=="adaptive" and any(x["confirmed"] and
                (x["role"],x["capability"],x["complexity"],x["target"],x["provider"],x["model"],x["effort"])==
                (role,task.capability,task.complexity,target,c.provider,c.model,effort) for x in comparisons):
            performance+=.02
        trend=(forecasts or {}).get(c.provider) or {}
        reserve=15 if settings.get("strategy",{}).get("mode")=="conserve" else 5
        scarce=trend.get("pressure",False) or remaining is not None and remaining<=reserve
        load=(planned or {}).get(c.provider,0)
        return (
            # Preserve hard thinking on a capable tier even during a quota wait.
            mode == "adaptive" and target == 3 and c.capacity < 3,
            remaining == 0,
            mode == "preferred" and selected is not None and selected != [c.provider, c.model],
            c.capacity < target,
            target == 1 and c.capacity == 3,
            role == "reviewer" and c.provider in used,
            mode=="adaptive" and target<3 and c.capacity>=target and scarce,
            load if mode=="adaptive" and target==1 and c.capacity<3 else 0,
            abs(tier - target),
            mismatch,
            load if mode=="adaptive" else 0,
            -performance,
            desired not in c.efforts,
            not learned,
            -(remaining or 0),
            -(c.remaining or 0),
            c.context_chars - task.context_chars,
            c.provider, newest(c.model), c.model,
        )

    return min(choices, key=rank, default=None)
