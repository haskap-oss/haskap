# tests/security/test_saves_keep_env_out.py
# Purpose: Checks that saving a setting writes only what the person changed, never a value handed
#   in through the environment, a temporary override or a secret, and that the environment keeps
#   its precedence while set.
# Used by: pytest (scripts/run_tests.py collects it).
# The layers: each setting's default; the saved file (the persisted layer); the HASKAP_*
# variable a run's supervisor hands a sandboxed process (search_settings.ENV,
# request_settings.ENV, token_settings.ENV, context_strategy.ENV), which current() reads instead
# of the file; and the effective value current() returns. A save starts from the saved file
# only. What is checked is the file on disk after each save: with the variable set and nothing
# saved, with a saved value under it, after an explicit change of the overridden field (saved;
# the variable still wins while set and the page says so), after the variable is removed (a
# new process reads the saved value), with concurrent saves from threads and processes, with a
# damaged saved value, and with provider keys exported in the environment (never written by an
# unrelated save). Nothing is sent to any provider.

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from harness import paths
from harness.runtime import context_strategy as cs
from harness.runtime import provider_keys
from harness.runtime import request_settings as rs
from harness.runtime import search_settings as ss
from harness.runtime import token_settings as ts

ROOT = Path(__file__).resolve().parents[2]
# Values a supervisor could hand a run: each differs from the defaults and from what the tests
# save, so any of them in a file means the environment was written.
SEARCH_ENV = {"enabled": False, "fallback": "", "limit_per_run": 3, "paid": {"enabled": True},
              "strict": False, "profiles": {"research": "on", "evaluator": "on"}}
REQUEST_ENV = {"ceiling": 4321, "margin_pct": 77, "fallback": 333, "ask_above_pct": 555,
               "planning": 66, "saved_at": 1.0}
TOKEN_ENV = {"task_limit": 654_321, "saved_at": 1.0}
CONTEXT_ENV = {"profiles": {"research": "quality", "builder": "quality"}}


# Returns the saved file name as JSON ({} when missing).
def _file(name: str) -> dict:
    p = paths.config_dir() / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


# Returns the file's fields without version and saved_at.
def _fields(name: str) -> dict:
    return {k: v for k, v in _file(name).items() if k not in ("version", "saved_at")}


# Sets every settings variable a supervisor hands a run.
def _hand_in(monkeypatch) -> None:
    monkeypatch.setenv(ss.ENV, json.dumps(SEARCH_ENV))
    monkeypatch.setenv(rs.ENV, json.dumps(REQUEST_ENV))
    monkeypatch.setenv(ts.ENV, json.dumps(TOKEN_ENV))
    monkeypatch.setenv(cs.ENV, json.dumps(CONTEXT_ENV))


# Runs code in a new Python process with this process's environment minus the settings
# variables (what a restart without the variable reads).
# Returns: the JSON value the code prints.
def _restarted(code: str) -> object:
    env = {k: v for k, v in os.environ.items()
           if k not in (ss.ENV, rs.ENV, ts.ENV, cs.ENV)}
    out = subprocess.run([sys.executable, "-c", "import json\n" + code], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=120, check=True)
    return json.loads(out.stdout)


# ------------------------------------------------------------------ nothing saved, variable set


