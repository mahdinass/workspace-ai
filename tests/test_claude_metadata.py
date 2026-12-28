"""Synthetic Claude Code control replies only. Never launch a CLI."""
import json
import time
from datetime import datetime, timezone

import pytest

from workspace_ai import claude_metadata as metadata, intelligence, providers

OPUS, HAIKU, SONNET = "claude-opus-5-5", "claude-haiku-4-5-20251001", "claude-sonnet-5-5"


def reply(key, data):
    return json.dumps(dict(type="control_response", response=dict(
        request_id=key, subtype="success", response=data))).encode()+b"\n"


def limits(remaining=60):
    now = int(time.time())
    return dict(five_hour=dict(utilization=100-remaining, resets_at=now+300),
                seven_day=dict(utilization=12.5, resets_at=datetime.fromtimestamp(now+3000, timezone.utc).isoformat()))


def frames(data, **extra):
    rows = [
        dict(value="default", resolvedModel=OPUS+"[1m]", supportsEffort=True, supportedEffortLevels=["high", "max"]),
        dict(value="opus", resolvedModel=OPUS),
        dict(value=SONNET, supportsEffort=False, supportedEffortLevels=["high"]),
        dict(value="haiku", resolvedModel=HAIKU, supportedEffortLevels=["low"]),
        dict(value="opus"), dict(value="default"), dict(value="claude-fable-5"),
        dict(value="claude-opus-5-fast"), dict(value="claude-sonnet-5", hidden=True),
        dict(value="claude-haiku-5", resolvedModel="external"), dict(value="not-claude-4")]
    return (b'{"type":"system","subtype":"init"}\n'
            +reply("initialize", dict(models=rows, account={"email":"fake@example.invalid"}))
            +reply("get_usage", dict(rate_limits_available=True, rate_limits=data, **extra)))


def test_controls_and_redaction(monkeypatch):
    def probe(path, name, *, binding):
        assert name == "claude" and binding
        return dict(signed_in=True, account="fixture-binding", version="fixture", subscription="Max")

    def run(args, data, folder, timeout, env, reply):
        assert args[0] == "fixture" and folder == providers.STATE and timeout <= 45
        assert {"--restricted","--safe-mode","--strict-mcp-config","--disable-slash-commands",
                "--no-session-persistence","--verbose"} <= set(args)
        for key, value in [("--input-format","stream-json"), ("--output-format","stream-json"),
                           ("--tools",""), ("--setting-sources",""), ("--permission-mode","dontAsk")]:
            assert args[args.index(key)+1] == value
        assert json.loads(args[args.index("--settings")+1])["disableAllHooks"]
        raw = frames(limits())
        system, init, usage = raw.splitlines()
        assert reply(system) is None
        assert [json.loads(data),json.loads(reply(init))] == [
            dict(type="control_request", request_id="initialize", request=dict(subtype="initialize")),
            dict(type="control_request", request_id="get_usage", request=dict(subtype="get_usage", skip_behaviors=True))]
        assert reply(usage) == b""
        return 0, raw

    monkeypatch.setattr(providers, "absolute", lambda name:"fixture")
    monkeypatch.setattr(providers, "probe", probe)
    monkeypatch.setattr(providers, "run", run)
    info = providers.inspect_provider("claude", binding=True)
    assert info["models"] == sorted([HAIKU, OPUS, SONNET])
    assert info["efforts"] == {OPUS:["high"], HAIKU:["low"], SONNET:[]}
    assert info["quota"] == (60, info["windows"][0]["reset"])
    assert "fake@" not in json.dumps(info)
    report = intelligence.collect("claude")
    assert report["plan"] == "Max" and report["health"] == "available"
    assert [w["remaining_percent"] for w in report["windows"]] == [60,87.5]
    assert "fixture-binding" not in json.dumps(report)
    assert "account" not in providers.inspect_provider("claude")
    monkeypatch.setattr(providers, "run", lambda *a,**kw:(1, frames(limits())))
    assert providers.inspect_provider("claude")["quota"] is None
    probes = iter([probe(None,"claude",binding=True),dict(probe(None,"claude",binding=True),account="changed")])
    monkeypatch.setattr(providers, "probe", lambda *a,**kw:next(probes))
    with pytest.raises(PermissionError):
        providers.inspect_provider("claude", binding=True)


@pytest.mark.parametrize("value", [None,-1,101,"40",False,float("nan"),float("inf")])
def test_unverified_usage(value):
    data = limits()
    data["five_hour"]["utilization"] = value
    result = metadata.decode(frames(data))
    assert result["models"] and result["quota"] is None


@pytest.mark.parametrize("value", [None,0,"2032-01-01",True,float("inf"),10**13])
def test_unverified_reset(value):
    data = limits()
    data["seven_day"]["resets_at"] = value
    assert metadata.decode(frames(data))["quota"] is None


def test_unavailable_and_scope():
    assert metadata.decode(frames(None))["quota"] is None
    assert metadata.decode(frames(dict(five_hour=limits()["five_hour"])))["quota"] is None
    assert metadata.decode(frames(limits(0)))["quota"][0] == 0
    assert metadata.decode(frames(limits(99.5)))["quota"][0] == 87.5
    data = limits()
    data.update(seven_day_opus=None, model_scoped=[dict(display_name="Fable",utilization=100,resets_at=time.time()+90),
                                                  dict(display_name="Opus",utilization=85,resets_at=time.time()+120)])
    assert metadata.decode(frames(data))["quota"] == (15, data["model_scoped"][1]["resets_at"])
    data.update(seven_day_opus=dict(utilization=10,resets_at=time.time()+90))
    assert metadata.decode(frames(data))["quota"] is None
    rows = [dict(kind="session",percent=30,resets_at=time.time()+300),
            dict(kind="weekly_all",percent=70,resets_at=time.time()+900)]
    assert metadata.decode(frames(dict(limits=rows)))["quota"][0] == 30


