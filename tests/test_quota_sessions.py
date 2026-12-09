import json
import os
import time

import pytest

from lemma import quota
from lemma.proc import Supervisor


def test_session_read_stops_before_older_corrupt_file(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    now = time.time()
    older = sessions / "older.jsonl"
    older.write_text("invalid JSON\n")
    os.utime(older, (now - 100, now - 100))
    reset = now + 3600
    newest = sessions / "newest.jsonl"
    newest.write_text(json.dumps({"payload": {"rate_limits": {
        "secondary": {"used_percent": 25, "resets_at": reset},
    }}}) + "\n")
    assert quota._codex_sessions() == {
        "all": {"left": 75, "window": "7d", "resets_at": reset},
    }


@pytest.mark.parametrize("record", [
    b"\xff\n",
    b'{"payload": {"rate_limits": {}}}\n',
    b'{"payload": {"rate_limits": {"primary": {"used_percent": 20, '
    b'"resets_at": "invalid"}}}}\n',
    b'{"payload": {"rate_limits": {"primary": {"used_percent": 20, '
    b'"resets_at": NaN}}}}\n',
])
@pytest.mark.parametrize("limits,expected", [
    (None, {"all": {"left": 37, "window": "7d", "resets_at": 1797069600}}),
    ({}, {"error": "codex returned no 5h or 7d quota window"}),
])
def test_unusable_session_preserves_app_server_result(tmp_path, monkeypatch, fake_quota_clis,
                                                      record, limits, expected):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "rollout.jsonl").write_bytes(record)
    calls = fake_quota_clis(codex_limits=limits)
    assert quota.read_quota(Supervisor(), ["codex"])["codex"] == expected
    assert calls.read_text().splitlines() == ["codex"]
