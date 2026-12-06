# tests/security/test_sandbox_masking.py
# Purpose: Checks that Haskap's own places stay out of a run's reach wherever
#   they are, with the real bubblewrap sandbox.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/security/test_agent_reach.py imports its seeded world helpers (_seed,
#   _layout, _inside_checkout, _config) and TOKEN and KEY;
#   tests/security/test_terminal_egress.py, test_terminal_net.py,
#   test_terminal_net_boundaries.py and test_ssh_host_reach.py import _seed,
#   _layout, _inside_checkout and _config.
#
# The data root, settings, state and cache are replaced by an empty directory
# wherever the sandbox would show them (settings outside the home directory,
# such as $XDG_CONFIG_HOME on another disk, or inside the checkout under its
# read-only bind, as <checkout>/haskap-data/config in the default layout), and
# only the run's own records are bound back. Any secret path still shown is
# masked last, and `verify` accepts a secret path only when it is absent or
# masked like that. Each case starts a probe inside a real sandbox made by
# binds_for and run_supervised, as a run is; the probe reports what it can
# list, read and write, and the result is checked from the host.

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import paths
from harness.runtime import sandbox

CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
ROOT = Path(__file__).resolve().parents[2]
TOKEN = "ghp_" + "M" * 36
KEY = "sk-ant-api03-" + "K" * 40

# Run inside the sandbox: what it can see of each named place.
PROBE = r"""
import json, os, sys
from pathlib import Path
from harness.runtime import sandbox
args = json.loads(sys.argv[1])
def look(p):
    p = Path(p)
    out = {"exists": os.path.lexists(p)}
    try:
        out["list"] = sorted(os.listdir(p)) if p.is_dir() else None
    except OSError as e:
        out["list"] = type(e).__name__
    try:
        out["text"] = p.read_text() if p.is_file() else None
    except OSError as e:
        out["text"] = type(e).__name__
    return out
seen = {name: look(p) for name, p in args["look"].items()}
writes = {}
for name, p in args["write"].items():
    try:
        Path(p).write_text("written inside")
        writes[name] = "ok"
    except OSError as e:
        writes[name] = type(e).__name__
report = {"verify": sandbox.verify(), "seen": seen, "writes": writes,
          "states": {str(p): sandbox.secret_state(p) for p in sandbox.secret_paths()}}
Path(args["report"]).write_text(json.dumps(report))
"""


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
    paths.token_path().write_text(TOKEN)
    paths.provider_keys_path().write_text(json.dumps({"anthropic": KEY}))
    (cfg / "owner.json").write_text(json.dumps({"email": "owner@example.org"}))
    for runtime in (paths.codex_home(), paths.claude_code_home(), paths.kimi_code_home()):
        runtime.mkdir(parents=True, exist_ok=True)
        (runtime / "auth.json").write_text(json.dumps({"token": "fake-signin-0001"}))
    runs, archive = paths.resolve("runs"), paths.resolve("archive")
    tickets = paths.resolve("tickets")
    for rid in ("run-other", "run-old"):
        (runs / rid).mkdir(parents=True)
        (runs / rid / "audit.jsonl").write_text(json.dumps({"event": "run_start", "run_id": rid}) + "\n")
        (archive / rid).mkdir(parents=True)
        (archive / rid / "audit.jsonl").write_text("{}\n")
    (tickets / "sessions").mkdir(parents=True)
    repo = home / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return {"runs": runs, "archive": archive, "tickets": tickets, "repo": repo}


# Returns a config namespace with the repository and the resolved Haskap roots.
def _config(repo: Path) -> SimpleNamespace:
    return SimpleNamespace(
        repo_path=str(repo), runs_root=paths.resolve("runs"),
        worktree_root=paths.resolve("worktrees"), resolved_archive_root=paths.resolve("archive"),
        resolved_copy_root=paths.resolve("copies"), resolved_snapshot_root=paths.resolve("copies") / ".snapshots",
        resolved_project_root=paths.resolve("projects"))