def test_owner_subscription_catalog():
    rows=[dict(value="claude-"+family+"-5-5",supportedEffortLevels=["low","medium","high","extra"])
          for family in ("haiku","opus","sonnet")]
    def read():
        return metadata.decode(reply("initialize",dict(models=rows))+reply("get_usage",dict(rate_limits=limits())))
    info=read()
    assert len(info["models"])==5
    assert info["owner_models"]==["claude-opus-5-6","claude-sonnet-5-6"]
    rows.append(dict(value="claude-opus-5-6",hidden=True))
    rows.append(dict(value="claude-sonnet-5-6",supportedEffortLevels=["low"]))
    assert not read()["owner_models"]
    assert "claude-opus-5-6" not in read()["models"]
    assert read()["efforts"]["claude-sonnet-5-6"]==["low"]


def test_gemini_pro_catalog():
    expected=[family+"-"+level for family in ("gemini-helium","gemini-4-neon")
              for level in ("low","medium","high")]
    pool=expected+["gemini-4-neon-xhigh","gemini-helium-xhigh","gemini-pro-orchestrator",
                   "gemini-4-carbon-medium","gemini-4-hydrogen-high","gemini-pro-orchestrator-neon"]
    assert list(filter(providers.gemini_pro,pool))==expected


def test_claude_56_native_effort_catalog():
    models=["claude-opus-5-6","claude-sonnet-5-6","claude-opus-5.6"]
    levels=["low","medium","high","extra"]
    assert metadata.catalog([dict(value=model,supportedEffortLevels=levels) for model in models])=={
        model:levels for model in models}


def test_aliases_do_not_expand_effort_or_model_support():
    assert metadata.catalog([dict(value=OPUS, supportsEffort=False),
                             dict(value="opus", resolvedModel=OPUS, supportedEffortLevels=["high"]),
                             dict(value=HAIKU),dict(value=SONNET+"[other]")]) == {OPUS:[],HAIKU:[]}


def test_control_integrity_and_spending():
    for invalid in (reply("initialize", {}),reply("other", {}),b'{"type":"user"}',b"unknown"):
        with pytest.raises(ValueError):
            metadata.decode(frames(limits())+invalid)
    with pytest.raises(PermissionError):
        metadata.decode(frames(dict(limits(), extra_usage=dict(is_enabled=True))))
    with pytest.raises(PermissionError):
        metadata.decode(frames(limits(), isUsingOverage=True))
    usage = reply("get_usage", dict(rate_limits_available=False, rate_limits=limits()))
    assert metadata.decode(usage)["quota"] is None


def test_nested_streamed_windows_use_fractions():
    rows = intelligence.claude_windows(dict(rateLimitType="five_hour", unifiedWindows=dict(
        five_hour=dict(utilization=.03,resetsAt=123), seven_day=dict(utilization=.45,resetsAt=456))))
    assert [(w["remaining_percent"],w["reset"]) for w in rows] == [(97,123),(55,456)]


@pytest.mark.parametrize("first,second,expected,calls", [
    (None,60,60,2), (None,None,None,2), (0,60,0,1), ("invalid",60,None,1),
])
def test_empty_snapshot_retry(monkeypatch, first, second, expected, calls):
    monkeypatch.setattr(providers, "absolute", lambda name:"fixture")
    monkeypatch.setattr(providers, "probe", lambda *a,**kw:dict(signed_in=True,account="fixture",version="test"))
    monkeypatch.setattr(providers.time, "sleep", lambda seconds:None)
    readings = iter([first,second])
    seen = []
    def run(args, data, folder, timeout, env, reply):
        seen.append(reply)
        assert data == metadata.INITIALIZE and 0 < timeout <= 30
        assert "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" not in env
        assert providers.environment()["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"]=="1"
        for key in ("DISABLE_TELEMETRY","DO_NOT_TRACK","DISABLE_ERROR_REPORTING","DISABLE_AUTOUPDATER",
                    "DISABLE_FEEDBACK_COMMAND","CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY"):
            assert env[key]=="1"
        value = next(readings)
        return 0, frames(None if value is None else {} if value=="invalid" else limits(value))
    monkeypatch.setattr(providers, "run", run)
    info = providers.inspect_provider("claude", binding=True)
    assert info["models"] and len(set(seen)) == calls
    assert (info.get("usage_status")=="empty") == (first is None and second is None)
    if info.get("usage_status")=="empty":
        report=intelligence.claude_report(info)
        assert report["health"]=="partial" and "no usage limits" in report["note"]
    assert (info["quota"][0] if info["quota"] else None) == expected


def test_job_pipe_handshake(tmp_path):
    import sys
    from workspace_ai.process import run
    # A real, isolated child with a synthetic protocol. It must receive one
    # control at a time, then see EOF only after answering both requests.
    child = """
import json,sys,time
for expected in ('initialize','get_usage'):
    message = json.loads(input())
    assert message['request']['subtype'] == expected
    time.sleep(.05)
    print(json.dumps(dict(type='control_response',response=dict(
          request_id=expected,subtype='success',response={}))),flush=True)
assert not sys.stdin.read()
"""
    code, raw = run([sys.executable, "-I", "-B", "-c", child], metadata.INITIALIZE,
                    tmp_path, 5, reply=metadata.handshake())
    assert code == 0 and len(raw.splitlines()) == 2
    assert metadata.decode(raw)["quota"] is None
    with pytest.raises(ValueError):
        metadata.handshake()(reply("get_usage", {}))
