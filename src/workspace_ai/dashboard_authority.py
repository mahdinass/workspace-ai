"""Owner-reviewed releases including scoped, approval-gated implementation."""
import hashlib
import secrets
import time
import uuid

from .adapters import eligible
from .approvals import Approval, TERMS, append, digest, durable_scope, binding, check_quota, latest, observation, setup
from .authority import Grant
from .config import Limits, Manifest, checked_path, patiently
from .control import Candidate, LockedPolicy, OperatorPolicy
from .providers import inspect_provider
from .routing import LEVELS as EFFORTS, fixed_effort, suggested_capacity
from .tools import lease


class ReviewError(ValueError):
    """A safe, actionable message for the local owner."""


PROVIDERS = ("codex", "claude", "agy")
# Characters per call by model tier. All included models accept far more, but allowance is limited.
CALL_RAM = 1536
CONTEXT = {1: 32000, 2: 60000, 3: 80000}


class NoAnswer(ReviewError):
    """A provider did not answer the account check. Asking again may help."""


class DashboardAuthority:
    def __init__(self, controller, root, reader=None):
        self.ctl = controller
        self.root = root
        self.reader = reader or inspect_provider
        self.enabled = type(controller.policy) is LockedPolicy
        self.draft = None
        self.release = None
        self.closing = False
        self.ledger = controller.store.ledger

    def profile(self, db, project):
        db.execute("CREATE TABLE IF NOT EXISTS dashboard_profiles(project TEXT PRIMARY KEY, grant_json TEXT NOT NULL)")
        row = db.execute("SELECT grant_json FROM dashboard_profiles WHERE project=?", (project,)).fetchone()
        return Grant.model_validate_json(row[0]) if row else None

    def permitted(self, db, m):
        setup(db)
        profile = self.profile(db, m.project.id)
        owner = latest(db, 'project/' + m.project.id)
        p, c, r = m.permissions, m.capabilities, m.resources
        from .observations import scope
        pages,desktop=(profile.browser_pages,profile.desktop_status) if profile else ([],False)
        permissions,servers=scope(pages,desktop,profile.desktop_app if profile else "")
        if (not self.enabled
                or p.writable_paths or p.terminal or any(getattr(p,k)!=v for k,v in permissions.items())
                or (c.tools and not (profile and c.tools=={"supervised":["file"],"implementation":["implementation"]}.get(m.execution_profile)
                    and profile.routes and all(route.tools==c.tools for route in profile.routes)))
                or c.skills or c.mcp_servers!=servers or r.datasets or r.references
                or m.verification.tests or m.execution.resource_intensive
                or m.execution.autonomy not in ('MANUAL', 'GUIDED')
                or m.classification.sensitivity == 'restricted'):
            raise ReviewError("This project requires its existing specialized operator release.")
        if not profile and (m.classification.agent_access == 'reviewed' or m.resources.models or m.capabilities.agents
                or owner
                or db.execute('SELECT 1 FROM runs WHERE project=?', (m.project.id,)).fetchone()):
            raise ReviewError("This project has an existing execution history or release. Its original operator policy is required.")
        if profile and owner and owner['source'] not in ('owner-dashboard', 'owner-revoked'):
            raise ReviewError('This project has a specialized owner release. Its original operator policy is required.')
        return profile

    def status(self, m):
        result = dict(enabled=self.enabled, unlocked=False, can_lock=False, project=None, expires=None, profile=None, reason=None)
        with self.ctl.lock:
            result['can_lock'] = self.release is not None
            if self.release and self.release.approved() and time.time() < self.release.expires:
                result.update(unlocked=True, project=self.release.approval.grant.project, expires=None if self.release.approval.durable else self.release.expires)
            if m and self.enabled:
                with self.ledger.transaction() as db:
                    try:
                        profile = self.permitted(db, m)
                    except ReviewError as exc:
                        result['reason'] = str(exc)
                    else:
                        if profile:
                            result['profile'] = profile.model_dump()
                            result["remembered"]=self.remembered(db,profile)
                            result["outdated"]=profile.continuous_workflow and (
                                profile.limits.context_chars<CONTEXT[3] or profile.project_files is None
                                or profile.auto is None and m.execution_profile=="implementation")
                        result['used'] = db.execute('SELECT count(*) FROM calls c JOIN runs r ON c.run=r.id WHERE r.project=?', (m.project.id,)).fetchone()[0]
        return result

    def remembered(self,db,profile):
        if not profile or not profile.remember_access:
            return False
        if profile.until_revoked:
            return durable_scope(db,profile) is not None
        marker=latest(db,"restore/"+profile.project)
        return (marker.get("expires",0)>time.time() and marker.get("scope")==digest(profile.model_dump())
                and latest(db,"project/"+profile.project).get("scope")==marker["scope"])

    def restore(self,m):
        with self.ctl.lock:
            if self.ctl.active:
                raise ReviewError("Project is busy.")
            with self.ledger.transaction() as db:
                saved=self.permitted(db,m)
                if not self.remembered(db,saved):
                    raise ReviewError("Review access to continue.")
            original=self.path(m).read_bytes()
            if hashlib.sha256(original).hexdigest()!=saved.manifest_sha256 or Manifest.model_validate_json(original)!=m:
                raise ReviewError("Project changed. Review access again.")
            # Reuse the normal locked preflight with no authority to issue missing approvals.
            # One subscription that does not answer for a moment must not ask the owner to approve again.
            for pause in (*self.PAUSES,None):
                token=secrets.token_urlsafe(32)
                self.draft=(token,time.time()+300,m,original,m,original,saved,saved,None,(),False)
                try:
                    return self.unlock(m,dict(token=token),restoring=True)
                except NoAnswer:
                    if pause is None:
                        raise
                    time.sleep(pause)

    PAUSES=(3,8)

    def inspect(self, provider):
        if provider not in PROVIDERS:
            raise ReviewError('Unknown provider.')
        try:
            info = self.reader(provider, binding=True)
            binding(info)
        except Exception:
            raise NoAnswer('Cannot verify the signed-in subscription or spending boundary for ' + provider + '. Check its native account and usage settings.') from None
        if provider == 'claude':
            from .intelligence import record_claude
            record_claude(self.ledger, info)
            if info.get("usage_status")=="empty":
                raise NoAnswer("Claude Code is signed in but returned no usage limits. Retry the usage check.")
        if not info.get('quota'):
            raise ReviewError('No verified current subscription allowance for ' + provider + '.')
        return info

    def discover(self, m, provider):
        with self.ledger.transaction() as db:
            saved = self.permitted(db, m)
            waiting = db.execute("SELECT 1 FROM runs WHERE project=? AND status='waiting'", (m.project.id,)).fetchone()
        info = self.inspect(provider)
        models = sorted({x for x in info['models'] if eligible(x) and (provider != 'agy' or x.startswith('gemini-'))})
        saved_routes = {r.model:r for r in saved.routes if r.provider==provider} if saved else {}
        quota = info.get('quota')
        capacities = {x:suggested_capacity(x) for x in models}
        efforts = {x:[e for e in EFFORTS if e in info.get('efforts',{}).get(x,[])] for x in models}
        for x in models:
            if provider=="agy" and fixed_effort(x):
                efforts[x]=[]
            elif x in saved_routes and provider == 'agy' and not efforts[x]:
                efforts[x] = saved_routes[x].efforts
        # Changing the model set invalidates a waiting manifest. Keep its original pool.
        pool = [x for x in models if not waiting or x in saved_routes]
        suggestions = [dict(provider=provider,model=x,capacity=saved_routes[x].capacity if waiting else capacities[x],
                            efforts=efforts[x]) for x in pool]
        return dict(models=models, capacities=capacities, efforts=efforts, suggestions=suggestions,
                    quota=quota, version=info['version'], source='Native catalog',
                    waiting=bool(waiting))

    def path(self, m):
        return checked_path(self.root, 'Projects/' + m.project.id + '/PROJECT.yaml')

    def prepare(self, m, body):
        with self.ctl.lock:
            if self.ctl.active:
                raise ReviewError('Finish or cancel active work before changing a release.')
            with self.ledger.transaction() as db:
                previous = self.permitted(db, m)
            path = self.path(m)
            original = path.read_bytes()
            if Manifest.model_validate_json(original) != m:
                raise ReviewError('Project changed. Open authorization again.')
            sensitivity = body.get('sensitivity')
            profile=body.get("execution_profile","research")
            if profile not in ("research","implementation","supervised"):
                raise ReviewError("Unknown execution profile.")
            tools={"supervised":["file"],"implementation":["implementation"]}.get(profile,[])
            if sensitivity not in ('public', 'internal'):
                raise ReviewError('Review the project data classification first.')
            budget = body.get('budget','unlimited')
            unlimited_project = budget == 'unlimited'
            continuous_workflow = body.get('continuous_workflow', 'budget' not in body)
            if type(continuous_workflow) is not bool or continuous_workflow and not unlimited_project:
                raise ReviewError('Unlimited workflows require Unlimited project.')
            choices = body.get('routes')
            if not isinstance(choices, list) or not choices:
                raise ReviewError('Select at least one included model.')
            routes, observed, seen = [], {}, set()
            for choice in choices:
                if not isinstance(choice, dict) or not {'provider', 'model'} <= choice.keys() or set(choice) - {'provider', 'model', 'capacity', 'efforts'}:
                    raise ReviewError('Review each model selection.')
                provider, model = choice['provider'], choice['model']
                if provider not in PROVIDERS or not isinstance(model, str) or not eligible(model) or (provider == 'agy' and not model.startswith('gemini-')):
                    raise ReviewError('Select an eligible exact model.')
                if (provider, model) in seen:
                    raise ReviewError('Select each exact model only once per provider.')
                seen.add((provider, model))
                if provider not in observed:
                    observed[provider] = self.inspect(provider)
                capacity = choice.get('capacity', 3)
                levels = choice.get('efforts', [])
                if provider=="agy" and levels and (fixed_effort(model) or any(x not in ("low","medium","high") for x in levels)):
                    raise ReviewError("Fixed Gemini variants already specify effort.")
                if type(capacity) is not int or not 1 <= capacity <= 3:
                    raise ReviewError('Select Economy, Standard or Premium for each model.')
                if (not isinstance(levels, list) or any(x not in EFFORTS for x in levels)
                        or len(levels) != len(set(levels))):
                    raise ReviewError('Select valid effort levels for each model.')
                if provider in ('codex', 'claude') and not set(levels) <= set(observed[provider].get('efforts', {}).get(model, [])):
                    raise ReviewError('The provider no longer reports this effort for the selected model.')
                if model not in observed[provider]['models']:
                    raise ReviewError('The selected model is unavailable in the current ' + provider + ' catalog.')
                if not continuous_workflow and observed[provider]['quota'][0] <= 0:
                    raise ReviewError('No remaining included subscription allowance for ' + provider + '.')
                routes.append(Candidate(provider=provider, model=model, capabilities=['general', 'verification'],
                                        capacity=capacity, efforts=[e for e in EFFORTS if e in levels],
                                        context_chars=max(m.execution.context_chars,CONTEXT[capacity]) if continuous_workflow
                                        else m.execution.context_chars, tools=tools, available=True))
            routes.sort(key=lambda route: (route.provider, route.model))
            if unlimited_project:
                budget = m.execution.project_runs
            if type(budget) is not int or not 1 <= budget <= m.execution.project_runs:
                raise ReviewError('Project call budget must be within the manifest limit.')
            values = m.execution.model_dump(include=set(Limits.model_fields))
            if continuous_workflow:
                values['context_chars'] = max(values['context_chars'], CONTEXT[3])
            requested = body.get('limits', {})
            fields = {'concurrency', 'task_runs', 'retries', 'iterations', 'timeout_seconds'}
            if not isinstance(requested, dict) or set(requested) - fields:
                raise ReviewError('Unknown execution limit.')
            for name, value in requested.items():
                minimum = 0 if name == 'retries' else 1
                if type(value) is not int or not minimum <= value <= values[name]:
                    raise ReviewError(name.replace('_', ' ').capitalize() + ' must stay within the project manifest limit.')
                values[name] = value
            if continuous_workflow:
                # A model call needs far less than the reserve kept for heavy local work.
                values['free_ram_mib'] = min(values['free_ram_mib'], CALL_RAM)
            limits = Limits.model_validate({**values, 'project_runs': budget})
            if tools and (limits.task_runs<2 or not m.permissions.readable_paths):
                raise ReviewError("Tool use needs a readable path and two attempts per assignment.")
            from .observations import scope
            pages=body.get("browser_pages",[])
            desktop=body.get("desktop_status") is True
            try:
                app=body.get("desktop_app","")
                interactive=body.get("browser_interaction") is True
                if not isinstance(app,str) or app and (profile!="implementation" or not app.endswith(".py")):
                    raise ReviewError("Desktop automation requires a scoped Python app in Implementation.")
                if interactive and not pages:
                    raise ReviewError("Enter at least one public starting page for interactive browsing.")
                permissions,servers=scope(pages,desktop,app)
            except ReviewError:
                raise
            except ValueError as exc:
                raise ReviewError("Use up to three exact public HTTPS page URLs without queries or credentials.") from exc
            revised = m.model_dump()
            revised["permissions"].update(permissions)
            revised["execution"]["context_chars"]=values["context_chars"]
            revised["execution"]["free_ram_mib"]=values["free_ram_mib"]
            revised["capabilities"]["mcp_servers"]=servers
            revised["execution_profile"]=profile
            revised["implementation_files"]=body.get("implementation_files",[]) if profile=="implementation" else []
            revised["implementation_command"]=[]
            if profile=="implementation":
                import shlex
                from .windows_box import validate_command
                command=body.get("implementation_command","")
                if not isinstance(command,str):
                    raise ReviewError("Enter a single test command.")
                try:
                    revised["implementation_command"]=shlex.split(command)
                    validate_command(revised["implementation_command"])
                except ValueError as exc:
                    raise ReviewError("Use a python, node or pytest command with quoted arguments.") from exc
            revised["capabilities"]["tools"]=tools
            revised['classification'] = dict(sensitivity=sensitivity, agent_access='reviewed')
            revised['resources']['models'] = sorted({r.model for r in routes})
            revised['capabilities']['agents'] = sorted(observed)
            revised = Manifest.model_validate(revised)
            preview=None
            if profile=="implementation":
                from .implementation import snapshot
                from .project_plan import detect,summary
                try:
                    sources=snapshot(path.parent,revised)
                    if app and not sources.get(app):
                        raise ValueError
                    file_count=len(sources)
                except (OSError,ValueError) as exc:
                    detail=str(exc) if type(exc) is PermissionError and "looks like it contains" in str(exc) else ""
                    raise ReviewError(detail or "Check project paths, text encoding, links and sensitive content. Narrow the scope if needed.") from exc
                try:
                    preview=summary(detect(sources,revised.implementation_command))
                except (ValueError,TypeError,KeyError,AttributeError) as exc:
                    raise ReviewError("Cannot resolve project dependencies or commands. "+str(exc)[:200]) from exc
            updated = original if revised == m else revised.model_dump_json(indent=2).encode()
            digest = hashlib.sha256(updated).hexdigest()
            grant = Grant(project=m.project.id, manifest_sha256=digest, minutes=10080 if continuous_workflow else 60,
                          evidence_minutes=10080, routes=routes, limits=limits, unlimited_project=unlimited_project,
                          browser_pages=pages, desktop_status=desktop,desktop_app=app,browser_interaction=interactive,
                          until_revoked=body.get("until_revoked") is True and body.get("remember_access") is True,
                          remember_access=body.get("remember_access") is True,
                          recall_answers=body.get("recall_answers") is True,
                          open_web=body.get("open_web") is True,
                          project_files=body["project_files"] is True if "project_files" in body else None,
                          experiments=body["experiments"] is True and profile=="implementation" if "experiments" in body else None,
                          auto=body["auto"] is True and profile=="implementation" if "auto" in body else None,
                          full=body.get("full") is True,continuous_workflow=continuous_workflow)
            if grant.full:
                grant=grant.model_copy(update=dict(open_web=True,project_files=True,recall_answers=True,
                    **dict.fromkeys(("experiments","auto"),True if profile=="implementation" else None)))
            approval = Approval(self.ledger, grant, observed, native_claude=True)
            with self.ledger.transaction() as db:
                if revised != m and db.execute("SELECT 1 FROM runs WHERE project=? AND status IN ('created','chat','running','waiting','paused')", (m.project.id,)).fetchone():
                    raise ReviewError('Finish or cancel waiting runs before changing the project release.')
                if db.execute("SELECT 1 FROM operations WHERE project=? AND status='pending'", (m.project.id,)).fetchone():
                    raise ReviewError('Reconcile uncertain operations before authorizing execution.')
                missing = tuple(approval.missing(db))
            token = secrets.token_urlsafe(32)
            adaptive = body.get('adaptive') is True
            self.draft = (token, time.time()+300, m, original, revised, updated, previous, grant, approval, missing, adaptive)
            return dict(token=token,until_revoked=grant.until_revoked,remember_access=grant.remember_access,recall_answers=grant.recall_answers,open_web=grant.open_web,
                        project_files=grant.project_files is True,experiments=grant.experiments is True,auto=grant.auto is True,full=grant.full,
                        browser_pages=pages,desktop_status=desktop,desktop_app=app,browser_interaction=interactive,
                        execution_profile=profile,implementation_files=revised.implementation_files,
                        implementation_command=revised.implementation_command,verification=preview,file_count=file_count if profile=="implementation" else 0,
                        owner_models=[r.model for r in routes if r.model in observed[r.provider].get("owner_models",[])],
                        missing=missing, terms=TERMS, routes=[r.model_dump() for r in routes],
                        limits=limits.model_dump(), permissions=revised.permissions.model_dump(),
                        sensitivity=sensitivity, minutes=grant.minutes, evidence_minutes=grant.evidence_minutes,
                        manifest_changed=revised != m, unlimited_project=grant.unlimited_project,
                        continuous_workflow=grant.continuous_workflow, adaptive=adaptive)

    def unlock(self, m, body, *, restoring=False):
        with self.ctl.lock, lease(self.ctl.store.home/'registry.lock'), lease(self.ctl.store.home/(m.project.id+'.run.lock')):
            if self.ctl.active or not self.draft:
                raise ReviewError('No current review. Finish active work and review the authorization again.')
            token, expiry, old, original, revised, updated, previous, grant, approval, missing, adaptive = self.draft
            self.draft = None
            if (body.get('token') != token or time.time() >= expiry or old != m or self.path(m).read_bytes() != original
                    or (missing and body.get('approved') is not True)):
                raise ReviewError('Review expired, changed or not approved. Review again.')
            if 'claude_remaining' in body or 'claude_observed' in body:
                raise ReviewError('Claude allowance comes directly from Claude Code. Reopen the dashboard.')
            infos = {p:self.inspect(p) for p in {r.provider for r in grant.routes}}
            current = Approval(self.ledger, grant, infos, native_claude=True)
            if not restoring and current.required != approval.required:
                raise ReviewError('Provider account or version changed. Review again.')
            with self.ledger.transaction() as db:
                if restoring and not self.remembered(db,grant):
                    raise ReviewError("Saved permission expired.")
                if self.permitted(db, m) != previous or set(current.missing(db)) - set(missing):
                    raise ReviewError('Authorization evidence changed. Review again.')
                if revised != m and db.execute("SELECT 1 FROM runs WHERE project=? AND status IN ('created','chat','running','waiting','paused')", (m.project.id,)).fetchone():
                    raise ReviewError('Project has waiting work. Review again.')
            for p, info in infos.items():
                observation(self.ledger, p, info, *info['quota'], 'native-status')
                try:
                    with self.ledger.transaction() as db:
                        check_quota(db, p, current.accounts[p])
                except PermissionError:
                    # Only a current verified observation may authorize a run to wait for more allowance.
                    with self.ledger.transaction() as db:
                        row=latest(db,'quota/'+p)
                        scope=row.get('scope') or {}
                    if not (grant.continuous_workflow and row.get('expires',0)>time.time() and scope.get('account')==current.accounts[p]):
                        raise ReviewError('Current subscription allowance is unavailable or insufficient for ' + p + '.') from None
            # Remember the reviewed draft before changing files or appending evidence.
            # A partial write can be retried, but cannot grant authority on its own.
            with self.ledger.transaction() as db:
                db.execute('INSERT INTO dashboard_profiles VALUES(?,?) ON CONFLICT(project) DO UPDATE SET grant_json=excluded.grant_json',
                           (grant.project, grant.model_dump_json()))
            current.authorize(lambda required: body.get('approved') is True and set(required) <= set(missing), source='owner-dashboard')
            if updated != original:
                path = self.path(m)
                temp = checked_path(path.parent, 'PROJECT.yaml.'+uuid.uuid4().hex+'.tmp')
                with temp.open('xb') as stream:
                    stream.write(updated)
                patiently(lambda: temp.replace(path))
                with self.ledger.transaction() as db:
                    from .strategy import reset_plan
                    reset_plan(db,grant.project)

            def confirm(req, cancel):
                stop = self.ctl.active.get(req.run)
                if not stop or cancel.is_set():
                    raise PermissionError('No current operator action')
                policy.decisions.request(dict(kind='subscription_call', project=req.project, run=req.run,
                    task=req.task, provider=req.provider, model=req.model, effort=req.effort, terms=TERMS), stop, max(0, current.expires-time.time()))
                return dict(subscription=True, no_overage=True, supervised=True, hooks_reviewed=True, no_paid_fallback=True)

            policy = OperatorPolicy(revised, grant.routes, current.expires, confirm, {}, (), grant.limits)
            policy.folder = lambda manifest: checked_path(self.root/'Projects', manifest.project.id)
            policy.confirm_interruptible = confirm
            policy.profile_hash = grant.manifest_sha256
            policy.confirmed_routes = frozenset((r.provider,r.model) for r in grant.routes)
            policy.approval = current
            policy.decisions = self.ctl.policy.decisions
            if revised.execution.autonomy != 'MANUAL':
                policy.released = policy.confirmed_routes

            def valid():
                if self.release is not policy:
                    return False
                with self.ledger.transaction() as db:
                    return self.profile(db, grant.project) == grant

            policy.profile_valid = valid
            if adaptive:
                from .workspace import save_routing, DEFAULT_ROUTING
                save_routing(self.ctl.store, grant.project, DEFAULT_ROUTING, grant.routes)
            if not restoring and not current.durable:
                with self.ledger.transaction() as db:
                    append(db,"restore/"+grant.project,digest(grant.model_dump()) if grant.remember_access else None,
                           max(0,(current.expires-time.time())/60),"owner-dashboard")
            self.release = self.ctl.policy = policy
            return dict(unlocked=True, expires=None if current.durable else policy.expires)

    def lock(self,*,forget=False,project=None,closing=False):
        self.closing = self.closing or closing
        with self.ctl.lock:
            self.draft = None
            if forget:
                if not project:
                    raise ReviewError("Select a project to revoke access.")
                with self.ledger.transaction() as db:
                    setup(db)
                    append(db,"restore/"+project,None,0,"owner-dashboard")
            if self.release:
                self.release = None
                for stop in self.ctl.active.values():
                    # Closing the dashboard interrupts a goal. The owner can continue it later.
                    stop.closing=closing
                    stop.change('cancel')
            return dict(unlocked=False)
