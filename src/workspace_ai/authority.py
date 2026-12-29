"""Host-only approvals with session-bounded execution authority."""
import hashlib
import time
from typing import Literal
from pydantic import Field, model_validator
from .config import Strict, Limits, Manifest, Slug, checked_path
from .providers import STATE, ROOT, inspect_provider
from .control import Store, Controller, OperatorPolicy, Candidate


class Resource(Strict):
    path: str
    sha256: str = Field(pattern="^[0-9a-f]{64}$")


class Grant(Strict):
    evidence_minutes: int = Field(default=60,ge=1,le=43200)
    correction_only: bool=False
    remember_access: bool=Field(default=False,exclude_if=lambda value:not value)
    until_revoked: bool=Field(default=False,exclude_if=lambda value:not value)
    browser_pages: list[str]=Field(default_factory=list,exclude_if=lambda value:not value)
    browser_interaction: bool=Field(default=False,exclude_if=lambda value:not value)
    desktop_app: str=Field(default="",exclude_if=lambda value:not value)
    desktop_status: bool=Field(default=False,exclude_if=lambda value:not value)
    open_web: bool=Field(default=False,exclude_if=lambda value:not value)
    recall_answers: bool=Field(default=False,exclude_if=lambda value:not value)
    # None means the owner was never asked, so an older approval is shown again. It never means yes.
    project_files: bool|None=Field(default=None,exclude_if=lambda value:value is None)
    experiments: bool|None=Field(default=None,exclude_if=lambda value:value is None)
    # The orchestrator answers file-change and package questions of goals under this approval.
    auto: bool|None=Field(default=None,exclude_if=lambda value:value is None)
    # Agents install and use plugins and packages themselves. scan.py checks each download instead of the owner.
    full: bool=Field(default=False,exclude_if=lambda value:not value)
    shared: dict[Slug,Resource]={}
    project: Slug
    manifest_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    minutes: int = Field(ge=1,le=10080)
    scopes: list[Literal["global","domain","project","task","learning"]]=[]
    routes: list[Candidate]=[]
    checks: dict[str,dict[str,str]]={}
    origins: list[str]=[]
    data_sources: dict[Slug,str]={}
    limits: Limits=Limits()
    # Preserve the exact serialized scope of existing capped approvals.
    unlimited_project: bool=Field(default=False,exclude_if=lambda value: not value)
    continuous_workflow: bool=Field(default=False,exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def validate_continuation(self):
        if self.continuous_workflow:
            if not self.unlimited_project or self.correction_only or self.shared or self.scopes or self.checks or self.origins or self.data_sources:
                raise ValueError("Continuous workflow requires an ordinary unlimited dashboard release")
        elif self.minutes>60:
            raise ValueError("Ordinary releases expire within sixty minutes")
        return self


def session(name):
    grant=Grant.model_validate_json(checked_path(STATE,"configuration/"+name+".json").read_bytes())
    if grant.unlimited_project:
        raise PermissionError("Unlimited project releases are available through the dashboard owner review")
    path=checked_path(ROOT,"Projects/"+grant.project+"/PROJECT.yaml")
    body=path.read_bytes()
    if hashlib.sha256(body).hexdigest()!=grant.manifest_sha256:
        raise PermissionError("Changed project configuration")
    m=Manifest.model_validate_json(body)
    if m.project.id!=grant.project or m.classification.agent_access!="reviewed" or m.classification.sensitivity not in ("internal","public"):
        raise PermissionError("Project not released")
    from .approvals import Approval, TERMS, observation
    from .adapters import eligible
    store=Store()
    available={}
    for route in grant.routes:
        p=route.provider
        if (not eligible(route.model) or route.model not in m.resources.models
                or p not in m.capabilities.agents or not route.available
                or (route.remaining is not None and route.remaining<=0)
                or p not in ("claude","codex","agy")):
            raise PermissionError("Unreleased route")
        if p not in available:
            info=available[p]=inspect_provider(p,binding=True)
            if p!="claude":
                if not info.get("quota"):
                    raise PermissionError("No provider quota reading")
                observation(store.ledger,p,info,*info["quota"],"native-status")
        if p=="agy" and not route.model.startswith("gemini-"):
            raise PermissionError("No matching quota category")
    approval=Approval(store.ledger,grant,available)

    def review(missing):
        print("Only the following approvals are missing:",*missing,sep="\n")
        print(TERMS)
        if any(k.startswith("model/") for k in missing):
            print("Confirm listed exact models are included. Check Claude in /model.")
        if any(k.startswith("project/") for k in missing):
            print("Project, permissions, memory, budgets and routes",m.model_dump_json(),grant.model_dump_json())
        print("Project validity (minutes)",grant.minutes,"Subscription/model validity",grant.evidence_minutes)
        return input("Approve only if verified. Type AUTHORIZE <project ID>: ")=="AUTHORIZE "+grant.project

    approval.authorize(review)
    with store.ledger.transaction() as db:
        for p in available:
            approval.check(db,p)

    def confirm(req,cancel):
        import msvcrt
        print("Requested personal subscription call",req.project,req.task,req.provider,req.model)
        print("Check included allowance, no credit balance fallback, no auto-reload, no extra usage, no unmanaged hooks or MCP servers.")
        print("Only if verified and approved, type APPROVE ONCE and press Enter.")
        answer=""
        while not cancel.wait(.05) and time.time()<policy.expires:
            if not msvcrt.kbhit():
                continue
            ch=msvcrt.getwch()
            if ch=="\r":
                if answer!="APPROVE ONCE":
                    return {}
                break
            if not "APPROVE ONCE".startswith(answer+ch):
                return {}
            answer+=ch
        else:
            raise InterruptedError
        return dict(subscription=True,no_overage=True,supervised=True,hooks_reviewed=True,no_paid_fallback=True)
    policy=OperatorPolicy(m,grant.routes,approval.expires,confirm,grant.checks,grant.scopes,grant.limits)
    policy.confirm_interruptible=confirm
    policy.profile_hash=grant.manifest_sha256
    policy.confirmed_routes=frozenset((r.provider,r.model) for r in grant.routes)
    policy.approval=approval
    policy.profile_valid=lambda: Grant.model_validate_json(checked_path(STATE,'configuration/'+name+'.json').read_bytes())==grant
    if m.execution.autonomy!='MANUAL':
        policy.released=policy.confirmed_routes
    policy.origins=frozenset(set(grant.origins)&set(m.permissions.external_services))
    policy.data_sources=grant.data_sources
    policy.shared={k:v for k,v in grant.shared.items() if k in m.resources.references}
    return Controller(store,policy)