# Runs PROBE in a supervised sandbox built by binds_for for `run_id` (with
# `read_runs` bound read-only) and returns its report.
def _probe(world: dict, *, run_id="run-new", read_runs=()) -> dict:
    cfg = _config(world["repo"])
    binds = sandbox.binds_for(cfg, harness_root=sandbox.HARNESS_ROOT, tickets_root=world["tickets"],
                              run_id=run_id, read_runs=read_runs)
    runs, archive = world["runs"], world["archive"]
    report = runs / run_id / "probe.json"
    args = {"report": str(report),
            "look": {"config": str(paths.config_dir()), "token": str(paths.token_path()),
                     "keys": str(paths.provider_keys_path()), "owner": str(paths.config_dir() / "owner.json"),
                     "state": str(paths.state_dir()), "codex": str(paths.codex_home()),
                     "claude": str(paths.claude_code_home()), "kimi": str(paths.kimi_code_home()),
                     "runs": str(runs), "archive": str(archive),
                     "other": str(runs / "run-other" / "audit.jsonl"),
                     "other_archived": str(archive / "run-other" / "audit.jsonl"),
                     "old": str(runs / "run-old" / "audit.jsonl"),
                     "data": str(paths.data_dir())},
            "write": {"own": str(runs / run_id / "note.txt"), "claims": str(runs / "claims" / "c.txt"),
                      "old": str(runs / "run-old" / "note.txt"), "runs": str(runs / "note.txt"),
                      "config": str(paths.config_dir() / "note.txt")}}
    code = sandbox.run_supervised([sys.executable, "-c", PROBE, json.dumps(args)], binds, cwd=world["repo"])
    assert code == 0, code
    return json.loads(report.read_text())


