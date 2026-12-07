import json

from lemma.planreview import review_plan
from lemma.proc import Supervisor

CLAUDE = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
CODEX = {"cli": "codex", "model": "gpt-6.2-astra", "effort": "high", "family": "gpt"}
PERSONAS = ("zoom_out", "comprehension", "readiness")


def ok(verdict, cli="codex"):
    return {"cli": cli, "stdout": "notes\nVERDICT: %s\n" % verdict}


def setup(tmp_path, repo, fake_path, monkeypatch, scenario):
    env = fake_path(scenario)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    plan = tmp_path / "plan.md"
    plan.write_text("# Plan\nBuild the PLAN-MARKER widget.\n")
    return plan, env["LEMMA_FAKE_LOG"]


def rows(log):
    with open(log) as f:
        return [json.loads(l) for l in f if l.strip()]


def test_plan_review_skips_lead_family(tmp_path, repo, fake_path, monkeypatch):
    plan, log = setup(tmp_path, repo, fake_path, monkeypatch,
                      [ok("APPROVE"), ok("APPROVE"), ok("APPROVE")])
    slots = {p: [CLAUDE, CODEX] for p in PERSONAS}
    out = tmp_path / "out"
    res = review_plan(plan, repo, "claude", slots, Supervisor(), out)
    assert all(r["cli"] == "codex" for r in rows(log))
    assert {p: res[p]["slot"]["family"] for p in PERSONAS} == {p: "gpt" for p in PERSONAS}
    summary = (out / "summary.md").read_text()
    assert "skipped claude/opus" in summary


def test_plan_review_collects_verdicts_and_summary(tmp_path, repo, fake_path, monkeypatch):
    limited = {"cli": "codex", "exit": 1, "stderr": "429 rate limit exceeded"}
    plan, log = setup(tmp_path, repo, fake_path, monkeypatch,
                      [ok("APPROVE"), limited, limited, ok("CHANGES", "claude"),
                       {"cli": "codex", "stdout": "no verdict line"}, ok("APPROVE")])
    slots = {"zoom_out": [CODEX], "comprehension": [CODEX, CLAUDE], "readiness": [CODEX]}
    out = tmp_path / "out"
    res = review_plan(plan, repo, "gemini", slots, Supervisor(), out, timeout_s=60,
                      backoff_s=0)
    assert {p: res[p]["verdict"] for p in PERSONAS} == {
        "zoom_out": "APPROVE", "comprehension": "CHANGES", "readiness": None}
    assert res["comprehension"]["slot"] == CLAUDE
    for p in PERSONAS:
        assert res[p]["report"] == out / ("%s.md" % p)
        assert res[p]["report"].exists()
    first = rows(log)[0]
    assert "PLAN-MARKER" in first["stdin"]
    assert first["cwd"] == str(repo)
    summary = (out / "summary.md").read_text()
    assert "| Persona | CLI | Model | Effort | Verdict |" in summary
    assert "| comprehension | claude | opus | high | CHANGES |" in summary
    assert "| readiness | codex | gpt-6.2-astra | high | none |" in summary
    assert "comprehension: codex/gpt-6.2-astra -> claude/opus (rate_limited)" in summary
