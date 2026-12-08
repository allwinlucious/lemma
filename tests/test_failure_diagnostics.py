from __future__ import annotations

from datetime import datetime

from lemma.adapters.base import write_failure_log
from lemma.slots import distant_reset


def test_reset_timeout_boundary_across_midnight():
    now = datetime(2026, 12, 7, 23, 55)
    message = "You’ve hit your usage limit. Try again at 12:05 AM."
    assert distant_reset(message, 599, now)
    assert not distant_reset(message, 600, now)
    assert not distant_reset("Try again at 11:55 PM.", 1, now)
    assert not distant_reset("Try again later.", 1, now)


def test_failure_log_keeps_readable_utf8_without_overwriting(tmp_path):
    previous = tmp_path / "builder-1.log"
    previous.write_text("first failure", encoding="utf-8")
    # A byte cutoff in the middle of a three-byte character drops that partial character.
    name = write_failure_log(tmp_path, "builder", "€" * 30000, "retry failed")
    assert name == "builder-2.log"
    assert previous.read_text(encoding="utf-8") == "first failure"
    assert (tmp_path / name).read_text(encoding="utf-8") == (
        "stdout:\n" + "€" * (65536 // 3) + "\nstderr:\nretry failed\n")


def test_reset_in_current_minute_does_not_wrap_to_tomorrow():
    assert not distant_reset("Try again at 11:55 PM.", 1, datetime(2026, 12, 7, 23, 55, 30, 500000))
