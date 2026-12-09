import json
import os
import subprocess
import sys

from lemma import config
from lemma.manifest import DEFAULT_LIMITS


def w(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))


def test_defaults_when_no_files(tmp_path):
    cfg, problems = config.load_config(tmp_path / "repo", tmp_path / "none.json")
    assert cfg == config.DEFAULTS and problems == []
    assert cfg["limits"] == dict(DEFAULT_LIMITS, max_reviewer_effort="high")
    cfg["limits"]["task_rounds"] = 99
    assert config.DEFAULTS["limits"]["task_rounds"] == DEFAULT_LIMITS["task_rounds"]


def test_repo_overrides_user_overrides_defaults(tmp_path):
    user = tmp_path / "u.json"
    repo = tmp_path / "repo"
    w(user, {"merge": "manual", "limits": {"task_rounds": 5, "verdict_retries": 4},
             "pin": {"builder": ["m1"]}, "ban_families": ["x"]})
    w(repo / ".lemma" / "config.json", {"limits": {"task_rounds": 3}, "ponytail": False,
                                         "efforts": {"high": "xhigh"}})
    cfg, problems = config.load_config(repo, user)
    assert problems == []
    assert cfg["merge"] == "manual" and cfg["ponytail"] is False
    assert cfg["limits"] == dict(DEFAULT_LIMITS, max_reviewer_effort="high",
                                 task_rounds=3, verdict_retries=4)
    assert cfg["efforts"] == {"trivial": "low", "routine": "medium", "high": "xhigh"}
    assert cfg["pin"] == {"builder": ["m1"]} and cfg["ban_families"] == ["x"]


def test_invalid_values_reported_not_raised(tmp_path):
    user = tmp_path / "u.json"
    repo = tmp_path / "repo"
    w(user, "{not json")
    w(repo / ".lemma" / "config.json",
      {"merge": "sometimes", "bogus": 1, "ponytail": "yes", "ban_models": "x",
       "efforts": {"high": "efforts.high", "weird": "low"}, "pin": {"janitor": ["m"], "builder": "m"},
       "limits": {"task_rounds": "2", "nope": 1}, "score_max_age_days": 0})
    cfg, problems = config.load_config(repo, user)
    assert cfg == config.DEFAULTS
    text = "\n".join(problems)
    for needle in ("invalid JSON", "merge", "bogus", "ponytail", "ban_models", "efforts.high",
                   "weird", "janitor", "pin.builder", "task_rounds", "nope", "score_max_age_days"):
        assert needle in text
    w(repo / ".lemma" / "config.json", [1])
    assert config.load_config(repo, user)[1][-1].endswith("top level must be an object")


