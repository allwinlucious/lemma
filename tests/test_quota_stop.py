from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

import pytest

from lemma import lineup
from lemma.adapters.base import ModelInfo
from lemma.config import DEFAULTS
from lemma.pipeline import TaskPipeline
from lemma.proc import Supervisor
from lemma.state import StateStore

ALL = ["low", "medium", "high", "xhigh", "max"]
LEAD = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
CODEX = {"cli": "codex", "model": "gpt-6.2-astra", "effort": "high", "family": "gpt"}
CLAUDE = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
AGY = {"cli": "agy", "model": "gemini-4-neon", "effort": "high", "family": "gemini"}


def _model(mid, cli_name, family, tier="strong", efforts=ALL):
    return ModelInfo(mid, cli_name, family, tier, mid, list(efforts))


def _row(v):
    return {"long_agentic": v, "coding": v, "reasoning": v}


SCORES = {"models": {
    "gpt-6.2-astra": _row(95),
    "gpt-6.2-sol": _row(90),
    "claude-opus-5.5": _row(80),
    "gemini-4-neon": _row(70),
    "grok-5": _row(60),
}}

AVAIL = [
    _model("gpt-6.2-astra", "codex", "gpt"),
    _model("gpt-6.2-sol", "codex", "gpt", "mid"),
    _model("claude-opus-5-5", "claude", "claude"),
    _model("gemini-4-neon", "agy", "gemini"),
    _model("grok-5", "cursor", "grok"),
]


def _cfg(**kw):
    c = copy.deepcopy(DEFAULTS)
    c.update(kw)
    return c


def _all_slots(entry):
    for key, section in entry.items():
        if key == "_final":
            yield from section["test_writer"]
        else:
            yield from section["builder"]
            yield from section["test_writer"]
            for slots in section["reviewers"].values():
                yield from slots