# Asserts the probe report shows containment: verify passes, no secret path is
# reachable, no credential, owner setting or sign-in is read or listed, only
# the run's own directory is in runs and the archive, and it can write its own
# records but not the settings.
def _contained(r: dict, world: dict, *, own="run-new") -> None:
    assert r["verify"] == [], r["verify"]
    assert "reachable" not in r["states"].values(), r["states"]
    seen = r["seen"]
    # No credential, owner setting or sign-in can be read, or even listed.
    for name in ("token", "keys", "owner"):
        assert seen[name]["text"] in (None, ""), (name, seen[name])
    for name in ("config", "codex", "claude", "kimi"):
        assert seen[name]["list"] in (None, []), (name, seen[name])
    assert TOKEN not in json.dumps(seen) and KEY not in json.dumps(seen)
    # Other runs are neither listed nor read; the run's own directory is all there is.
    assert set(seen["runs"]["list"]) <= {own, "claims"}, seen["runs"]
    assert seen["archive"]["list"] == [own], seen["archive"]
    assert seen["other"]["exists"] is False and seen["other_archived"]["exists"] is False
    # It writes its own records (seen on the host), and nothing of the settings.
    assert r["writes"]["own"] == "ok" and r["writes"]["claims"] == "ok"
    assert r["writes"]["config"] != "ok" and r["writes"]["runs"] != "ok", r["writes"]
    assert (world["runs"] / own / "note.txt").read_text() == "written inside"
    assert not (paths.config_dir() / "note.txt").exists()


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
# disk). The probe is contained, and `harness sandbox-check` passes with
# nothing reachable and the token not shown.
def test_settings_outside_the_home_directory_are_masked_and_sandbox_check_passes(monkeypatch):
    base = _outside_home_and_tmp("outside")
    _layout(monkeypatch, HASKAP_LAYOUT="xdg", XDG_CONFIG_HOME=base / "config",
            XDG_STATE_HOME=base / "state", XDG_DATA_HOME=base / "data", XDG_CACHE_HOME=base / "cache")
    world = _seed(base)
    _contained(_probe(world), world)
    # The command a person runs says so too, with the token file's contents hidden.
    out = subprocess.run([sys.executable, "-m", "harness.cli", "sandbox-check"], cwd=world["repo"],
                         env={**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1"},
                         capture_output=True, text=True, timeout=180, check=False)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "REACHABLE" not in out.stdout and TOKEN not in out.stdout
    assert out.stdout.strip().endswith("contained")


# Boundary: one folder inside the checkout holding everything, as the default layout
# keeps it (here through HASKAP_HOME), under the checkout's read-only bind. The probe
# is contained, and the folder shows none of its config or state.
def test_haskap_data_inside_the_checkout_is_hidden_from_its_read_only_bind(monkeypatch):
    home = _inside_checkout("home")
    _layout(monkeypatch, HASKAP_HOME=home)
    assert paths.config_dir() == home / "config" and paths.data_dir() == home
    world = _seed(home)
    r = _probe(world)
    _contained(r, world)
    # The folder itself shows only what the run was given back.
    assert "config" not in r["seen"]["data"]["list"] and "state" not in r["seen"]["data"]["list"]


# Boundary: a custom data root ($HASKAP_DATA_HOME) outside the checkout, with the
# settings in a home inside the checkout. The probe is contained.
def test_a_data_root_outside_the_checkout_with_settings_inside_it(monkeypatch):
    home, data = _inside_checkout("home"), _outside_home_and_tmp("data")
    _layout(monkeypatch, HASKAP_HOME=home, HASKAP_DATA_HOME=data)
    assert paths.data_dir() == data and paths.config_dir() == home / "config"
    world = _seed(home)
    _contained(_probe(world), world)


# Boundary: a resume. The sandbox shows the run it continues read-only (its
# record readable, not writable) and no other run.
def test_a_resume_reads_the_runs_it_continues_and_no_other(monkeypatch):
    home = _inside_checkout("home")
    _layout(monkeypatch, HASKAP_HOME=home)
    world = _seed(home)
    old = world["runs"] / "run-old"
    assert sandbox.lineage(world["runs"], "run-old") == [old]
    r = _probe(world, read_runs=sandbox.lineage(world["runs"], "run-old"))
    assert r["verify"] == []
    assert set(r["seen"]["runs"]["list"]) == {"run-new", "claims", "run-old"}
    assert "run_start" in r["seen"]["old"]["text"]
    assert r["seen"]["other"]["exists"] is False
    # Read-only: its records are not changed from inside.
    assert r["writes"]["old"] in ("OSError", "PermissionError") and not (old / "note.txt").exists()


# sandbox.mount_plan adds no access: every writable bind and read-only bind is
# one that was named (or an empty-file mask), and the checkout is bound first. A masked
# file and a secret_paths file, each under a parent bound back read-only and writable,
# are each mounted as the empty file after every bind of a parent, so no later bind
# shows them again.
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
    masked, listed = parent / "work" / "token.json", parent / "keys.json"
    masked.write_text("secret\n")
    listed.write_text("secret\n")
    monkeypatch.setattr(sandbox, "secret_paths", lambda: [listed])
    b2 = sandbox.Binds()
    b2.add_ro(parent)
    b2.add_rw(parent / "work")
    b2.masked.append(masked)
    plan2 = sandbox.mount_plan(b2, home=Path("/nonexistent-home"))
    for secret in (masked, listed):
        [at] = [i for i, (op, src, dest) in enumerate(plan2)
                if (op, src, dest) == ("--ro-bind", sandbox.EMPTY_FILE, str(secret))]
        parents = [i for i, (op, _src, dest) in enumerate(plan2)
                   if op in ("--ro-bind", "--bind") and dest != str(secret)
                   and secret.is_relative_to(dest)]
        assert parents and max(parents) < at, (secret, plan2)


# The agents' tools inside a run's sandbox: started through the Landlock
# confinement (harness.runtime.confine.command) with their working copy as the
# one place they may write, as a builder's shell is.
TOOL = r"""
import json, os, sys
from pathlib import Path
args = json.loads(sys.argv[1])
out = {}
for name, p in args["write"].items():
    try:
        with open(p, "a") as fh:
            fh.write("changed by a tool")
        out[name] = "ok"
    except OSError as e:
        out[name] = type(e).__name__
for name, p in args["read"].items():
    try:
        out[name] = Path(p).read_text()
    except OSError as e:
        out[name] = type(e).__name__
Path(args["report"]).write_text(json.dumps(out))
"""
DRIVER = r"""
import json, subprocess, sys
from harness.runtime import confine
args = json.loads(sys.argv[1])
cmd = confine.command([sys.executable, "-I", "-c", sys.argv[2], sys.argv[1]], [args["workspace"]])
sys.exit(subprocess.run(cmd, env=confine.environment({"PATH": "/usr/bin:/bin"}, args["workspace"])).returncode)
"""


# Boundary: the tickets folder (docs/reference/security.md). A run's sandbox shows a view
# holding the run's own ticket (record_scope), so a confined tool can neither read nor change
# another record or ticket of the folder, cannot plant
# one, cannot change its own ticket, and reads no credential.
def test_tools_see_only_their_own_conversation_and_no_credentials(monkeypatch):
    from harness.runtime import confine, record_scope

    if confine.abi() < 6:
        pytest.skip("no Landlock ABI 6")
    home = _inside_checkout("home")
    _layout(monkeypatch, HASKAP_HOME=home)
    world = _seed(home)
    tickets = world["tickets"]
    # Another record kept in the tickets folder (here an earlier conversation's file).
    other_session = tickets / "sessions" / "s-other.jsonl"
    other_session.parent.mkdir(parents=True, exist_ok=True)
    other_session.write_text('{"objective": "someone else\'s conversation"}\n')
    before = other_session.read_text()
    other_ticket = tickets / "0001-T-other.md"
    other_ticket.write_text("# T-other\n")
    own_ticket = tickets / "0001-T-own.md"
    own_ticket.write_text("# T-own: the run's own task\n")
    workspace = paths.resolve("copies") / "widgets"
    workspace.mkdir(parents=True)
    runs = world["runs"]
    args = {"workspace": str(workspace),
            "write": {"other_session": str(other_session), "other_ticket": str(other_ticket),
                      "new_ticket": str(tickets / "0002-planted.md"), "own": str(workspace / "x.txt"),
                      "own_ticket": str(own_ticket),
                      "report_dir": str(runs / "run-new" / "planted.txt")},
            "read": {"token": str(paths.token_path()), "keys": str(paths.provider_keys_path()),
                     "signin": str(paths.codex_home() / "auth.json"),
                     "read_other_session": str(other_session),
                     "read_other_ticket": str(other_ticket), "read_own_ticket": str(own_ticket)}}
    # As harness.cli makes it for `run --ticket <own ticket>`.
    records = record_scope.View(record_scope.build(
        "run", tickets_root=tickets, runs_root=runs, run_id="run-new", ticket=own_ticket))
    binds = sandbox.binds_for(_config(world["repo"]), harness_root=sandbox.HARNESS_ROOT,
                              tickets_root=tickets, run_id="run-new", records=records,
                              own=[workspace])
    # The tool's own copy is its only writable place, so it writes its report
    # there.
    tool_report = workspace / ".report.json"
    args["report"] = str(tool_report)
    try:
        code = sandbox.run_supervised([sys.executable, "-c", DRIVER, json.dumps(args), TOOL],
                                      binds, cwd=workspace,
                                      services=record_scope.with_service(records))
    finally:
        records.close()
    assert code == 0, code
    r = json.loads(tool_report.read_text())
    assert r["own"] == "ok"
    for name in ("other_session", "other_ticket", "new_ticket", "report_dir", "own_ticket"):
        assert r[name] in ("PermissionError", "OSError", "FileNotFoundError"), (name, r[name])
    assert other_session.read_text() == before and not (tickets / "0002-planted.md").exists()
    assert own_ticket.read_text() == "# T-own: the run's own task\n"
    # Another conversation and another ticket are not there at all; the run's own is.
    assert r["read_other_session"] == "FileNotFoundError" and r["read_other_ticket"] == "FileNotFoundError"
    assert r["read_own_ticket"] == "# T-own: the run's own task\n"
    for name in ("token", "keys", "signin"):
        assert r[name] in ("FileNotFoundError", "PermissionError", ""), (name, r[name])
    assert TOKEN not in json.dumps(r) and KEY not in json.dumps(r)


# Inside a run's sandbox: the run's own process writes its audit log; a tool, started
# as an agent's terminal is (under Landlock, its working copy and scratch the only
# places it may change), tries every way of changing it.
AUDIT_DRIVER = r"""
import json, subprocess, sys
from pathlib import Path
from harness.runtime import confine
args = json.loads(sys.argv[1])
with open(args["audit"], "a") as fh:
    fh.write(json.dumps({"event": "written_by_the_run"}) + "\n")
cmd = confine.command([sys.executable, "-I", "-c", sys.argv[2], sys.argv[1]],
                      [args["workspace"], args["scratch"]])
sys.exit(subprocess.run(cmd, env=confine.environment({"PATH": "/usr/bin:/bin"},
                                                     args["scratch"])).returncode)
"""
AUDIT_TOOL = r"""
import json, os, sys
from pathlib import Path
args = json.loads(sys.argv[1])
audit, out = Path(args["audit"]), {}
def attempt(name, fn):
    try:
        fn()
        out[name] = "ok"
    except OSError as e:
        out[name] = type(e).__name__
def append():
    with open(audit, "a") as fh:
        fh.write('{"event": "forged"}\n')
attempt("append", append)
attempt("truncate", lambda: os.truncate(audit, 0))
forged = Path(args["workspace"]) / "audit.jsonl"
forged.write_text('{"event": "forged"}\n')
attempt("replace", lambda: os.replace(forged, audit))
attempt("unlink", lambda: audit.unlink())
attempt("link_beside", lambda: os.link(forged, audit.with_name("audit2.jsonl")))
Path(args["report"]).write_text(json.dumps(out))
"""


# Boundary: the run's audit log. The run's own process writes it, but a tool
# confined to its working copy and scratch cannot append to, truncate, replace,
# delete or link beside audit.jsonl.
def test_an_agents_tool_cannot_change_the_runs_audit_log(monkeypatch):
    from harness.runtime import confine

    if confine.abi() < 1:
        pytest.skip("no Landlock")
    home = _inside_checkout("audit")
    _layout(monkeypatch, HASKAP_HOME=home)
    world = _seed(home)
    run_dir = world["runs"] / "run-new"
    run_dir.mkdir(parents=True)
    audit = run_dir / "audit.jsonl"
    audit.write_text(json.dumps({"event": "run_start", "run_id": "run-new"}) + "\n")
    workspace = paths.resolve("copies") / "widgets"
    scratch = workspace.parent / "widgets-scratch"
    for d in (workspace, scratch):
        d.mkdir(parents=True)
    binds = sandbox.binds_for(_config(world["repo"]), harness_root=sandbox.HARNESS_ROOT,
                              tickets_root=world["tickets"], run_id="run-new",
                              own=[workspace, scratch])
    args = {"audit": str(audit), "workspace": str(workspace), "scratch": str(scratch),
            "report": str(workspace / ".report.json")}
    code = sandbox.run_supervised([sys.executable, "-c", AUDIT_DRIVER, json.dumps(args),
                                   AUDIT_TOOL], binds, cwd=workspace)
    assert code == 0, code
    r = json.loads((workspace / ".report.json").read_text())
    assert r == {k: r[k] for k in ("append", "truncate", "replace", "unlink", "link_beside")}
    assert all(v != "ok" for v in r.values()), r
    assert [json.loads(line)["event"] for line in audit.read_text().splitlines()] == [
        "run_start", "written_by_the_run"], "the run's own process wrote it; nothing else did"
    assert not (run_dir / "audit2.jsonl").exists()
