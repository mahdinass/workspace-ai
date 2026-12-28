"""Read-only provider observations, independent of execution authorization.

Display observations include automatic Claude Code checks. They never modify
subscription grants, budgets, credentials or routing eligibility.
"""
import argparse
import json
import math
import re
import subprocess
import threading
import time
from datetime import datetime

from . import providers, diagnostics
from .adapters import probe

NAMES = ("codex", "agy", "claude")
FRESH_SECONDS = 900
_refresh_lock = threading.Lock()


def number(value, maximum=None):
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)) or value < 0:
        return None
    return value if maximum is None or value <= maximum else None


def reset(value):
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return parsed.timestamp() if parsed.tzinfo else None
        except ValueError:
            return None
    return number(value,253402300799)


def label(value):
    return value if isinstance(value, str) and re.fullmatch(r"[\w .:/()-]{1,120}", value) else None


def window(group, name, used, remaining, duration, resets, source):
    used, remaining = number(used, 100), number(remaining, 100)
    if remaining is None and used is not None:
        remaining = 100 - used
    return dict(group=group, name=name, remaining_percent=remaining,
                duration_minutes=number(duration), reset=reset(resets), source=source)


def blank(name):
    return dict(provider=name, signed_in=None, version=None, plan=None, models=[], windows=[],
                retrieved=None, source=None, health="unknown", safeguard=None, tokens=None,
                note="Refresh to retrieve official provider metadata.")


def codex(raw, result):
    result["source"] = "Codex App Server"
    result["plan"] = label(raw.get("account", {}).get("planType"))
    for entry in raw.get("models") or []:
        if not isinstance(entry,dict):
            continue
        mid = entry.get("model", "")
        if not entry.get("hidden") and isinstance(mid, str) and providers.MODEL.fullmatch(mid):
            efforts = [label(x.get("reasoningEffort")) for x in (entry.get("supportedReasoningEfforts") or []) if isinstance(x, dict)]
            result["models"].append(dict(id=mid, name=label(entry.get("displayName")) or mid,
                                         efforts=[x for x in efforts if x], included=None))
    response = raw.get("latest_limits") or raw.get("limits") or {}
    primary = response.get("rateLimits") or {}
    groups = response.get("rateLimitsByLimitId") or {primary.get("limitId") or "codex": primary}
    for group, limits in groups.items():
        for name in ("primary", "secondary"):
            item = limits.get(name)
            if isinstance(item, dict):
                result["windows"].append(window(label(group) or "Codex", name, item.get("usedPercent"),
                    None, item.get("windowDurationMins"), item.get("resetsAt"), result["source"]))
    credit = (primary.get("credits") or {}).get("hasCredits")
    if type(credit) is bool:
        result["safeguard"] = "Provider reports credits present" if credit else "Provider reports no credits"
    usage = raw.get("usage") or {}
    result["tokens"] = number(usage.get("lifetimeTokens"))
    result["note"] = "Catalog discovery does not establish included subscription access."
    if raw.get("catalog_partial"):
        result["note"] += " Catalog pagination was limited."


def agy_windows(text):
    # The installed CLI also offers a tab-separated report. Preserve every group
    # and window, including groups outside Gemini Models.
    values = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) not in (3,4) or not label(parts[0]) or not label(parts[1]):
            continue
        percent = re.fullmatch(r"(\d+(?:\.\d+)?)%", parts[2].strip())
        count = re.fullmatch(r"\d+",parts[2].strip())
        if "remaining" in parts[1].lower():
            row=window(parts[0],parts[1],None,float(percent[1]) if percent else None,None,
                       parts[3] if len(parts)==4 else None,"agy usage")
            if count:
                row["remaining_count"]=int(count[0])
            values.append(row)
    return values


def agy_json(raw):
    """Official JSON envelope includes the same tabular report in response."""
    envelope=json.loads(raw)
    response=envelope.get("response")
    if not isinstance(response,str) and isinstance(envelope.get("result"),dict):
        response=envelope["result"].get("response")
    return agy_windows(response) if isinstance(response,str) else []


def claude_windows(info):
    values = {}
    if not isinstance(info,dict):
        return []
    # Native rate_limit_event reports fractions, including nested windows.
    nested = info.get("unifiedWindows")
    rows = [(info.get("rateLimitType") or info.get("rate_limit_type"), info)]
    if isinstance(nested,dict):
        rows.extend(nested.items())
    for kind, row in rows:
        if kind not in ("five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet") or not isinstance(row, dict):
            continue
        usage = number(row.get("utilization"), 1)
        if usage is not None:
            values[kind] = window("Claude", kind, usage*100, None, None,
                                  row.get("resetsAt") or row.get("resets_at"), "Claude rate_limit_event")
    return list(values.values())