# With every variable set and nothing saved, an unrelated save writes only that one field:
# none of the handed values reaches any file, and the effective values are still the handed ones.
def test_a_save_with_only_the_environment_writes_only_the_changed_field(monkeypatch):
    _hand_in(monkeypatch)
    assert ss.save({"fallback": ""})["ok"]
    assert _fields(ss.NAME) == {"fallback": ""}
    assert ss.save_profile("builder", "off")["ok"]
    assert _fields(ss.NAME) == {"fallback": "", "profiles": {"builder": "off"}}
    assert rs.save({"planning": 40})["ok"]
    assert _fields(rs.NAME) == {"planning": 40}
    assert cs.save_profile("documentation", "conserve")["ok"]
    assert _fields(cs.NAME) == {"profiles": {"documentation": "conserve"}}
    assert ts.save({"task_limit": 900_000})["ok"]
    assert _fields(rs.NAME) == {"planning": 40, "tokens": _file(rs.NAME)["tokens"]}
    assert _file(rs.NAME)["tokens"]["task_limit"] == 900_000
    # The effective values stay the environment's while it is set.
    assert ss.current().limit_per_run == 3 and ss.current().enabled is False
    assert rs.current().planning == 66 and ts.current().task_limit == 654_321
    assert cs.current().mode_of("documentation") == cs.AUTO
    # Nothing from the environment in any file.
    every = "".join(p.read_text(encoding="utf-8", errors="replace")
                    for p in paths.config_dir().rglob("*.json"))
    for v in ("4321", "654321", "\"quality\"", "\"evaluator\""):
        assert v not in every, v


# ------------------------------------------------------------------ saved value under the variable


# With saved values under the variables, an unrelated save keeps every saved value (not the
# handed one) and every unrelated key of the file.
def test_a_save_keeps_the_saved_values_under_the_environment(monkeypatch):
    assert ss.save({"enabled": True, "limit_per_run": 15, "strict": True})["ok"]
    assert ss.save_profile("research", "off")["ok"]
    assert rs.save({"ceiling": 800, "planning": 90})["ok"]
    assert ts.save({"task_limit": 2_000_000})["ok"]
    assert cs.save_profile("research", "conserve")["ok"]
    doc = _file(ss.NAME)
    doc["kept_by_another_version"] = {"x": 1}
    (paths.config_dir() / ss.NAME).write_text(json.dumps(doc))
    _hand_in(monkeypatch)
    assert ss.save({"paid_enabled": False})["ok"]
    assert ss.save_profile("builder", "auto")["ok"]
    assert rs.save({"margin_pct": 10})["ok"]
    assert cs.save_profile("builder", "auto")["ok"]
    assert _fields(ss.NAME) == {"enabled": True, "limit_per_run": 15, "strict": True,
                                "paid": {"enabled": False}, "kept_by_another_version": {"x": 1},
                                "profiles": {"builder": "auto", "research": "off"}}
    assert {k: v for k, v in _fields(rs.NAME).items() if k != "tokens"} == {
        "ceiling": 800, "planning": 90, "margin_pct": 10}
    assert _file(rs.NAME)["tokens"]["task_limit"] == 2_000_000
    assert _fields(cs.NAME) == {"profiles": {"builder": "auto", "research": "conserve"}}


# ------------------------------------------------------------------ the overridden field itself


# An explicit change of a field the environment overrides is saved; the environment still wins
# while it is set, and the settings pages say so; once it is removed (a restart without it),
# the saved value is in force.
@pytest.mark.usefixtures("web_search_on")
def test_an_explicit_change_is_saved_and_applies_once_the_variable_is_removed(monkeypatch):
    _hand_in(monkeypatch)
    assert ss.save({"limit_per_run": 9})["ok"]
    assert rs.save({"ceiling": 1200})["ok"]
    assert ts.save({"task_limit": 3_000_000})["ok"]
    assert cs.save_profile("research", "conserve")["ok"]
    assert _file(ss.NAME)["limit_per_run"] == 9 and _file(rs.NAME)["ceiling"] == 1200
    assert _file(rs.NAME)["tokens"]["task_limit"] == 3_000_000
    assert _file(cs.NAME)["profiles"] == {"research": "conserve"}
    # The environment wins while set.
    assert ss.current().limit_per_run == 3 and rs.current().ceiling == 4321
    assert ts.current().task_limit == 654_321 and cs.current().mode_of("research") == cs.QUALITY
    # Checks outside every sandbox read the file, never the environment.
    assert ss.saved().limit_per_run == 9 and ss.saved().enabled is True
    for view, env in ((ss.current().view(), ss.ENV), (rs.current().view(), rs.ENV),
                      (ts.current().view(), ts.ENV)):
        assert env in view["notice"] and "in force instead of the saved ones" in view["notice"]
    # Removed in this process.
    for env in (ss.ENV, rs.ENV, ts.ENV, cs.ENV):
        monkeypatch.delenv(env)
    assert ss.current().limit_per_run == 9 and rs.current().ceiling == 1200
    assert ts.current().task_limit == 3_000_000 and cs.current().mode_of("research") == cs.CONSERVE
    assert ss.current().view()["notice"] == rs.current().view()["notice"] == ""
    # A new process without the variable reads the saved values too.
    _hand_in(monkeypatch)
    got = _restarted(
        "from harness.runtime import search_settings as ss, request_settings as rs, "
        "token_settings as ts, context_strategy as cs\n"
        "print(json.dumps([ss.current().limit_per_run, ss.current().enabled, rs.current().ceiling,"
        " ts.current().task_limit, cs.current().mode_of('research')]))")
    assert got == [9, True, 1200, 3_000_000, "conserve"]