def test_xdg_config_home_respected(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    w(tmp_path / "xdg" / "lemma" / "config.json", {"merge": "manual"})
    cfg, problems = config.load_config(None)
    assert cfg["merge"] == "manual" and problems == []


def test_limits_message_uses_minimum(tmp_path):
    w(tmp_path / "u.json", {"limits": {"task_rounds": 0, "verdict_retries": -1}})
    _, problems = config.load_config(None, tmp_path / "u.json")
    text = "\n".join(problems)
    assert "limits.task_rounds must be an integer >= 1" in text
    assert "limits.verdict_retries must be an integer >= 0" in text


def test_pins_for_roles_lineup_never_reads_are_rejected(tmp_path):
    w(tmp_path / "u.json", {"pin": {"fixer": ["m"], "lead": ["m"], "plan_reviewer": ["m"],
                                    "builder": ["m"], "test_writer": ["m"], "reviewer": ["m"],
                                    "blind_reviewer": ["m"]}})
    cfg, problems = config.load_config(None, tmp_path / "u.json")
    assert sorted(cfg["pin"]) == ["blind_reviewer", "builder", "reviewer", "test_writer"]
    text = "\n".join(problems)
    for role in ("fixer", "lead", "plan_reviewer"):
        assert "pin role %r" % role in text


def test_lead_reviews_must_be_bool(tmp_path):
    # R2: opt in only with a JSON boolean.
    user = tmp_path / "u.json"
    cfg, problems = config.load_config(None, user)
    assert problems == [] and cfg.get("lead_reviews") is False
    for value in (True, False):
        w(user, {"lead_reviews": value})
        cfg, problems = config.load_config(None, user)
        assert problems == [] and cfg["lead_reviews"] is value
    for invalid in ("true", 1, None):
        w(user, {"lead_reviews": invalid})
        cfg, problems = config.load_config(None, user)
        assert any("lead_reviews" in p for p in problems)
        assert cfg["lead_reviews"] is False


def test_last_resort_unknown_cli_is_problem(tmp_path):
    # R3: default [], every known CLI name is accepted, unknown names are config problems.
    repo = tmp_path / "repo"
    none = tmp_path / "none.json"
    cfg, problems = config.load_config(repo, none)
    assert cfg["last_resort_clis"] == [] and problems == []
    known = ["claude", "codex", "agy", "cursor"]
    w(repo / ".lemma" / "config.json", {"last_resort_clis": known})
    cfg, problems = config.load_config(repo, none)
    assert sorted(cfg["last_resort_clis"]) == sorted(known) and problems == []
    w(repo / ".lemma" / "config.json", {"last_resort_clis": ["cursor", "nope"]})
    cfg, problems = config.load_config(repo, none)
    assert any("last_resort_clis" in p and "nope" in p for p in problems)
    assert "nope" not in cfg["last_resort_clis"]
    user = tmp_path / "u.json"
    w(user, {"last_resort_clis": ["bogus-cli"]})
    _, problems = config.load_config(None, user)
    assert any("last_resort_clis" in p and "bogus-cli" in p for p in problems)
    w(user, {"last_resort_clis": "cursor"})
    cfg, problems = config.load_config(None, user)
    assert cfg["last_resort_clis"] == []
    assert any("last_resort_clis" in p for p in problems)


def _layered(tmp_path, user_data, repo_data):
    w(tmp_path / "u.json", user_data)
    w(tmp_path / "repo" / ".lemma" / "config.json", repo_data)
    cfg, problems = config.load_config(tmp_path / "repo", tmp_path / "u.json")
    assert problems == []
    return cfg


def test_user_and_repo_bans_are_unioned(tmp_path):
    # R5
    cfg = _layered(tmp_path,
                   {"ban_models": ["model-a"], "ban_families": ["family-a"]},
                   {"ban_models": ["model-b"], "ban_families": ["family-b"]})
    assert sorted(cfg["ban_models"]) == ["model-a", "model-b"]
    assert sorted(cfg["ban_families"]) == ["family-a", "family-b"]
    assert config.DEFAULTS["ban_models"] == [] and config.DEFAULTS["ban_families"] == []


def test_repo_config_cannot_lift_user_ban(tmp_path):
    # R5: neither an empty repo list nor a different one removes a user's ban.
    user = {"ban_models": ["model-a"], "ban_families": ["family-a"]}
    cfg = _layered(tmp_path, user, {"ban_models": [], "ban_families": []})
    assert cfg["ban_models"] == ["model-a"] and cfg["ban_families"] == ["family-a"]
    cfg = _layered(tmp_path, user, {"ban_models": ["model-b"]})
    assert "model-a" in cfg["ban_models"] and cfg["ban_families"] == ["family-a"]


def test_last_resort_unioned(tmp_path):
    # R5
    cfg = _layered(tmp_path, {"last_resort_clis": ["cursor"]}, {"last_resort_clis": ["agy"]})
    assert sorted(cfg["last_resort_clis"]) == ["agy", "cursor"]
    cfg = _layered(tmp_path, {"last_resort_clis": ["cursor"]}, {"last_resort_clis": []})
    assert cfg["last_resort_clis"] == ["cursor"]
    assert config.DEFAULTS["last_resort_clis"] == []


def test_utf8_readers_under_ascii_locale(tmp_path, make_manifest):
    """R12: Readers decode UTF-8 even when Python defaults to ASCII."""
    score_data = {"models": {"modèle": {"reasoning": 42}}}
    config_data = {"ban_models": ["modèle"]}
    manifest_data = make_manifest()
    manifest_data["tasks"][0]["title"] = "Réparer le café"
    for name, data in (("scores", score_data), ("config", config_data), ("run", manifest_data)):
        (tmp_path / (name + ".json")).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    output = 'title = "Réparer le café"\n'
    (tmp_path / "output.toml").write_text(output, encoding="utf-8")
    (tmp_path / "invalid.txt").write_bytes(output.encode("utf-8") + b"\xff")

    script = """
import codecs
import json
import locale
import sys
from pathlib import Path

from lemma import config, manifest, scores
from lemma.adapters.codex import CodexAdapter
from lemma.proc import Result

assert codecs.lookup(locale.getpreferredencoding(False)).name == "ascii"
assert sys.stdout.encoding == "ascii"
directory = Path(sys.argv[1])
problems = []
raw = Result(exit_code=0, stdout="fallback", stderr="", timed_out=False, duration_s=0)
adapter = CodexAdapter()
print(json.dumps({
    "scores": scores._read(directory / "scores.json"),
    "config": config._read(directory / "config.json", problems),
    "config_problems": problems,
    "manifest": manifest.load_manifest(directory / "run.json"),
    "codex": adapter.read_output(raw, directory / "output.toml"),
    "codex_invalid": adapter.read_output(raw, directory / "invalid.txt"),
}))
"""
    env = dict(os.environ, LC_ALL="C", PYTHONIOENCODING="ascii", PYTHONUTF8="0",
               PYTHONCOERCECLOCALE="0")
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], env=env,
                            capture_output=True, encoding="ascii", errors="backslashreplace", timeout=30)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "scores": score_data, "config": config_data, "config_problems": [],
        "manifest": manifest_data, "codex": output, "codex_invalid": output + "\ufffd",
    }


