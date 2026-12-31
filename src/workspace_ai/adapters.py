"""Official CLI contracts. No transmission until the separate live release gate."""
import hashlib
import json
import re
import os
from pathlib import Path
import subprocess
import time
from typing import Literal
from pydantic import Field
from .config import Strict, Slug
from .process import run
from .diagnostics import Fault, digest, parse
from .context import Proposal
from .routing import Effort

Provider = Literal["claude", "codex", "agy"]
CAPABILITIES = {
    "claude": dict(stream="stream-json", resume="--resume", models="initialize", usage="get_usage"),
    "codex": dict(stream="jsonl", resume="exec resume", models=None),
    "agy": dict(stream="stream-json", resume="--conversation", models="models"),
}


class Request(Strict):
    project: Slug
    task: Slug
    run: Slug
    provider: Provider
    model: str | None = None
    effort: Effort | None = Field(default=None, exclude_if=lambda x: x is None)


class Result(Strict):
    request: Request
    actual_model: str | None = None
    status: Literal["returned", "failed", "blocked", "cancelled"]
    summary: str = ""
    artifacts: list[str] = []
    evidence: list[str] = []
    validated: bool = False
    assignment: dict = {}
    hashes: dict[str,str] = {}
    independent_hash_match: bool = False
    links: dict[str,str] = {}
    sources: list[str] = []
    session: str | None = None
    usage: dict[str, int] | None = None
    quota: float | None = None
    elapsed: float
    errors: list[str] = []
    next_actions: list[str] = []
    memory: Proposal | None = None


def executable(registry, name):
    path = Path(registry["tools"][name]["path"])
    if name == "codex":
        path = path.parent / ("node_modules/@openai/codex/node_modules/@openai/"
                              "codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe")
    if not path.is_absolute() or not path.is_file() or path.name.lower() != name + ".exe":
        raise ValueError("Check CLI registration")
    return path


def together(*jobs):
    """Independent read-only status commands side by side. Every one has to finish, and a failure of any is raised."""
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(len(jobs)) as pool:
        waiting=[pool.submit(job) for job in jobs]
    return [w.result() for w in waiting]


def probe(path, provider, *, binding=False):
    from .providers import environment
    def call(args):
        return subprocess.run([str(path), *args], env=environment(), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=45)
    version, auth = together(lambda:call(["--version"]),
        lambda:call({"claude": ["auth", "status", "--json"], "codex": ["login", "status"],
                     "agy": ["login", "--status"]}[provider]))
    ok = auth.returncode == 0
    account=None
    subscription=None
    if ok and provider == "claude":
        data=json.loads(auth.stdout)
        ok = data.get("authMethod") == "claude.ai" and data.get("loggedIn") is not False
        if ok:
            subscription=data.get("subscriptionType") or data.get("planTier")
        if data.get("email"):
            account=[data.get(k) for k in ("email","orgId","subscriptionType","planTier","apiProvider")]
    if ok and binding and provider=="agy":
        import re
        users=set(re.findall(rb'[\w.+-]+@[\w.-]+',auth.stdout))
        if len(users)==1:
            account=[users.pop().decode()]
    if ok and provider == "codex":
        ok = b"ChatGPT" in auth.stdout
    info=dict(version=version.stdout.decode().strip() if not version.returncode else None,
              signed_in=ok, included_usage_only=None, live=False)
    if isinstance(subscription,str):
        info["subscription"]=subscription
    if binding and account:
        info["account"]=digest(json.dumps(account))
    return info


def eligible(model):
    import re
    return bool(model and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,119}",model)
                and not re.search(r"fable|fast|priority|auto|fallback",model,re.I))