def claude_report(info):
    result = blank("claude")
    result.update(signed_in=info["signed_in"], version=label(info.get("version")),
                  plan=label(info.get("subscription")), retrieved=time.time(),
                  source="Claude Code initialize / get_usage", windows=info.get("windows", []),
                  models=[dict(id=m, name=m+" (owner specified)" if m in info.get("owner_models",[]) else m, efforts=info.get("efforts", {}).get(m, []), included=None)
                          for m in info["models"]])
    if not info["signed_in"]:
        result.update(health="signed out", note="Subscription sign-in unavailable.")
    elif info.get("usage_status")=="empty":
        result.update(health="partial", note="Claude Code returned models but no usage limits. Remaining allowance is unknown. Retry the usage check before routing.")
    elif not info.get("quota") or not info["models"]:
        result.update(health="partial", note="Claude Code did not return a complete catalog and current subscription windows. Automatic routing is unavailable.")
    else:
        result.update(health="available", note="Included allowance is checked again before dispatch.")
    return result


def record_claude(ledger, info):
    # Store only the sanitized display projection. Execution always checks the CLI.
    body = claude_report(info)
    with ledger.transaction() as db:
        setup(db)
        db.execute("INSERT OR REPLACE INTO provider_observations VALUES(?,?,?,?)",
                   ("claude", json.dumps(body), body["retrieved"], None))


def collect(name):
    if name == "claude":
        return claude_report(providers.inspect_provider(name))
    result = blank(name)
    path = providers.absolute(name)
    info = probe(path, name)
    result.update(version=label(info.get("version")), signed_in=info["signed_in"],plan=label(info.get("subscription")),
                  source="Native CLI auth status", retrieved=time.time(), health="available" if info["signed_in"] else "signed out")
    if not info["signed_in"]:
        result["note"] = "Subscription sign-in unavailable."
        return result

    def command(*args):
        return subprocess.check_output([str(path), *args], cwd=providers.STATE, env=providers.environment(),
                                       stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45).decode("utf-8")

    if name == "codex":
        raw = {}
        try:
            providers.codex_catalog(path, telemetry=raw)
        except Exception:
            result["health"] = "partial"
        codex(raw, result)
    elif name == "agy":
        result["source"] = "agy models / usage"
        result["note"] = "Catalog names are candidates. Included-only eligibility requires separate evidence."
        try:
            for line in command("models").splitlines():
                mid, sep, _ = line.partition("\t")
                if sep and providers.MODEL.fullmatch(mid) and providers.gemini_pro(mid):
                    result["models"].append(dict(id=mid, name=mid, efforts=[], included=None))
        except Exception:
            result["health"] = "partial"
        try:
            try:
                result["windows"] = agy_json(command("usage","--json"))
            except (ValueError,AttributeError,subprocess.SubprocessError):
                pass
            if not result["windows"]:
                result["windows"] = agy_windows(command("usage"))
            if not result["windows"]:
                result["health"] = "partial"
        except Exception:
            result["health"] = "partial"
    return result


def setup(db):
    db.execute("CREATE TABLE IF NOT EXISTS provider_observations(provider TEXT PRIMARY KEY, body TEXT, attempted REAL, error TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS provider_windows(provider TEXT, name TEXT, body TEXT, observed REAL, PRIMARY KEY(provider,name))")


def capture(store, name, windows):
    if not windows:
        return
    with store.ledger.transaction() as db:
        setup(db)
        for item in windows:
            db.execute("INSERT OR REPLACE INTO provider_windows VALUES(?,?,?,?)",
                       (name, item["name"], json.dumps(item), time.time()))


def refresh(store, names=NAMES, *, reader=collect):
    with _refresh_lock:
        for name in names:
            if name not in NAMES:
                raise ValueError("Unknown provider")
            now = time.time()
            with store.ledger.transaction() as db:
                setup(db)
                old = db.execute("SELECT body,attempted FROM provider_observations WHERE provider=?", (name,)).fetchone()
                if old and 0 <= now-old[1] < 60:
                    continue
                db.execute("INSERT OR REPLACE INTO provider_observations VALUES(?,?,?,?)",
                           (name,old[0] if old else None,now,"Refresh pending"))
            try:
                body, error = json.dumps(reader(name)), None
            except Exception as exc:
                body, error = old[0] if old else None, type(exc).__name__
            with store.ledger.transaction() as db:
                db.execute("INSERT OR REPLACE INTO provider_observations VALUES(?,?,?,?)",(name,body,now,error))
    return status(store)


