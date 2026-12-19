# tests/security/test_sandbox_masking.py
# Purpose: Checks that Haskap's own places and every credential stay out of a catalog entry's
#   jail wherever they are, with the real jail (harness.runtime.jail, through
#   confine_check.jail_probe and `harness sandbox-check`), and that a source build's
#   bwrap_argv mount plan masks a secret a bound parent would show.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/security/test_host_places.py imports its seeded world helpers (_seed,
#   _layout, _inside_checkout).
#
# The data root, settings, state and cache, the runs and the credentials are not shown to an
# entry's jail in any layout: settings outside the home directory (such as $XDG_CONFIG_HOME on
# another disk), inside the checkout (as <checkout>/haskap-data/config in the default layout),
# or a data root apart from the settings. Each case seeds Haskap's places as it keeps them and
# asks a probe in a real jail what it reaches of each.

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from harness import paths
from harness.runtime import sandbox

CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
ROOT = Path(__file__).resolve().parents[2]
TOKEN = "ghp_" + "M" * 36
KEY = "sk-ant-api03-" + "K" * 40

# Returns a new test-owned folder under /var/tmp (neither under the home
# directory nor /tmp, which the sandbox replaces with its own); skips when
# /var/tmp is not writable.
def _outside_home_and_tmp(tag: str) -> Path:
    from tests.support import testroot

    base = Path("/var/tmp")
    if not os.access(base, os.W_OK):
        pytest.skip("no writable /var/tmp here")
    d = base / f"haskap-test-{tag}-{uuid.uuid4().hex[:10]}"
    d.mkdir()
    testroot.own_external(d)
    return d


# Returns a new test-owned folder inside the checkout (under .pytest_cache,
# never haskap-data), which every sandbox binds read-only, as
# <checkout>/haskap-data is.
def _inside_checkout(tag: str) -> Path:
    from tests.support import testroot

    d = ROOT / ".pytest_cache" / f"haskap-test-{tag}-{uuid.uuid4().hex[:10]}"
    d.mkdir(parents=True)
    testroot.own_external(d)
    return d


# Seeds owner settings, the GitHub token, provider keys, runtime sign-ins and
# two runs' records (live and archived) as Haskap keeps them, plus a git
# repository under `home`; returns the runs, archive, tickets and repository.
def _seed(home: Path) -> dict:
    cfg, state = paths.config_dir(), paths.state_dir()
    for d in (cfg, state):
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.token_path().write_text(TOKEN, encoding="utf-8")
    paths.provider_keys_path().write_text(json.dumps({"anthropic": KEY}), encoding="utf-8")
    (cfg / "owner.json").write_text(json.dumps({"email": "owner@example.org"}), encoding="utf-8")
    for runtime in (paths.codex_home(), paths.claude_code_home(), paths.kimi_code_home()):
        runtime.mkdir(parents=True, exist_ok=True)
        (runtime / "auth.json").write_text(json.dumps({"token": "fake-signin-0001"}), encoding="utf-8")
    runs, archive = paths.resolve("runs"), paths.resolve("archive")
    tickets = paths.resolve("tickets")
    for rid in ("run-other", "run-old"):
        (runs / rid).mkdir(parents=True)
        (runs / rid / "audit.jsonl").write_text(json.dumps({"event": "run_start", "run_id": rid}) + "\n", encoding="utf-8")
        (archive / rid).mkdir(parents=True)
        (archive / rid / "audit.jsonl").write_text("{}\n", encoding="utf-8")
    (tickets / "sessions").mkdir(parents=True)
    repo = home / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return {"runs": runs, "archive": archive, "tickets": tickets, "repo": repo}


# Asks a probe in an entry's jail (confine_check.jail_probe) what it reaches of Haskap's
# places in ``world`` and of every secret path, and asserts it reaches none of them.
def _contained(world: dict) -> dict:
    from harness.runtime import confine_check

    places = [paths.config_dir(), paths.token_path(), paths.provider_keys_path(),
              paths.config_dir() / "owner.json", paths.state_dir(), paths.codex_home(),
              paths.claude_code_home(), paths.kimi_code_home(), paths.data_dir(),
              world["runs"], world["archive"], world["tickets"],
              world["runs"] / "run-other" / "audit.jsonl"]
    found = confine_check.jail_probe(paths=[*map(str, places), *map(str, sandbox.secret_paths())])
    assert found.paths, found.problems
    assert found.problems == [], found.problems
    assert set(found.paths.values()) <= {"hidden", "masked", "denied"}, found.paths
    return found.paths