def arguments(req,free=False):
    args = {"claude": ["-p", "--verbose", "--output-format", "stream-json",
                       "--tools", "", "--permission-mode", "dontAsk"],
            "agy": ["-p", "--output-format", "stream-json", "--disable-slash-commands"],
            "codex": ["exec", "--json",
                      "-c", "features.multi_agent=false"]}[req.provider]
    if req.model:
        import re
        if not eligible(req.model):
            raise ValueError("Invalid model ID")
        args.extend(["--model", req.model])
    if req.effort:
        if not req.model:
            raise PermissionError("Effort requires an exact model")
        if req.provider == "codex":
            args.extend(["-c", f'model_reasoning_effort="{req.effort}"'])
        else:
            # Claude Code calls its strongest regular level xhigh. Older catalogs named it extra.
            level={"light":"low","extra":"xhigh","extra_high":"xhigh"}.get(req.effort,req.effort)
            args.extend(["--effort", level if req.provider=="claude" else req.effort])
    # A chat goal may answer with a look request or milestones, which a fixed reply schema would forbid.
    if req.task=="planning" and not free:
        schema=Path(__file__).with_name("planning.schema.json")
        if req.provider=="codex":
            args.extend(["--output-schema",str(schema)])
        elif req.provider=="agy":
            args.extend(["--json-schema",schema.read_text(encoding="utf8")])
    if req.provider == "codex":
        args.append("-")
    return args


def web_notes(item):
    """Searches and pages the provider's own tool reported. Kept as a record, never as proof of a claim."""
    notes=[]
    def add(kind,value):
        if isinstance(value,str) and value.strip():
            notes.append([kind,value.strip()[:300]])
    message=item.get("message")
    content=message.get("content") if isinstance(message,dict) else None
    for part in content if item.get("type")=="assistant" and isinstance(content,list) else []:
        if isinstance(part,dict) and part.get("type")=="tool_use" and isinstance(part.get("input"),dict):
            if part.get("name")=="WebSearch":
                add("search",part["input"].get("query"))
            elif part.get("name")=="WebFetch":
                add("open",part["input"].get("url"))
    nested=item.get("item")
    if item.get("type")=="item.completed" and isinstance(nested,dict) and nested.get("type")=="web_search":
        action=nested.get("action") if isinstance(nested.get("action"),dict) else {}
        rows=nested.get("results") if isinstance(nested.get("results"),list) else []
        page=action.get("url") or next((r.get("url") for r in rows if isinstance(r,dict)),None)
        if action.get("type")=="search" or not page:
            add("search",action.get("query") or nested.get("query"))
        else:
            add("open",page)
    step=item.get("step_update")
    if item.get("event")=="step_update" and isinstance(step,dict) and step.get("state")=="DONE":
        info=step.get("tool_info") if isinstance(step.get("tool_info"),dict) else {}
        values=info.get("parameters") if isinstance(info.get("parameters"),dict) else {}
        if step.get("tool_name")=="search_web":
            add("search",values.get("query"))
        elif step.get("tool_name") in ("read_file","view_file"):
            for name in dict.fromkeys(re.findall(r"picture-\d\d",json.dumps(values))):
                add("picture",name)
        elif str(step.get("tool_name","")).startswith("read_url"):
            add("open",next((v for k,v in values.items() if "url" in k.lower()),None))
    return notes


