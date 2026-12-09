"""Planning-time quota readings from each CLI's account or model group."""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from select import select

from lemma import NAME, VERSION
from lemma.envpolicy import goldfish_env
from lemma.proc import GRACE_S, Supervisor

CLAUDE_PROBE_MODEL = "haiku"
CREDIT_DENIAL = "requires usage credits"
_PROBE_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError)


def group_for(cli: str, model_id: str) -> str:
    if cli == "agy":
        if model_id.startswith("gemini-"):
            return "Gemini Models"
        if model_id.startswith(("claude-", "gpt-")):
            return "Claude and GPT models"
    return "all"


def _reading(left, window, reset):
    if type(left) not in (int, float) or not 0 <= left <= 100:
        raise ValueError("invalid remaining quota percentage")
    return {"left": left, "window": window, "resets_at": reset}


def _left_from_usage(used, limit):
    if type(used) not in (int, float) or used < 0 or (
        isinstance(used, float) and not math.isfinite(used)
    ):
        raise ValueError("invalid quota usage")
    return 0 if used >= limit else 100 * (limit - used) / limit


def _run(sup, cli, *args):
    return sup.run([cli, *args], Path.cwd(), 30 - 2 * GRACE_S,
                   env=goldfish_env(cli), replace_env=True)


def _stdout(result):
    if result.timed_out:
        raise TimeoutError("quota probe timed out")
    if result.exit_code:
        raise ValueError("quota probe exited with status %s" % result.exit_code)
    return result.stdout


def _agy(sup):
    response = json.loads(_stdout(_run(sup, "agy", "usage", "--json")))["result"]["response"]
    groups = {}
    unused = {}
    for line in response.splitlines():
        fields = line.strip().split("\t")
        if len(fields) != 4 or fields[1] not in ("5h", "7d"):
            continue
        group, window, percent, reset = fields
        if not percent.endswith("%"):
            raise ValueError("agy quota percentage missing %")
        reading = _reading(float(percent[:-1]), window, reset)
        if reset.startswith("1970-"):
            unused.setdefault(group, _reading(100, window, None))
        elif group not in groups or reading["left"] < groups[group]["left"]:
            groups[group] = reading
    if not groups and not unused:
        raise ValueError("agy returned no 5h or 7d quota rows")
    return {**unused, **groups}


def _claude(sup):
    result = _run(sup, "claude", "-p", "reply ok", "--model", CLAUDE_PROBE_MODEL,
                  "--output-format", "stream-json", "--verbose", "--setting-sources", "",
                  "--strict-mcp-config", "--tools", "")
    if result.timed_out:
        raise TimeoutError("quota probe timed out")
    if any(CREDIT_DENIAL in stream.lower() for stream in (result.stdout, result.stderr)):
        return {"error": "%s %s" % (CLAUDE_PROBE_MODEL, CREDIT_DENIAL)}
    info = {}
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
    windows = info.get("unifiedWindows") or {}
    readings = []
    for key, window in (("five_hour", "5h"), ("seven_day", "7d")):
        if windows.get(key) is not None:
            data = windows[key]
            left = _left_from_usage(data["utilization"], 1)
            readings.append(_reading(left, window, data.get("resetsAt")))
    if readings:
        return {"all": min(readings, key=lambda r: r["left"])}
    _stdout(result)  # A nonzero exit is an error when it provided no reading.
    return {}


def _rpc_messages(stdout, deadline):
    pending = b""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select([stdout], [], [], remaining)[0]:
            raise TimeoutError("codex quota probe timed out")
        chunk = os.read(stdout.fileno(), 65536)
        if not chunk:
            raise ValueError("codex app-server closed before replying")
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            if line.strip():
                yield json.loads(line)


def _codex_sessions():
    now = time.time()
    sessions = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "sessions"
    files = sorted(((path.stat().st_mtime, path) for path in sessions.rglob("*.jsonl")),
                   key=lambda item: item[0], reverse=True)
    for modified, path in files:
        if modified < now - 7 * 86400:
            break
        limits = None
        with path.open(encoding="utf-8") as stream:
            # Keep the last record without loading the session into memory.
            for line in stream:
                record = json.loads(line).get("payload", {}).get("rate_limits")
                if record is not None:
                    limits = record
        if limits is None:
            continue
        readings = []
        for key, window in (("primary", "5h"), ("secondary", "7d")):
            data = limits.get(key)
            if data is not None:
                left = _left_from_usage(data["used_percent"], 100)
                reset = data["resets_at"]
                if type(reset) not in (int, float) or not math.isfinite(reset):
                    raise ValueError("invalid quota reset time")
                readings.append(_reading(100 if reset < now else left, window, reset))
        if not readings:
            raise ValueError("codex session has no quota window")
        return {"all": min(readings, key=lambda r: r["left"])}


def _codex_app_server(sup):
    deadline = time.monotonic() + 30 - GRACE_S
    with sup.piped(["codex", "app-server"], Path.cwd(), goldfish_env("codex")) as proc:
        messages = _rpc_messages(proc.stdout, deadline)

        def send(method, **fields):
            message = dict(jsonrpc="2.0", method=method, **fields)
            proc.stdin.write(json.dumps(message).encode() + b"\n")
            proc.stdin.flush()

        def reply(request_id):
            for message in messages:
                if message.get("id") == request_id:
                    if "error" in message:
                        raise ValueError("codex app-server rejected request %s" % request_id)
                    return message["result"]

        send("initialize", id=1, params={"clientInfo": {"name": NAME, "version": VERSION}})
        reply(1)
        send("initialized")
        send("account/rateLimits/read", id=2)
        limits = reply(2)["rateLimits"]
    readings = []
    for key in ("primary", "secondary"):
        data = limits.get(key)
        if data is not None:
            window = {300: "5h", 10080: "7d"}.get(data.get("windowDurationMins"))
            if window:
                left = _left_from_usage(data["usedPercent"], 100)
                readings.append(_reading(left, window, data.get("resetsAt")))
    if not readings:
        raise ValueError("codex returned no 5h or 7d quota window")
    return {"all": min(readings, key=lambda r: r["left"])}


def _codex(sup):
    try:
        return _codex_app_server(sup)
    except _PROBE_ERRORS:
        try:
            reading = _codex_sessions()
            if reading:
                return reading
        except _PROBE_ERRORS:
            pass
        raise  # Keep the live probe error if the session fallback is unusable.


def read_quota(sup: Supervisor, clis) -> dict:
    probes = {"agy": _agy, "claude": _claude, "codex": _codex}
    out = {}
    for cli in dict.fromkeys(clis):
        probe = probes.get(cli)
        try:
            out[cli] = probe(sup) if probe else {}
        except _PROBE_ERRORS as error:
            out[cli] = {"error": str(error)}
    return out


def stop_note(cli: str, readings: dict, thresholds: dict) -> str:
    """Explain a quota stop; unknown or failed readings remain eligible."""
    if cli not in thresholds or "error" in readings:
        return ""
    used = [100 - r["left"] for r in readings.values()
            if isinstance(r, dict) and type(r.get("left")) in (int, float)
            and 0 <= r["left"] <= 100]
    if used and max(used) >= thresholds[cli]:
        return "%s skipped: %g%% used, stop at %g%%" % (cli, max(used), thresholds[cli])
    return ""