def status(store, candidates=(), project=None):
    now = time.time()
    with store.ledger.transaction() as db:
        setup(db)
        rows = {name:(body,attempt,error) for name,body,attempt,error in db.execute("SELECT * FROM provider_observations")}
        calls = db.execute("SELECT c.provider,c.tokens FROM calls c JOIN runs r ON c.run=r.id WHERE (? IS NULL OR r.project=?)",(project,project)).fetchall()
        estimates={name:count for name,count in db.execute("""SELECT json_extract(j.payload,'$.provider'),sum(json_extract(j.payload,'$.estimated_input_tokens'))
            FROM journal j JOIN runs r ON r.id=j.run WHERE j.event='context' AND (? IS NULL OR r.project=?) GROUP BY json_extract(j.payload,'$.provider')""",(project,project))}
        events = list(db.execute("SELECT * FROM provider_windows"))
        manual = {name:db.execute("SELECT observed,remaining,resets FROM quota_observations WHERE provider=? ORDER BY rowid DESC LIMIT 1",(name,)).fetchone() for name in NAMES}
    output = []
    for name in NAMES:
        body, attempted, error = rows.get(name,(None,None,None))
        item = json.loads(body) if body else blank(name)
        item.update(attempted=attempted, error=error, authorized=[c.model_dump() for c in candidates if c.provider==name])
        item["freshness"] = "unknown" if not item["retrieved"] else "stale" if error or not 0<=now-item["retrieved"]<=FRESH_SECONDS else "fresh"
        for provider, _, raw, observed in events:
            if provider==name and (name!="claude" or observed>(item["retrieved"] or 0)):
                event = dict(json.loads(raw), observed=observed)
                item["windows"] = [w for w in item["windows"] if w["name"] != event["name"]]
                item["windows"].append(event)
        if manual[name]:
            observed,left,resets = manual[name]
            item["windows"].append(dict(window(name,"Five-hour owner reading",None,left,300,resets,"Owner reported"),observed=observed))
        for w in item["windows"]:
            observed=w.get("observed",item["retrieved"])
            w["freshness"]="fresh" if item["signed_in"] is not False and observed and 0<=now-observed<=FRESH_SECONDS and (w["reset"] is None or w["reset"]>now) else "stale"
        raw_counts=[value for provider,raw in calls if provider==name and raw and isinstance(value:=json.loads(raw),dict) and value]
        counts=[diagnostics.tokens(name,raw) for raw in raw_counts]
        item["reported_usage"]={key:sum(known) if (known:=[c[key] for c in counts if c[key] is not None]) else None for key in ("input_total","output","cache_read")}
        item["reported_usage"]["reported_input"]=sum(values) if (values:=[raw["input_tokens"] for raw in raw_counts if isinstance(raw,dict) and type(raw.get("input_tokens")) is int and raw["input_tokens"]>=0]) else None
        item["reported_usage"]["calls_with_tokens"]=len(counts)
        plain=[c for raw in raw_counts if (c:=diagnostics.plain_count(name,raw))]
        item["reported_usage"]["count"]=dict({key:sum(c[key] for c in plain) for key in ("read","written","reused")},calls=len(plain))
        item["estimated_context_tokens"]=estimates.get(name)
        output.append(item)
    return output


def main():
    from .control import Store
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=("status","models","usage","refresh","doctor"))
    parser.add_argument("--provider",choices=NAMES)
    parser.add_argument("--json",action="store_true",help="Emit JSON (default)")
    args=parser.parse_args()
    store=Store(preserve_diagnostics=True)
    output=refresh(store,(args.provider,) if args.provider else NAMES) if args.command=="refresh" else status(store)
    if args.provider:
        output=[x for x in output if x["provider"]==args.provider]
    keys={"models":("provider","models","authorized","freshness"),"usage":("provider","windows","reported_usage","estimated_context_tokens","tokens","freshness"),"doctor":("provider","version","health","error","note","safeguard")}.get(args.command)
    print(json.dumps([{k:item[k] for k in keys} for item in output] if keys else output,indent=2))


if __name__=="__main__":
    main()