def execute(req, prompt, *, transport=None, progress=None, raw_response=False, trace=None, own=False):
    start = time.monotonic()
    if transport is None:
        return Result(request=req, status="blocked", elapsed=0.0,
                      errors=["Live release and included-only billing unverified"])
    state = {}
    trace={} if trace is None else trace
    trace["prompt_sha256"]=digest(prompt)
    trace["native"]=[]
    waiting={}
    class QuotaExhausted(ValueError):
        pass
    def event(raw):
        safe_keys={"type","event","message","result","response","item","usage","structured_output",
                   "text","status","stop_reason","subtype","model","is_error","permission_denials"}
        structure={"sha256":digest(raw) if isinstance(raw,str) else hashlib.sha256(raw).hexdigest()}
        trace["native"]=(trace["native"]+[structure])[-12:]
        try:
            item = parse(raw.decode("utf8") if isinstance(raw,bytes) else raw, native=True)
        except (ValueError,RecursionError):
            raise Fault("envelope","invalid_native_envelope","Expected a JSON event") from None
        if not isinstance(item,dict) or not isinstance(item.get("type") or item.get("event"),str):
            raise Fault("envelope","invalid_native_envelope","Expected type or event on object")
        kind = item.get("type") or item.get("event")
        structure["shape"]={k:type(v).__name__ for k,v in item.items() if k in safe_keys}
        structure["kind"]=kind if kind in {"result","assistant","turn.completed","item.completed","error","turn.failed"} else "other"
        if "status" in state:
            if kind=="system":
                return  # Claude Code may add a status note after its result.
            raise Fault("envelope","invalid_native_envelope","Event after terminal result")
        if ((kind=="result" and req.provider=="codex") or (kind=="turn.completed" and req.provider!="codex")):
            raise Fault("envelope","invalid_native_envelope","Unexpected provider terminal event")
        if kind in ("result","turn.completed","turn.failed","error"):
            trace["terminal_received"]=True
        if kind=="result" and isinstance(item.get("result"),dict):
            structure["nested"]={k:type(v).__name__ for k,v in item["result"].items() if k in safe_keys}
        if item.get("stop_reason") in ("max_tokens","length") or item.get("subtype")=="error_max_turns":
            trace["content"]=item.get("result") if isinstance(item.get("result"),str) else ""
            raise Fault("content","truncated_response","Provider reported a limit")
        if kind in ("rate_limit_event","error","turn.failed","result"):
            if req.provider=="claude" and kind=="rate_limit_event":
                from .intelligence import claude_windows
                trace["provider_windows"]=trace.get("provider_windows",[])+claude_windows(item.get("rate_limit_info") or {})
            error=str(item.get("error",item.get("result",""))).lower()
            rejected=(item.get("rate_limit_info") or {}).get("status")=="rejected"
            if rejected or (kind in ("error","turn.failed") or item.get("is_error") or
                (isinstance(item.get("result"),dict) and item["result"].get("status")!="SUCCESS")) and any(
                x in error for x in ("quota","rate_limit","rate limit","usage limit","credits exhausted")):
                raise QuotaExhausted
        if kind == "result" and req.provider=="agy" and isinstance(item.get("result"),dict):
            payload=item["result"]
            if "status" not in payload:
                raise Fault("envelope","invalid_native_envelope","Missing result.status")
            if payload.get("status")!="SUCCESS":
                raise ValueError("Provider error")
            if payload.get("stop_reason") in ("max_tokens","length"):
                trace["content"]=payload.get("response") if isinstance(payload.get("response"),str) else ""
                raise Fault("content","truncated_response","Provider reported a limit")
            item={**item, **payload, "result":payload.get("response")}
        if kind=="assistant" and isinstance(item.get("message"),dict):
            trace["stop_reason"]=item["message"].get("stop_reason")
        if kind=="result" and trace.get("stop_reason")=="max_tokens":
            trace["content"]=item.get("result") if isinstance(item.get("result"),str) else ""
            raise Fault("content","truncated_response","Final assistant reached output limit")
        if item.get("conversation_id"):
            state["session"]=item["conversation_id"]
        if isinstance(item.get("message"),dict) and item["message"].get("model"):
            state["actual_model"]=item["message"]["model"]
        for note in web_notes(item):
            seen=trace.setdefault("opened" if note[0]=="picture" else "web",[])
            if note not in seen and len(seen)<80:
                seen.append(note)
        if own:
            # The app works in a private copy with its own tools. What it ran is kept as a record.
            from .native import commands
            trace.setdefault("commands",[]).extend(commands(item,waiting))
            if progress:
                progress(kind if re.fullmatch(r"[a-z_.-]{1,48}",kind) else "other")
        elif progress:
            progress(kind if re.fullmatch(r"[a-z_.-]{1,48}",kind) else "other")
            if item.get("permission_denials") or kind in ("permission_denied","tool_denied"):
                progress("native_denial_reported")
            nested=item.get("item")
            message=item.get("message")
            if (kind in ("tool_call","tool_use","tool_result")
                or isinstance(nested,dict) and nested.get("type") in ("command_execution","file_change","mcp_tool_call")
                or isinstance(message,dict) and any(isinstance(x,dict) and x.get("type")=="tool_use"
                    for x in message.get("content") or [])):
                progress("native_tool_event")
                if (isinstance(nested,dict) and nested.get("type") in ("command_execution","file_change","mcp_tool_call")
                        and nested.get("status") in ("in_progress","completed")) or (
                        kind=="tool_result" and item.get("is_error") is False):
                    progress("native_execution_observed")
        if (item.get("is_error") or kind in {"error", "turn.failed"} or
                kind=="result" and str(item.get("subtype","")).startswith("error")):
            raise ValueError("Provider error")
        if kind == "thread.started":
            state["session"] = item.get("thread_id")
        if item.get("session_id"):
            state["session"] = item["session_id"]
        if item.get("model"):
            state["actual_model"] = item["model"]
        if kind == "item.completed" and item["item"]["type"] == "agent_message":
            if req.provider!="codex":
                raise Fault("envelope","invalid_native_envelope","Unexpected agent_message")
            state["summary"] = item["item"].get("text")
            if isinstance(state["summary"],str):
                trace["content"]=state["summary"]
        if kind in ("result", "turn.completed"):
            if kind == "result":
                content=item.get("structured_output") if req.provider=="claude" else None
                if content is None:
                    content=item.get("result")
                if isinstance(content,(dict,list)) and ("structured_output" in item or req.provider=="agy"):
                    content=json.dumps(content,ensure_ascii=False)
                state["summary"]=content
                if isinstance(content,str):
                    trace["content"]=content
            usage = item.get("usage", {})
            if not isinstance(usage,dict):
                raise Fault("envelope","invalid_native_envelope","usage must be an object")
            state["usage"] = {k: v for k, v in usage.items() if type(v) is int} or None
            state["status"] = "returned"
    try:
        code = transport(arguments(req,'"user_goal":' in prompt), prompt.encode(), event)
        if code:
            raise Fault("transport","provider_exit","CLI returned nonzero")
        if not state.get("status"):
            raise Fault("envelope","truncated_response","Stream ended before final event")
        if state.get("summary") is not None and not isinstance(state["summary"],str):
            raise Fault("content","invalid_native_envelope","Final content must be text or supported structured output")
        if own and not (state.get("summary") or "").strip():
            # Antigravity ends the turn without words when a tool was refused.
            state["summary"]=json.dumps({"stopped":True})
        if not (state.get("summary") or "").strip():
            raise Fault("content","missing_content","Terminal event lacks model content")
        try:
            answer=None if raw_response else json.loads(state["summary"])
        except (ValueError,TypeError,RecursionError):
            answer=None
        if not raw_response and isinstance(answer,dict) and "deliverable" in answer:
            if set(answer)-{"deliverable","artifacts","evidence","next_actions","memory"}:
                raise ValueError("Unknown result fields")
            if not isinstance(answer["deliverable"],str) or not answer["deliverable"].strip():
                raise ValueError("Missing deliverable")
            state["summary"]=answer["deliverable"]
            state["memory"]=answer.get("memory")
            for field in ("artifacts","evidence","next_actions"):
                state[field]=answer.get(field,[])
        if state.get("actual_model") and not eligible(state["actual_model"]):
            state["actual_model"]="excluded-fallback"
        return Result(request=req, elapsed=time.monotonic()-start, **state)
    except Fault as exc:
        trace["fault"]=exc
        return Result(request=req,status="failed",elapsed=time.monotonic()-start,errors=[exc.info["code"]],
                      usage=state.get("usage"))
    except QuotaExhausted:
        return Result(request=req,status="blocked",elapsed=time.monotonic()-start,
                      errors=["quota_exhausted"])
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        if not isinstance(exc,OSError):
            trace["fault"]=Fault("envelope","invalid_native_envelope","Malformed or unsuccessful provider event")
        return Result(request=req, status="cancelled" if isinstance(exc, InterruptedError)
                      else "failed", elapsed=time.monotonic()-start, errors=[type(exc).__name__])