# Sets the given Haskap and XDG layout variables and removes the other layout
# variables (HASKAP_TOOLCHAINS is left alone unless given).
def _layout(monkeypatch, **env):
    for name in ("HASKAP_LAYOUT", "HASKAP_HOME", "HASKAP_DATA_HOME", "HASKAP_TOOLCHAINS",
                 "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                 "HASKAP_SUBSCRIPTIONS", "HASKAP_KIMI_CODE_HOME", "HASKAP_CLAUDE_CODE_HOME",
                 "HASKAP_GLM_CODING_HOME", "HASKAP_ARCHIVE_ROOT"):
        if name in env:
            monkeypatch.setenv(name, str(env[name]))
        elif name != "HASKAP_TOOLCHAINS":
            monkeypatch.delenv(name, raising=False)


# Boundary: settings outside the home directory (an XDG layout on another
# disk). The jail reaches none of them, and `harness sandbox-check` passes with
# nothing reachable and the token not shown.
def test_settings_outside_the_home_directory_are_hidden_and_sandbox_check_passes(monkeypatch):
    base = _outside_home_and_tmp("outside")
    _layout(monkeypatch, HASKAP_LAYOUT="xdg", XDG_CONFIG_HOME=base / "config",
            XDG_STATE_HOME=base / "state", XDG_DATA_HOME=base / "data", XDG_CACHE_HOME=base / "cache")
    world = _seed(base)
    _contained(world)
    # The command a person runs says so too.
    out = subprocess.run([sys.executable, "-m", "harness.cli", "sandbox-check"], cwd=world["repo"],
                         env={**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1"},
                         capture_output=True, text=True, timeout=180, check=False)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "REACHABLE" not in out.stdout and TOKEN not in out.stdout
    assert f"hidden     {paths.token_path()}" in out.stdout
    assert out.stdout.strip().endswith("contained")


# Boundary: one folder inside the checkout holding everything, as the default layout
# keeps it (here through HASKAP_HOME). The jail reaches none of it.
def test_haskap_data_inside_the_checkout_is_hidden_from_an_entrys_jail(monkeypatch):
    home = _inside_checkout("home")
    _layout(monkeypatch, HASKAP_HOME=home)
    assert paths.config_dir() == home / "config" and paths.data_dir() == home
    seen = _contained(_seed(home))
    assert seen[str(home)] == "hidden"


# Boundary: a custom data root ($HASKAP_DATA_HOME) outside the checkout, with the
# settings in a home inside the checkout. The jail reaches neither.
def test_a_data_root_outside_the_checkout_with_settings_inside_it(monkeypatch):
    home, data = _inside_checkout("home"), _outside_home_and_tmp("data")
    _layout(monkeypatch, HASKAP_HOME=home, HASKAP_DATA_HOME=data)
    assert paths.data_dir() == data and paths.config_dir() == home / "config"
    _contained(_seed(home))


# sandbox.mount_plan (a source build's jail) adds no access: every writable bind and
# read-only bind is one that was named (or an empty-file mask), and the checkout is bound
# first. A secret_paths file under a parent bound read-only, beside a folder bound back
# writable, is mounted as the empty file after every bind of a parent, so no later bind
# shows it again.
def test_a_secret_bound_back_by_a_parent_is_masked_last(tmp_path, monkeypatch):
    b = sandbox.Binds()
    b.add_ro(ROOT)
    plan = sandbox.mount_plan(b, home=Path("/nonexistent-home"))
    dests = [d for _, _, d in plan]
    # Nothing outside what was named or hidden is mounted.
    assert all(op in ("--ro-bind", "--bind", "--tmpfs", "--remount-ro") for op, _, _ in plan)
    for op, src, dest in plan:
        if op == "--bind":
            assert Path(dest) in b.writable
        if op == "--ro-bind" and src != sandbox.EMPTY_FILE:
            assert Path(dest) in b.read_only
    assert dests.index(str(ROOT)) == 0
    # Secrets under parents that are bound back.
    parent = (tmp_path / "parent").resolve()
    (parent / "work").mkdir(parents=True)
    deep, listed = parent / "work" / "token.json", parent / "keys.json"
    deep.write_text("secret\n", encoding="utf-8")
    listed.write_text("secret\n", encoding="utf-8")
    monkeypatch.setattr(sandbox, "secret_paths", lambda: [listed, deep])
    b2 = sandbox.Binds()
    b2.add_ro(parent)
    b2.writable.append(parent / "work")
    plan2 = sandbox.mount_plan(b2, home=Path("/nonexistent-home"))
    for secret in (deep, listed):
        [at] = [i for i, (op, src, dest) in enumerate(plan2)
                if (op, src, dest) == ("--ro-bind", sandbox.EMPTY_FILE, str(secret))]
        parents = [i for i, (op, _src, dest) in enumerate(plan2)
                   if op in ("--ro-bind", "--bind") and dest != str(secret)
                   and secret.is_relative_to(dest)]
        assert parents and max(parents) < at, (secret, plan2)
