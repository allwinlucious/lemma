from __future__ import annotations

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from lemma.adapters import get_adapter
from lemma.adapters.base import RunStatus, classify_status
from lemma.config import DEFAULTS
from lemma.lineup import propose
from lemma.pipeline import TaskPipeline
from lemma.proc import Result
from lemma.reviewkit import run_persona, write_summary
from lemma.slots import call_with_fallback, distant_reset
from lemma.state import StateStore


CLAUDE = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
CODEX = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}


class ReviewFixes(TestCase):
    def test_lineup_runs_advertised_bare_agy_model(self):
        agy = get_adapter("agy")
        listing = Path(__file__).parent / "fixtures" / "discovery" / "agy_models.txt"
        sup = Mock()
        sup.run.return_value = Result(0, listing.read_text(), "", False, 0.1)
        models = agy.models(sup)
        argon = next(model for model in models if model.id == "gemini-pro-orchestrator-argon")
        self.assertEqual(argon.efforts, [])
        claude = get_adapter("claude").make_model("opus", "opus", ["high"])
        lineup = propose([{"id": "T1", "risk": "routine", "panel": []}], CLAUDE,
                         [claude, argon], {"models": {}}, DEFAULTS,
                         lambda cli, role: get_adapter(cli).can_enforce(role))
        slot = lineup["lineup"]["T1"]["reviewers"]["requirements_logic"][0]
        argv, _ = agy.argv("reviewer", slot, Path("/w"), "p", Path("/o"), 60)
        self.assertEqual(argv[argv.index("--model") + 1], argon.id)

    def test_quota_reference_in_failed_project_output(self):
        message = 'AssertionError: expected "insufficient_quota"'
        for stdout, stderr, output in [(message, "boom", None), ("", message, None),
                                       ("progress", "boom", message),
                                       ("progress\ninsufficient_quota\n1 failed", "boom", None)]:
            with self.subTest(stdout=stdout, stderr=stderr, output=output):
                result = Result(1, stdout, stderr, False, 0.1)
                self.assertEqual(classify_status(result, output), RunStatus.ERROR)

    def test_oauth_expiration_notice_on_stdout(self):
        message = "OAuth token has expired · Please run /login"
        result = Result(1, "Starting\r\n" + message + "\r\n", "", False, 0.1)
        self.assertEqual(classify_status(result), RunStatus.AUTH_ERROR)

    def test_dated_reset_uses_the_advertised_calendar_day(self):
        now = datetime(2026, 12, 7, 16, 5)
        message = "Try again at Dec 9th, 2026 3:05 PM."
        self.assertTrue(distant_reset(message, 47 * 3600 - 1, now))
        self.assertFalse(distant_reset(message, 47 * 3600, now))
        self.assertFalse(distant_reset("Try again at Dec 6, 2026 3:05 PM.", 60, now))
        self.assertFalse(distant_reset("Try again at Feb 30th, 2027 3:05 PM.", 60, now))

    def test_dated_reset_keeps_both_outputs_and_records_later_swap(self):
        message = "You've hit your usage limit. Try again at Dec 9th, 2026 3:05 PM."
        calls = []

        def run(argv, *args, **kwargs):
            calls.append(argv[0])
            if argv[0] == "codex":
                Path(argv[argv.index("-o") + 1]).write_text(message)
                return Result(1, "progress", "diagnostic", False, 0.1)
            return Result(0, "review complete", "", False, 0.1)

        with TemporaryDirectory() as temp, patch("lemma.slots.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 7, 16, 5)
            cwd = Path(temp)
            manifest = {"repo": temp, "run_id": "quota", "tasks": [{"id": "T1"}, {"id": "T2"}]}
            store = StateStore(cwd / "run")
            store.init(manifest, "hash")
            pipeline = TaskPipeline(manifest, store, Mock(run=run), store.run_dir, backoff_s=0)
            other_codex = dict(CODEX, model="gpt-b")
            for task, slot in [("T1", CODEX), ("T2", other_codex)]:
                _, chosen = pipeline.call_slot(task, "reviewer", "tests_ci", [slot, CLAUDE],
                                               cwd, "review", None)
                self.assertEqual(chosen, CLAUDE)

            self.assertEqual(calls, ["codex", "claude", "claude"])
            state = store.load()
            first, = state["tasks"]["T1"]["swaps"]
            name, = first["logs"]
            log = store.run_dir / "tasks" / "T1" / name
            self.assertEqual(log.read_text(), f"stdout:\nprogress\n{message}\nstderr:\ndiagnostic\n")
            self.assertTrue(any(name in event["message"] for event in state["events"]))
            later, = state["tasks"]["T2"]["swaps"]
            self.assertEqual(later, {"role": "reviewer", "persona": "tests_ci", "from": other_codex,
                                     "to": CLAUDE, "reason": "unavailable"})

    def test_credit_refusal_records_later_model_swap(self):
        denied = dict(CLAUDE, model="fable")
        sup = Mock()
        sup.run.side_effect = [Result(0, text, "", False, 0.1) for text in
                               ("Model requires usage credits.", "first review", "second review")]
        unavailable, swaps = set(), []
        with TemporaryDirectory() as temp:
            for _ in range(2):
                _, chosen = call_with_fallback(sup, "reviewer", "tests_ci", [denied, CLAUDE],
                                               Path(temp), "review", 60, [], 0,
                                               record=swaps.append, unavailable=unavailable)
                self.assertEqual(chosen, CLAUDE)
        self.assertEqual(sup.run.call_count, 3)
        self.assertEqual(swaps, [{"role": "reviewer", "persona": "tests_ci", "from": denied,
                                  "to": CLAUDE, "reason": "unavailable"}] * 2)

    def test_family_skip_note_is_written_once_across_verdict_retries(self):
        sup = Mock()
        sup.run.side_effect = [Result(0, text, "", False, 0.1)
                               for text in ("missing verdict", "VERDICT: APPROVE")]
        with TemporaryDirectory() as temp:
            cwd = Path(temp)
            notes = []
            result = run_persona(sup, "plan_reviewer", "readiness", [CODEX, CLAUDE], cwd,
                                 "plan", 60, [CODEX["family"]], cwd, notes)
            summary = write_summary(cwd, "Plan review", {"readiness": result}, notes).read_text()
        self.assertEqual(result["verdict"], "APPROVE")
        self.assertEqual(sup.run.call_count, 2)
        self.assertEqual(summary.count("skipped codex/gpt-a (family gpt excluded)"), 1)
