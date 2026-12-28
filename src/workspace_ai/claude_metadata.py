"""Allowlisted data from Claude Code's experimental stream-json control protocol."""
import json
import re
import time
from datetime import datetime

EFFORTS=("low","medium","high","extra","xhigh")

SOURCE = "Claude Code get_usage"
MODEL = re.compile(r"claude-(opus|sonnet|haiku)-[0-9]+(?:[-.][0-9]+)*")


def request(key, **params):
    return (json.dumps(dict(type="control_request", request_id=key,
                            request=dict(subtype=key, **params))) + "\n").encode()


INITIALIZE = request("initialize")
USAGE = request("get_usage", skip_behaviors=True)


def handshake():
    """Hold stdin open until each control response arrives, never send user input."""
    expected = iter(("initialize", "get_usage"))

    def reply(line):
        if not line.strip():
            return None
        msg = json.loads(line)
        if msg["type"] in ("system", "keep_alive"):
            return None
        if msg["type"] != "control_response" or msg["response"]["request_id"] != next(expected, None):
            raise ValueError("Unexpected Claude control message")
        return USAGE if msg["response"]["request_id"] == "initialize" else b""

    return reply


def catalog(rows):
    models, levels_by_model = set(), {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("hidden") or row.get("disabled"):
            continue
        model = row.get("resolvedModel") or row.get("value")
        if not isinstance(model, str):
            continue
        # Request the exact base model without the optional extended context mode.
        model = model.removesuffix("[1m]")
        if len(model) > 120 or not MODEL.fullmatch(model):
            continue
        models.add(model)
        levels = row.get("supportedEffortLevels")
        if row.get("supportsEffort") is False:
            levels = []
        if not isinstance(levels, list):
            continue
        # Duplicate aliases may omit capabilities. Intersect explicit declarations.
        prior = levels_by_model.get(model, EFFORTS)
        levels_by_model[model] = [e for e in prior if e in levels]
    return {model: levels_by_model.get(model, []) for model in sorted(models)}


def window(row, kind, group, now):
    if not isinstance(row, dict):
        raise ValueError
    # Control responses use percentages. Streamed inference events use fractions.
    used = row.get("utilization", row.get("percent"))
    reset = row.get("resets_at")
    if isinstance(reset, str):
        parsed = datetime.fromisoformat(reset)
        reset = parsed.timestamp() if parsed.tzinfo else None
    if (type(used) not in (int, float) or not 0 <= used <= 100
            or type(reset) not in (int, float) or not now < reset <= 253402300799):
        raise ValueError
    return dict(group=group, name=kind, remaining_percent=100-used, reset=reset,
                duration_minutes=300 if kind == "five_hour" else 10080, source=SOURCE)


def allowance(usage, models, now):
    data = usage.get("rate_limits")
    if usage.get("rate_limits_available", True) is not True or not isinstance(data, dict):
        return [], None
    rows = []
    for kind in ("five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet", "seven_day_oauth_apps"):
        if data.get(kind) is not None:
            group = "Claude" if kind in ("five_hour", "seven_day") else "Claude " + kind.removeprefix("seven_day_").title()
            rows.append((kind, group, data[kind]))
    scoped = list(data.get("model_scoped") or [])
    for row in data.get("limits") or []:
        if row["kind"] in ("session", "weekly_all"):
            kind = "five_hour" if row["kind"] == "session" else "seven_day"
            rows.append((kind, "Claude", row))
        elif row["kind"] == "weekly_scoped":
            scoped.append(dict(row, display_name=row["scope"]["model"]["display_name"]))
    for row in scoped:
        name = row["display_name"].lower()
        if "fable" in name:
            continue  # Excluded from the catalog.
        family = next((f for f in ("opus", "haiku", "sonnet") if f in name), "other")
        rows.append(("seven_day_"+family, "Claude "+family.title(), row))
    windows = {}
    for kind, group, row in rows:
        item = window(row, kind, group, now)
        if kind in windows and item != windows[kind]:
            raise ValueError
        windows[kind] = item
    values = list(windows.values())
    if not {"five_hour", "seven_day"} <= windows.keys():
        return values, None
    # The host accounts for allowance per provider. Apply the tightest relevant window.
    applicable = [v for k, v in windows.items() if k not in ("seven_day_opus", "seven_day_sonnet", "seven_day_haiku")
                  or any(k.removeprefix("seven_day_") in model for model in models)]
    return values, (min(v["remaining_percent"] for v in applicable), min(v["reset"] for v in applicable))


def decode(raw):
    replies = {}
    for line in raw.splitlines():
        if not line.strip():
            continue
        msg = json.loads(line)
        if msg["type"] in ("system", "keep_alive"):
            continue
        if msg["type"] != "control_response":
            raise ValueError("Unexpected Claude activity")
        response = msg["response"]
        key = response["request_id"]
        if key not in ("initialize", "get_usage") or key in replies:
            raise ValueError("Unexpected Claude control reply")
        payload = response.get("response")
        replies[key] = payload if response["subtype"] == "success" and isinstance(payload, dict) else {}
    rows=replies.get("initialize", {}).get("models")
    efforts=catalog(rows)
    owner_models=[]
    usage = replies.get("get_usage", {})
    limits = usage.get("rate_limits")
    for data in (usage, limits if isinstance(limits, dict) else {}):
        extra = data.get("extra_usage")
        if (extra is not None and (not isinstance(extra, dict) or extra.get("is_enabled") is not False)
                or any(data.get(k, False) is not False for k in ("isUsingOverage", "is_using_overage", "overage_enabled"))):
            raise PermissionError("Claude extra usage cannot be excluded")
    try:
        windows, quota = allowance(usage, efforts, time.time())
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
        windows, quota = [], None
    empty = usage.get("rate_limits_available") is True and "rate_limits" in usage and limits is None
    # This workspace's owner specified these additional subscription IDs.
    # Never override explicit exclusions, incomplete metadata or native levels.
    if quota and {"claude-haiku-5-5","claude-opus-5-5","claude-sonnet-5-5"}<=efforts.keys():
        reported={str(row.get(key,"")).removesuffix("[1m]").replace(".","-")
                  for row in rows if isinstance(row,dict) for key in ("value","resolvedModel")}
        for family in ("opus","sonnet"):
            model=f"claude-{family}-5-6"
            if model not in reported and not any(m.replace(".","-").startswith(model+"-") for m in efforts):
                owner_models.append(model)
                efforts[model]=["low","medium","high","extra"]
    return dict(models=sorted(efforts),owner_models=owner_models, efforts=efforts, windows=windows, quota=quota,
                retry_empty=bool(efforts) and empty)