# Removing the variable with nothing saved for a field restores its default.
@pytest.mark.usefixtures("web_search_on")
def test_removing_the_variable_restores_the_default_when_nothing_is_saved(monkeypatch):
    from harness.research import routes

    _hand_in(monkeypatch)
    assert ss.save({"strict": True})["ok"] and rs.save({"planning": 50})["ok"]
    for env in (ss.ENV, rs.ENV, ts.ENV, cs.ENV):
        monkeypatch.delenv(env)
    assert ss.current().limit_per_run == routes.MAX_SEARCHES_PER_RUN
    assert ss.current().enabled is True and ss.current().paid_enabled is False
    assert ss.current().mode_of("evaluator") == ss.OFF
    assert rs.current().ceiling == rs.CEILING_DEFAULT and rs.current().planning == 50
    assert ts.current().task_limit == ts.TASK_DEFAULT


# ------------------------------------------------------------------ concurrent saves


# Saves of different fields from many threads at once, with the variables set, each keep the
# others' (one lock per file, read and written from the file): every field ends up saved, and
# nothing handed in.
def test_concurrent_saves_from_threads_keep_every_field_and_no_handed_value(monkeypatch):
    _hand_in(monkeypatch)
    profiles = ["builder", "research", "spec", "documentation", "coordinator", "planner",
                "test-engineer", "lead-builder"]
    jobs = [lambda p=p: ss.save_profile(p, "on") for p in profiles]
    jobs += [lambda p=p: cs.save_profile(p, "conserve") for p in profiles]
    jobs += [lambda: ss.save({"limit_per_run": 11}), lambda: ss.save({"strict": False}),
             lambda: rs.save({"ceiling": 900}), lambda: rs.save({"margin_pct": 20}),
             lambda: rs.save({"planning": 30}), lambda: ts.save({"task_limit": 1_500_000})]
    threads = [threading.Thread(target=j) for j in jobs * 2]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert _fields(ss.NAME) == {"limit_per_run": 11, "strict": False,
                                "profiles": {p: "on" for p in sorted(profiles)}}
    assert _fields(cs.NAME) == {"profiles": {p: "conserve" for p in sorted(profiles)}}
    req = _fields(rs.NAME)
    assert {k: v for k, v in req.items() if k != "tokens"} == {"ceiling": 900, "margin_pct": 20,
                                                               "planning": 30}
    assert req["tokens"]["task_limit"] == 1_500_000


# Two processes saving different fields of the same files at once (the flock is shared across
# processes) keep both, with the variables set in both.
def test_concurrent_saves_from_two_processes_keep_both(monkeypatch):
    _hand_in(monkeypatch)
    code = ("import sys\nfrom harness.runtime import search_settings as ss, request_settings as rs\n"
            "k = sys.argv[1]\n"
            "for i in range(15):\n"
            "    ss.save_profile(k, 'on' if i % 2 else 'off')\n"
            "    rs.save({'ceiling' if k == 'builder' else 'planning': 100 + i})\n")
    procs = [subprocess.Popen([sys.executable, "-c", code, k], cwd=ROOT, env=dict(os.environ))
             for k in ("builder", "research")]
    for p in procs:
        assert p.wait(120) == 0
    # Each process's last save is "off" (i = 14).
    assert _fields(ss.NAME) == {"profiles": {"builder": "off", "research": "off"}}
    assert _fields(rs.NAME) == {"ceiling": 114, "planning": 114}


