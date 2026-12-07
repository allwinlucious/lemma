import json

from lemma import config
from lemma.manifest import DEFAULT_LIMITS


def w(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))


def test_defaults_when_no_files(tmp_path):
    cfg, problems = config.load_config(tmp_path / "repo", tmp_path / "none.json")
    assert cfg == config.DEFAULTS and problems == []
    assert cfg["limits"] == DEFAULT_LIMITS
    cfg["limits"]["task_rounds"] = 99
    assert config.DEFAULTS["limits"]["task_rounds"] == DEFAULT_LIMITS["task_rounds"]


def test_repo_overrides_user_overrides_defaults(tmp_path):
    user = tmp_path / "u.json"
    repo = tmp_path / "repo"
    w(user, {"merge": "manual", "limits": {"task_rounds": 5, "run_repairs": 4},
             "pin": {"builder": ["m1"]}, "ban_families": ["x"]})
    w(repo / ".lemma" / "config.json", {"limits": {"task_rounds": 3}, "ponytail": False,
                                         "efforts": {"high": "xhigh"}})
    cfg, problems = config.load_config(repo, user)
    assert problems == []
    assert cfg["merge"] == "manual" and cfg["ponytail"] is False
    assert cfg["limits"] == dict(DEFAULT_LIMITS, task_rounds=3, run_repairs=4)
    assert cfg["efforts"] == {"trivial": "low", "routine": "medium", "high": "xhigh"}
    assert cfg["pin"] == {"builder": ["m1"]} and cfg["ban_families"] == ["x"]


def test_invalid_values_reported_not_raised(tmp_path):
    user = tmp_path / "u.json"
    repo = tmp_path / "repo"
    w(user, "{not json")
    w(repo / ".lemma" / "config.json",
      {"merge": "sometimes", "bogus": 1, "ponytail": "yes", "ban_models": "x",
       "efforts": {"high": "efforts.high", "weird": "low"}, "pin": {"janitor": ["m"], "lead": "m"},
       "limits": {"task_rounds": "2", "nope": 1}, "score_max_age_days": 0})
    cfg, problems = config.load_config(repo, user)
    assert cfg == config.DEFAULTS
    text = "\n".join(problems)
    for needle in ("invalid JSON", "merge", "bogus", "ponytail", "ban_models", "efforts.high",
                   "weird", "janitor", "pin.lead", "task_rounds", "nope", "score_max_age_days"):
        assert needle in text
    w(repo / ".lemma" / "config.json", [1])
    assert config.load_config(repo, user)[1][-1].endswith("top level must be an object")


def test_xdg_config_home_respected(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    w(tmp_path / "xdg" / "lemma" / "config.json", {"merge": "manual"})
    cfg, problems = config.load_config(None)
    assert cfg["merge"] == "manual" and problems == []