def test_unknown_max_reviewer_effort_is_error(tmp_path, make_manifest, capsys):
    """R2: limits.max_reviewer_effort defaults to 'high', accepts EFFORTS, and rejects unknown values."""
    from lemma import cli

    repo = tmp_path / "repo"
    none = tmp_path / "none.json"
    cfg, problems = config.load_config(repo, none)
    assert problems == []
    assert cfg["limits"]["max_reviewer_effort"] == "high"

    for effort in config.EFFORTS:
        w(repo / ".lemma" / "config.json", {"limits": {"max_reviewer_effort": effort}})
        cfg, problems = config.load_config(repo, none)
        assert problems == [], effort
        assert cfg["limits"]["max_reviewer_effort"] == effort

    cfg = _layered(tmp_path, {"limits": {"max_reviewer_effort": "low"}},
                   {"limits": {"max_reviewer_effort": "xhigh"}})
    assert cfg["limits"]["max_reviewer_effort"] == "xhigh"

    user = tmp_path / "u.json"
    for invalid in ("extreme", "HIGH", "", 2, True, None, ["high"]):
        w(user, {"limits": {"max_reviewer_effort": invalid}})
        cfg, problems = config.load_config(None, user)
        assert any("max_reviewer_effort" in p for p in problems), (invalid, problems)
        assert cfg["limits"]["max_reviewer_effort"] == "high"

    w(repo / ".lemma" / "config.json", {"limits": {"max_reviewer_effort": "bogus-effort"}})
    draft = tmp_path / "draft.json"
    w(draft, make_manifest(repo=str(repo)))
    discovered = tmp_path / "discovered.json"
    w(discovered, {})
    out = tmp_path / "out.json"
    assert cli.main(["lineup", "--draft", str(draft), "--out", str(out),
                     "--discovered", str(discovered), "--no-quota"]) == 2
    assert "max_reviewer_effort" in capsys.readouterr().err
    assert not out.exists()


def test_quota_stop_validation(tmp_path, make_manifest, capsys):
    """R5: quota_stop maps known CLI names to numbers in 1..100; unknown CLIs or out-of-range values fail validation."""
    from lemma import cli

    repo = tmp_path / "repo"
    none = tmp_path / "none.json"
    cfg, problems = config.load_config(repo, none)
    assert problems == []
    assert config.DEFAULTS["quota_stop"] == {}
    assert cfg["quota_stop"] == {}

    valid = {"claude": 1, "codex": 80, "agy": 85.5, "cursor": 100}
    w(repo / ".lemma" / "config.json", {"quota_stop": valid})
    cfg, problems = config.load_config(repo, none)
    assert problems == []
    assert cfg["quota_stop"] == valid

    cfg = _layered(tmp_path, {"quota_stop": {"codex": 80}}, {"quota_stop": {"claude": 75}})
    assert cfg["quota_stop"] == {"codex": 80, "claude": 75}
    cfg = _layered(tmp_path, {"quota_stop": {"codex": 80}}, {"quota_stop": {"codex": 70}})
    assert cfg["quota_stop"] == {"codex": 70}

    user = tmp_path / "u.json"
    for invalid in (
        [],
        "80",
        80,
        True,
        None,
        {"unknown": 80},
        {"": 50},
        {"codex": 0},
        {"codex": -1},
        {"codex": 101},
        {"codex": 0.5},
        {"codex": 100.1},
        {"codex": True},
        {"codex": False},
        {"codex": "80"},
        {"codex": None},
        {"codex": [80]},
    ):
        w(user, {"quota_stop": invalid})
        cfg, problems = config.load_config(None, user)
        assert any("quota_stop" in p for p in problems), (invalid, problems)
        assert cfg["quota_stop"] == {}

    w(repo / ".lemma" / "config.json", {"quota_stop": {"codex": 0, "bogus": 80}})
    draft = tmp_path / "draft.json"
    w(draft, make_manifest(repo=str(repo)))
    discovered = tmp_path / "discovered.json"
    w(discovered, {})
    out = tmp_path / "out.json"
    assert cli.main(["lineup", "--draft", str(draft), "--out", str(out),
                     "--discovered", str(discovered), "--no-quota"]) == 2
    assert "quota_stop" in capsys.readouterr().err
    assert not out.exists()