# ------------------------------------------------------------------ damaged saved values


# A damaged saved value under the variable is neither repaired silently nor replaced by the
# handed value when another field is saved: it stays as it was (and reads as the strictest).
def test_a_damaged_saved_value_is_kept_as_it_was_by_an_unrelated_save(monkeypatch):
    (paths.config_dir()).mkdir(parents=True, exist_ok=True)
    (paths.config_dir() / rs.NAME).write_text(json.dumps({"version": 1, "ceiling": "lots"}))
    (paths.config_dir() / ss.NAME).write_text(json.dumps(
        {"version": 1, "enabled": "yes", "profiles": {"research": "sometimes"}}))
    _hand_in(monkeypatch)
    assert rs.save({"planning": 25})["ok"] and ss.save({"limit_per_run": 4})["ok"]
    assert ss.save_profile("builder", "on")["ok"]
    assert _fields(rs.NAME) == {"ceiling": "lots", "planning": 25}
    assert _fields(ss.NAME) == {"enabled": "yes", "limit_per_run": 4,
                                "profiles": {"builder": "on", "research": "sometimes"}}
    assert ss.saved().enabled is False and ss.saved().mode_of("research") == ss.OFF
    monkeypatch.delenv(rs.ENV)
    assert rs.current().ceiling == rs.CEILING_MIN


# ------------------------------------------------------------------ secrets


# A provider key exported in the environment (a paid API key, a subscription's membership key)
# is never written by saving another route's key, deleting one, or saving any setting; the key
# file holds only what was saved from the page, and no settings file holds a key or its masked
# form.
def test_exported_keys_are_never_written_by_an_unrelated_save(monkeypatch):
    exported = {"ANTHROPIC_API_KEY": "sk-ant-api03-" + "E" * 40,
                "KIMI_CODE_API_KEY": "sk-kimi-" + "M" * 40,
                "ZAI_CODING_API_KEY": "zai-coding-" + "Z" * 40}
    exported = {k: v for k, v in exported.items() if k in provider_keys.BY_ENV}
    assert "ANTHROPIC_API_KEY" in exported
    for k, v in exported.items():
        monkeypatch.setenv(k, v)
    provider_keys.command_line_run()
    _hand_in(monkeypatch)
    saved = "sk-proj-" + "S" * 40
    provider_keys.save("openai", saved)
    provider_keys.delete("openai")
    provider_keys.save("openai", saved)
    assert ss.save({"strict": True})["ok"] and rs.save({"ceiling": 700})["ok"]
    assert ts.save({"task_limit": 900_000})["ok"] and cs.save_profile("builder", "auto")["ok"]
    keys = _file("provider-keys.json")["keys"]
    assert set(keys) == {"OPENAI_API_KEY"} and keys["OPENAI_API_KEY"]["value"] == saved
    # The exported key is the one a command-line run uses, and still not saved.
    assert provider_keys.effective_key("anthropic") == (exported["ANTHROPIC_API_KEY"], "exported")
    assert provider_keys.saved_key("ANTHROPIC_API_KEY") is None
    status = provider_keys.status("anthropic")
    for p in paths.config_dir().rglob("*"):
        if p.is_file():
            text = p.read_text(encoding="utf-8", errors="replace")
            for k, v in exported.items():
                assert v not in text and v[-12:] not in text, (p.name, k)
    # The status a page shows carries the masked key only.
    assert exported["ANTHROPIC_API_KEY"] not in json.dumps(status)