@pytest.fixture
def runtime_quota_env(tmp_path_factory, monkeypatch):
    """Install shims that serve both quota.py probes and fakecli.py goldfish runs."""
    fake_cli = Path(__file__).parent / "fakes" / "fakecli.py"

    def setup(quota_state, scenario):
        bindir = tmp_path_factory.mktemp("quota-stop-bin")
        state_path = bindir / "quota_state.json"
        probe_log = bindir / "probes.log"
        scen_path = bindir / "scenario.json"
        fake_log = bindir / "fake.log"
        state_path.write_text(json.dumps(quota_state), encoding="utf-8")
        scen_path.write_text(json.dumps(scenario), encoding="utf-8")

        for name in ("codex", "claude", "agy", "cursor-agent"):
            shim = bindir / name
            shim.write_text(
                f"#!{sys.executable}\n"
                "import json, os, signal, sys\n"
                f"cli = {name!r}\n"
                f"state_path = {str(state_path)!r}\n"
                f"probe_log = {str(probe_log)!r}\n"
                f"scen_path = {str(scen_path)!r}\n"
                f"fake_log = {str(fake_log)!r}\n"
                f"fake_cli = {str(fake_cli)!r}\n"
                "args = sys.argv[1:]\n"
                "is_probe = (\n"
                "    (cli == 'codex' and args[:1] == ['app-server'])\n"
                "    or (cli == 'agy' and args[:2] == ['usage', '--json'])\n"
                "    or (cli == 'claude' and '--output-format' in args\n"
                "        and args[args.index('--output-format') + 1] == 'stream-json')\n"
                ")\n"
                "if is_probe:\n"
                "    with open(probe_log, 'a', encoding='utf-8') as pf:\n"
                "        pf.write(cli + '\\n')\n"
                "    cfg = json.load(open(state_path, encoding='utf-8')).get(cli, {})\n"
                "    if cfg.get('fail'):\n"
                "        sys.stderr.write('probe failed\\n')\n"
                "        sys.exit(1)\n"
                "    if cli == 'codex':\n"
                "        req1 = json.loads(sys.stdin.readline())\n"
                "        print(json.dumps({'jsonrpc': '2.0', 'id': req1['id'], 'result': {}}), flush=True)\n"
                "        sys.stdin.readline()\n"
                "        req2 = json.loads(sys.stdin.readline())\n"
                "        used = cfg.get('used', 20)\n"
                "        limits = {\n"
                "            'primary': {'usedPercent': used, 'windowDurationMins': 300, 'resetsAt': 1796685600},\n"
                "            'secondary': {'usedPercent': 10, 'windowDurationMins': 10080, 'resetsAt': 1797069600},\n"
                "        }\n"
                "        print(json.dumps({'jsonrpc': '2.0', 'id': req2['id'], 'result': {'rateLimits': limits}}), flush=True)\n"
                "        signal.pause()\n"
                "    elif cli == 'agy':\n"
                "        left = 100 - cfg.get('used', 20)\n"
                "        body = f'Gemini Models\\t5h\\t{left}%\\t2026-12-12T20:00:00Z\\n'\n"
                "        print(json.dumps({'result': {'response': body}}))\n"
                "        sys.exit(0)\n"
                "    elif cli == 'claude':\n"
                "        if cfg.get('unknown'):\n"
                "            print(json.dumps({'type': 'result', 'result': 'ok'}))\n"
                "            sys.exit(0)\n"
                "        util = cfg.get('used', 20) / 100.0\n"
                "        ev = {'type': 'rate_limit_event', 'rate_limit_info': {'unifiedWindows': {\n"
                "            'five_hour': {'utilization': util, 'resetsAt': 1796685600},\n"
                "        }}}\n"
                "        print(json.dumps(ev))\n"
                "        print(json.dumps({'type': 'result', 'result': 'ok'}))\n"
                "        sys.exit(0)\n"
                "os.environ['LEMMA_FAKE_SCENARIO'] = scen_path\n"
                "os.environ['LEMMA_FAKE_LOG'] = fake_log\n"
                "os.execv(sys.executable, [sys.executable, fake_cli, sys.argv[0], *args])\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)

        monkeypatch.setenv("PATH", "%s:%s" % (bindir, os.environ["PATH"]))

        def set_quota(new_state):
            state_path.write_text(json.dumps(new_state), encoding="utf-8")

        def probes():
            return probe_log.read_text(encoding="utf-8").splitlines() if probe_log.exists() else []

        def launches():
            if not fake_log.exists():
                return []
            return [json.loads(line)["cli"] for line in fake_log.read_text(encoding="utf-8").splitlines()]

        return set_quota, probes, launches

    return setup


def test_lineup_skips_cli_at_or_over_stop():
    """R5: Lineup skips every slot of a listed CLI with used >= threshold in any quota group, with a note."""
    tasks = [{"id": "T1", "risk": "routine"}]

    # Exact threshold (left=20 -> 80% used == 80% stop) and above threshold (left=15 -> 85% used),
    # even when pinned: every codex slot across all roles and _final is skipped with a note.
    for left in (20, 15):
        res = lineup.propose(
            tasks, LEAD, AVAIL, SCORES,
            _cfg(quota_stop={"codex": 80}, pin={"builder": ["gpt-6.2-astra"]}),
            lambda cli_name, role: True,
            quota={"codex": {"all": {"left": left, "window": "5h", "resets_at": 1796685600}}},
        )
        assert all(s["cli"] != "codex" for s in _all_slots(res["lineup"])), left
        assert any("codex" in n.lower() and "80" in n for n in res["notes"]), res["notes"]

    # Just below threshold (left=21 -> 79% used < 80% stop): codex remains eligible and wins by score.
    below = lineup.propose(
        tasks, LEAD, AVAIL, SCORES,
        _cfg(quota_stop={"codex": 80}),
        lambda cli_name, role: True,
        quota={"codex": {"all": {"left": 21, "window": "5h", "resets_at": 1796685600}}},
    )
    assert below["lineup"]["T1"]["builder"][0]["cli"] == "codex"

    # Multi-group CLI (agy): used >= threshold in ANY quota group skips all agy slots.
    multi = lineup.propose(
        tasks, LEAD, AVAIL, SCORES,
        _cfg(quota_stop={"agy": 80}),
        lambda cli_name, role: True,
        quota={"agy": {
            "Gemini Models": {"left": 95, "window": "5h", "resets_at": 1796685600},
            "Claude and GPT models": {"left": 20, "window": "7d", "resets_at": 1797069600},
        }},
    )
    assert all(s["cli"] != "agy" for s in _all_slots(multi["lineup"]))
    assert any("agy" in n.lower() and "80" in n for n in multi["notes"]), multi["notes"]


def test_runtime_probe_skips_slot_over_stop_with_note(make_manifest, repo, tmp_path,
                                                      runtime_quota_env):
    """R5: Before each launch of a listed CLI, runtime re-probes quota and skips at/over threshold with exact task note."""
    cfg_file = repo / ".lemma" / "config.json"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(json.dumps({"quota_stop": {"codex": 80}}), encoding="utf-8")

    set_quota, probes, launches = runtime_quota_env(
        {"codex": {"used": 50}},
        [
            {"cli": "codex", "stdout": "built on T1"},
            {"cli": "claude", "stdout": "built on T2"},
            {"cli": "claude", "stdout": "built at 80"},
        ],
    )

    manifest = make_manifest(repo=str(repo), run_id="run-quota-stop")
    manifest["tasks"].append(dict(manifest["tasks"][0], id="T2"))
    manifest["lineup"]["T2"] = manifest["lineup"]["T1"]
    run_dir = tmp_path / "run-quota-stop"
    store = StateStore(run_dir)
    store.init(manifest, "hash")
    for tid in ("T1", "T2"):
        (run_dir / "tasks" / tid).mkdir(parents=True)
    pipe = TaskPipeline(manifest, store, Supervisor(), run_dir, backoff_s=0)

    # T1: 50% used < 80% stop -> codex launches normally.
    _, chosen_t1 = pipe.call_slot("T1", "builder", None, [CODEX, CLAUDE], repo, "build", ())
    assert chosen_t1 == CODEX
    assert store.load()["tasks"]["T1"]["notes"] == []

    # Quota rises to 81% used before T2 -> re-probed before launch, codex skipped without launching,
    # falls back to claude with exact task note.
    set_quota({"codex": {"used": 81}})
    _, chosen_t2 = pipe.call_slot("T2", "builder", None, [CODEX, CLAUDE], repo, "build", ())
    assert chosen_t2 == CLAUDE
    assert "codex skipped: 81% used, stop at 80%" in store.load()["tasks"]["T2"]["notes"]
    assert launches() == ["codex", "claude"]
    assert probes().count("codex") >= 2

    # Exact threshold (80% used == 80% stop) in a fresh run also skips with note.
    set_quota({"codex": {"used": 80}})
    m_eq = make_manifest(repo=str(repo), run_id="run-quota-eq")
    rd_eq = tmp_path / "run-quota-eq"
    store_eq = StateStore(rd_eq)
    store_eq.init(m_eq, "hash")
    (rd_eq / "tasks" / "T1").mkdir(parents=True)
    pipe_eq = TaskPipeline(m_eq, store_eq, Supervisor(), rd_eq, backoff_s=0)
    _, chosen_eq = pipe_eq.call_slot("T1", "builder", None, [CODEX, CLAUDE], repo, "build", ())
    assert chosen_eq == CLAUDE
    assert "codex skipped: 80% used, stop at 80%" in store_eq.load()["tasks"]["T1"]["notes"]
    assert launches() == ["codex", "claude", "claude"]


def test_probe_failure_does_not_block(make_manifest, repo, tmp_path, runtime_quota_env):
    """R5: Failed or unknown quota probes do not block the slot at lineup or runtime."""
    # Lineup: error reading on codex and unknown {} reading on claude do not block; agy over stop is skipped.
    res = lineup.propose(
        [{"id": "T1", "risk": "routine"}], LEAD, AVAIL, SCORES,
        _cfg(lead_reviews=True, lead_writes=True,
             quota_stop={"codex": 80, "claude": 80, "agy": 80}),
        lambda cli_name, role: True,
        quota={
            "codex": {"error": "quota probe exited with status 1"},
            "claude": {},
            "agy": {"Gemini Models": {"left": 10, "window": "5h", "resets_at": 1796685600}},
        },
    )
    assert res["lineup"]["T1"]["builder"][0]["cli"] == "codex"
    assert res["lineup"]["T1"]["reviewers"]["requirements_logic"][0]["cli"] == "claude"
    assert all(s["cli"] != "agy" for s in _all_slots(res["lineup"]))

    # Runtime: codex probe fails (exit 1) and claude probe returns unknown (no rate_limit_event);
    # both probes run, and neither slot is blocked.
    cfg_file = repo / ".lemma" / "config.json"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(json.dumps({"quota_stop": {"codex": 80, "claude": 80}}), encoding="utf-8")

    _, probes, launches = runtime_quota_env(
        {"codex": {"fail": True}, "claude": {"unknown": True}},
        [
            {"cli": "codex", "stdout": "codex ran"},
            {"cli": "claude", "stdout": "claude ran"},
        ],
    )

    manifest = make_manifest(repo=str(repo), run_id="run-probe-fail")
    run_dir = tmp_path / "run-probe-fail"
    store = StateStore(run_dir)
    store.init(manifest, "hash")
    (run_dir / "tasks" / "T1").mkdir(parents=True)
    pipe = TaskPipeline(manifest, store, Supervisor(), run_dir, backoff_s=0)

    _, chosen_codex = pipe.call_slot("T1", "builder", None, [CODEX, CLAUDE], repo, "build", ())
    _, chosen_claude = pipe.call_slot("T1", "reviewer", "tests_ci", [CLAUDE], repo, "review", ())
    assert chosen_codex == CODEX
    assert chosen_claude == CLAUDE
    assert probes() == ["codex", "claude"]
    assert launches() == ["codex", "claude"]
    assert store.load()["tasks"]["T1"]["notes"] == []


def test_unlisted_cli_not_probed(make_manifest, repo, tmp_path, runtime_quota_env):
    """R5: Unlisted CLIs are not blocked at lineup and are never quota-probed during a run."""
    # Lineup: unlisted codex with 95% used (left=5) is not skipped when quota_stop only lists agy.
    res = lineup.propose(
        [{"id": "T1", "risk": "routine"}], LEAD, AVAIL, SCORES,
        _cfg(quota_stop={"agy": 80}),
        lambda cli_name, role: True,
        quota={
            "codex": {"all": {"left": 5, "window": "5h", "resets_at": 1796685600}},
            "agy": {"Gemini Models": {"left": 90, "window": "5h", "resets_at": 1796685600}},
        },
    )
    assert res["lineup"]["T1"]["builder"][0]["cli"] == "codex"

    # Runtime: user config lists only agy; codex and claude have 95% used in quota state,
    # yet neither is probed and both run as before, while listed agy IS probed.
    user_cfg = Path(os.environ["XDG_CONFIG_HOME"]) / "lemma" / "config.json"
    user_cfg.parent.mkdir(parents=True, exist_ok=True)
    user_cfg.write_text(json.dumps({"quota_stop": {"agy": 80}}), encoding="utf-8")

    _, probes, launches = runtime_quota_env(
        {"codex": {"used": 95}, "claude": {"used": 95}, "agy": {"used": 10}},
        [
            {"cli": "codex", "stdout": "built"},
            {"cli": "claude", "stdout": "wrote tests"},
            {"cli": "agy", "stdout": "reviewed"},
        ],
    )

    manifest = make_manifest(repo=str(repo), run_id="run-unlisted")
    run_dir = tmp_path / "run-unlisted"
    store = StateStore(run_dir)
    store.init(manifest, "hash")
    (run_dir / "tasks" / "T1").mkdir(parents=True)
    pipe = TaskPipeline(manifest, store, Supervisor(), run_dir, backoff_s=0)

    assert pipe.call_slot("T1", "builder", None, [CODEX], repo, "build", ())[1] == CODEX
    assert pipe.call_slot("T1", "test_writer", None, [CLAUDE], repo, "tests", ())[1] == CLAUDE
    assert pipe.call_slot("T1", "reviewer", "tests_ci", [AGY], repo, "review", ())[1] == AGY
    assert probes() == ["agy"]
    assert launches() == ["codex", "claude", "agy"]
    assert store.load()["tasks"]["T1"]["notes"] == []
