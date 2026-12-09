from __future__ import annotations

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from lemma.adapters.base import RunStatus, classify_status
from lemma.pipeline import TaskPipeline
from lemma.proc import Result
from lemma.reviewkit import run_persona, write_summary
from lemma.scheduler import Scheduler
from lemma.slots import SlotsExhausted, call_with_fallback
from lemma.state import StateStore


CODEX = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
CLAUDE = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
CREDITS = ("Fable 5.2 requires usage credits. Switch to another model, or manage usage "
           "credits at https://claude.ai/settings/usage?from=cc_cli_limit_message, to continue.")


class ReviewDiagnostics(TestCase):
    def test_rate_limit_diagnostics(self):
        messages = [
            "ERROR: exceeded retry limit, last status: 429 Too Many Requests",
            "Error: exceeded retry limit, last status: 429",
            "API Error: Request rejected (429)",
            "Error: RESOURCE_EXHAUSTED (code 429): quota exceeded",
            "Error: Request rejected (code 429)",
            "Error: upstream returned RESOURCE_EXHAUSTED",
            "Error: upstream returned Too Many Requests",
            "Error: this request hit a rate limit",
            "Error: this request exceeded its quota",
            "API Error: 429 retry later",
            "HTTP 429",
            "HTTP error 429",
            "HTTP status 429",
            "unexpected status 429",
            "Rate limit reached",
            "Too Many Requests",
        ]
        for message in messages:
            for stdout, stderr in ((message, ""), ("", message)):
                with self.subTest(message=message, stream="stdout" if stdout else "stderr"):
                    self.assertEqual(classify_status(Result(1, stdout, stderr, False, 0)),
                                     RunStatus.RATE_LIMITED)

    def test_project_output_is_not_rate_limited(self):
        for message in ("FAILED test_api - 429 Too Many Requests",
                        'AssertionError: expected "rate limit"',
                        'AssertionError: expected "quota"'):
            for stdout, stderr in ((message, ""), ("", message)):
                with self.subTest(message=message, stream="stdout" if stdout else "stderr"):
                    self.assertEqual(classify_status(Result(1, stdout, stderr, False, 0)),
                                     RunStatus.ERROR)

    def test_auth_diagnostics_on_stdout(self):
        for message in ("OAuth token revoked · Please run /login",
                        "API Error: 401 {…} · Please run /login",
                        "ERROR: unexpected status 401 from the API"):
            with self.subTest(message=message):
                result = Result(1, "Starting\n" + message + "\n", "", False, 0)
                self.assertEqual(classify_status(result), RunStatus.AUTH_ERROR)

    def test_failed_output_quoting_credit_notice_is_error(self):
        result = Result(1, "I documented this error:\n" + CREDITS, "", False, 0)
        self.assertEqual(classify_status(result), RunStatus.ERROR)

    def test_reset_time_comes_from_rate_limit_line(self):
        with TemporaryDirectory() as temp, patch("lemma.slots.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 7, 16, 0)
            for unrelated, reset, chosen in (("9:00 PM", "4:10 PM", CODEX),
                                             ("4:10 PM", "9:00 PM", CLAUDE)):
                with self.subTest(unrelated=unrelated, reset=reset):
                    stderr = ("The transcript says to try again at %s.\n"
                              "ERROR: You’ve hit your usage limit. Try again at %s."
                              % (unrelated, reset))
                    sup = Mock()
                    sup.run.side_effect = [Result(1, "", stderr, False, 0),
                                           Result(0, "review complete", "", False, 0)]
                    _, slot = call_with_fallback(sup, "reviewer", None, [CODEX, CLAUDE],
                                                 Path(temp), "review", 1800, [], 0)
                    self.assertEqual(slot, chosen)

    def test_review_summary_uses_last_of_two_failures(self):
        sup = Mock()
        sup.run.side_effect = [Result(1, "", "Please run /login", False, 0),
                               Result(0, CREDITS, "", False, 0)]
        with TemporaryDirectory() as temp:
            cwd, notes = Path(temp), []
            review = run_persona(sup, "plan_reviewer", "readiness", [CODEX, CLAUDE], cwd,
                                 "plan", 60, [], cwd, notes, backoff_s=0)
            summary = write_summary(cwd, "Plan review", {"readiness": review}, notes).read_text()
            self.assertIn("| readiness | - | - | - | failed: unavailable |", summary)
            self.assertEqual(review["report"].read_text(), "failed: unavailable\n")
        self.assertEqual(sup.run.call_count, 2)

    def test_review_keeps_report_when_verdict_retry_fails(self):
        sup = Mock()
        sup.run.side_effect = [Result(0, "First response\n", "", False, 0),
                               Result(1, "Please run /login", "", False, 0)]
        with TemporaryDirectory() as temp:
            cwd, notes = Path(temp), []
            review = run_persona(sup, "plan_reviewer", "readiness", [CLAUDE], cwd,
                                 "plan", 60, [], cwd, notes, backoff_s=0)
            summary = write_summary(cwd, "Plan review", {"readiness": review}, notes).read_text()
            self.assertIn("| readiness | claude | opus | high | failed: auth_error |", summary)
            self.assertEqual(review["report"].read_text(), "First response\n")
        self.assertEqual(sup.run.call_count, 2)

    def test_model_and_cli_exclusions_survive_resume_after_exhaustion(self):
        with TemporaryDirectory() as temp, patch("lemma.slots.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 7, 16, 0)
            cwd = Path(temp)
            manifest = {"repo": temp, "run_id": "quota", "tasks": [{"id": "T1"}, {"id": "T2"}]}
            store = StateStore(cwd / "run")
            store.init(manifest, "hash")
            sup = Mock()
            sup.run.side_effect = [
                Result(0, CREDITS, "", False, 0),
                Result(1, "", "ERROR: You’ve hit your usage limit. Try again at 9:00 PM.", False, 0),
                Result(0, "review complete", "", False, 0),
            ]
            first = TaskPipeline(manifest, store, sup, store.run_dir, backoff_s=0)
            with self.assertRaises(SlotsExhausted):
                first.call_slot("T1", "reviewer", None, [CLAUDE, CODEX], cwd, "review", None)
            self.assertEqual(store.load()["unavailable"], [["claude", "opus"], ["codex", None]])
            resumed_store = StateStore(store.run_dir)
            resumed = TaskPipeline(manifest, resumed_store, sup, store.run_dir, backoff_s=0)
            other_claude = dict(CLAUDE, model="sonnet")
            slots = [dict(CLAUDE, effort="low"), dict(CODEX, model="gpt-b"), other_claude]
            _, chosen = resumed.call_slot("T2", "reviewer", None, slots, cwd, "review", None)
            self.assertEqual(chosen, other_claude)
            self.assertEqual(sup.run.call_count, 3)

    def test_task_and_final_gate_report_slot_failure_reason(self):
        with TemporaryDirectory() as temp:
            manifest = {"repo": temp, "run_id": "quota", "tasks": [{"id": "T1"}],
                        "lineup": {"_final": {"test_writer": [CLAUDE]}}, "lead": CODEX}
            store = StateStore(Path(temp) / "run")
            store.init(manifest, "hash")
            scheduler = Scheduler(manifest, store, Mock(), store.run_dir, backoff_s=0)
            with patch.object(scheduler.pipe, "_run",
                              side_effect=SlotsExhausted("builder", "rate_limited")):
                self.assertEqual(scheduler.pipe.execute("T1"), "failed")
            self.assertEqual(store.load()["tasks"]["T1"]["notes"],
                             ["failed to run builder: rate_limited"])
            with patch("lemma.scheduler.gitops.head", return_value="a" * 40), patch.object(
                    scheduler.pipe, "call_slot",
                    side_effect=SlotsExhausted("test_writer", "unavailable")):
                self.assertFalse(scheduler.final_gate())
            self.assertEqual((store.run_dir / "final-gate.txt").read_text(),
                             "failed to run test_writer: unavailable\n")
