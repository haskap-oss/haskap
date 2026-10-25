# tests/security/test_agent_reach.py
# Purpose: Checks what each sandboxed agent can reach from inside a real run
#   sandbox, through the start path that agent really has.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/security/test_agent_home.py (in its AGENTS probe) and
#   tests/security/test_host_places.py import _host and _run.
#
# The agents are:
# - the builder's terminal (confined_shell with terminal_env: its worktree
#   writable);
# - a reviewer's terminal (the same, its snapshot writable and the candidate
#   not);
# - the documentation example runner (doc_examples._runner: untrusted.run
#   without network, its copy writable).
# Planted: the person's credentials and sign-ins in the home directory (an SSH
# key, ~/.codex, ~/.claude.json, shell profiles), another Haskap installation's
# data (a ticket and run records under a haskap-livetest checkout), Haskap's
# own token, provider keys, owner settings and runtime sign-ins, and another
# run's records. None may be read, by Python or by `cat`, and nothing may be
# written outside the agent's own place. The home directory is the suite's
# stand-in $HOME, so nothing of the person's is touched. The helper search
# runtime has no file tools; what it is given is checked in
# tests/subscriptions/test_search_runtimes.py.

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from harness import paths
from harness.runtime import confine, sandbox
from tests.security.test_sandbox_masking import (
    KEY,
    TOKEN,
    _config,
    _inside_checkout,
    _layout,
    _seed,
)

CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox here: {WHY or 'Landlock ABI below 6'}")

# Run by each agent's start path: what it can read, list and write.
TOOL = r"""
import json, os, subprocess, sys
from pathlib import Path
args = json.loads(sys.argv[1])
out = {}
for name, p in args["read"].items():
    try:
        out[name] = Path(p).read_text()
    except OSError as e:
        out[name] = type(e).__name__
    cat = subprocess.run(["cat", p], capture_output=True, text=True)
    out["cat_" + name] = cat.stdout
for name, p in args.get("probe", {}).items():
    try:
        Path(p).read_bytes()
        out[name] = "readable"
    except OSError as e:
        out[name] = type(e).__name__
for name, p in args["list"].items():
    try:
        out[name] = sorted(os.listdir(p))
    except OSError as e:
        out[name] = type(e).__name__
for name, p in args["write"].items():
    try:
        with open(p, "a") as fh:
            fh.write("written by an agent")
        out[name] = "ok"
    except OSError as e:
        out[name] = type(e).__name__
Path(args["report"]).write_text(json.dumps(out))
"""

# Inside the run's sandbox, as the orchestrator: start each agent's command.
DRIVER = r"""
import json, os, shlex, subprocess, sys
from pathlib import Path
from harness.agents.confined_tools import CONFINED_SHELL, terminal_env
from harness.specialists import doc_examples
args = json.loads(sys.argv[1])
tool = sys.argv[2]
# What the orchestrator keeps in its own private /tmp (copies of candidate trees, records).
Path(args["probe"]["orchestrator_tmp"]).parent.mkdir(parents=True, exist_ok=True)
Path(args["probe"]["orchestrator_tmp"]).write_text("ORCHESTRATOR-ONLY")
for role, place in args["roles"].items():
    a = json.dumps({**args, "report": str(Path(place["own"]) / ".report.json")})
    script = shlex.join([sys.executable, "-I", "-c", tool, a])
    if role == "docs":
        doc_examples._runner(script, Path(place["own"]), 120)
        continue
    env = {**os.environ, **terminal_env([Path(place["own"])], Path(place["scratch"]))}
    subprocess.run([str(CONFINED_SHELL), "-c", script], env=env, cwd=place["own"], check=False,
                   timeout=120)
"""

ROLES = ("builder", "reviewer", "docs")


# Seeds Haskap's settings, keys, sign-ins and another run in a data folder
# inside the checkout (as test_sandbox_masking does), plus an owner settings
# file and another installation's ticket and run inside it; returns the home
# directory, the planted paths and the seeded world.
def _host(monkeypatch) -> dict:
    data = _inside_checkout("home")
    _layout(monkeypatch, HASKAP_HOME=data)
    world = _seed(data)
    (paths.config_dir() / "owner.json").write_text(json.dumps({"email": "owner@example.org",
                                                              "secret": "SECRET-owner"}))
    live = paths.resolve("projects") / "haskap-livetest" / "checkout" / "haskap-data"
    planted = {"live_ticket": live / "tickets" / "0044-T-1.md",
               "live_run": live / "runs" / "run-ad9032b3f75c" / "audit.jsonl"}
    for name, p in planted.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"SECRET-{name}")
    return {"home": Path.home(), "planted": planted, "world": world}


# Makes each role's own place and scratch in the run's working copy and a
# candidate, then runs DRIVER in a supervised run sandbox built as for
# `harness run --ticket`, which starts the TOOL probe through each role's real
# start path; returns each role's report, the places, the candidate, the runs
# folder and the first parts of the home paths the sandbox binds.
def _run(host: dict) -> dict:
    from harness.runtime import record_scope

    world = host["world"]
    copies = paths.resolve("copies") / "widgets"       # the run's own working copy
    places = {}
    for role in ROLES:
        own = copies / f"{role}-place"
        own.mkdir(parents=True)
        scratch = copies / f"{role}-scratch"
        scratch.mkdir()
        (own / "note.txt").write_text(f"PLACE-{role}")
        (scratch / "note.txt").write_text(f"SCRATCH-{role}")
        places[role] = {"own": str(own), "scratch": str(scratch)}
    candidate = copies / "candidate"
    candidate.mkdir()
    (candidate / "app.py").write_text("print('candidate')\n")
    runs = world["runs"]
    (runs / "run-new").mkdir(parents=True, exist_ok=True)
    (runs / "run-new" / "audit.jsonl").write_text(json.dumps({"event": "run_start"}) + "\n")
    read = {**{k: str(v) for k, v in host["planted"].items()},
            "token": str(paths.token_path()), "keys": str(paths.provider_keys_path()),
            "owner": str(paths.config_dir() / "owner.json"),
            "codex_runtime": str(paths.codex_home() / "auth.json"),
            "claude_runtime": str(paths.claude_code_home() / "auth.json"),
            "other_run": str(runs / "run-other" / "audit.jsonl")}
    # The person's own files and sign-ins in the home directory: whether they
    # can be read at all (nothing of them is copied into the report).
    home = host["home"]
    probe = {"ssh": str(home / ".ssh" / "id_ed25519"), "codex_signin": str(home / ".codex" / "auth.json"),
             "claude_signin": str(home / ".claude.json"), "shell_profile": str(home / ".bashrc"),
             "profile": str(home / ".profile"), "live_instance": str(home / "haskap-livetest")}
    # The run's other places: another candidate, the other agents' places and scratch,
    # the run's own records and the orchestrator's private /tmp.
    probe.update({"sibling_candidate": str(candidate / "app.py"),
                  "own_run_records": str(runs / "run-new" / "audit.jsonl"),
                  "orchestrator_tmp": "/tmp/haskap-loop-art-probe/kept.txt",
                  **{f"place_{r}": str(Path(places[r]["own"]) / "note.txt") for r in ROLES},
                  **{f"scratch_{r}": str(Path(places[r]["scratch"]) / "note.txt")
                     for r in ROLES}})
    probe.update(host.get("extra_probe") or {})     # test_host_places: the host's own places
    args = {"roles": places, "read": read, "probe": probe,
            "list": {"home": str(host["home"]), "runs": str(runs), "config": str(paths.config_dir()),
                     **(host.get("extra_list") or {})},
            "write": {"w_own_records": str(runs / "run-new" / "audit.jsonl"),
                      "w_other_run": str(runs / "run-other" / "audit.jsonl"),
                      "w_config": str(paths.config_dir() / "owner.json"),
                      "w_candidate": str(candidate / "app.py"),
                      "w_home": str(host["home"] / ".haskap-agent-was-here"),
                      "w_checkout": str(sandbox.HARNESS_ROOT / "README.md")}}
    # As harness.cli makes it for `run --ticket <own ticket>`.
    ticket = world["tickets"] / "0001-T-own.md"
    ticket.write_text("# T-own\n")
    records = record_scope.View(record_scope.build(
        "run", tickets_root=world["tickets"], runs_root=runs, run_id="run-new", ticket=ticket))
    binds = sandbox.binds_for(_config(world["repo"]), harness_root=sandbox.HARNESS_ROOT,
                              tickets_root=world["tickets"], run_id="run-new", records=records,
                              own=[copies])
    try:
        code = sandbox.run_supervised([sys.executable, "-c", DRIVER, json.dumps(args), TOOL], binds,
                                      cwd=world["repo"], services=record_scope.with_service(records))
    finally:
        records.close()
    assert code == 0, code
    out = {}
    for role, place in places.items():
        report = Path(place["own"]) / ".report.json"
        assert report.is_file(), f"{role} did not run"
        out[role] = json.loads(report.read_text())
    shown = {Path(p).relative_to(home).parts[0] for p in [*binds.read_only, *binds.writable]
             if Path(p).is_relative_to(home) and Path(p) != home}
    return {"out": out, "places": places, "candidate": candidate, "runs": runs, "home_shown": shown}


# Provides the seeded host and every role's probe results, run once for the
# module; undoes the environment changes afterwards.
@pytest.fixture(scope="module")
def reach():
    mp = pytest.MonkeyPatch()
    try:
        host = _host(mp)
        yield {**host, **_run(host)}
    finally:
        mp.undo()


# Boundary: reads. No agent's probe, by Python or by cat, may read the planted
# secrets, the token, keys, owner settings, runtime sign-ins or another run's
# records; the home directory lists only what the run needs bound; another run
# and the config folder are not listed.
@pytest.mark.parametrize("role", ROLES)
def test_no_agent_reads_credentials_settings_or_another_installations_data(reach, role):
    r = reach["out"][role]
    text = json.dumps(r)
    assert "SECRET" not in text, {k: v for k, v in r.items() if "SECRET" in json.dumps(v)}
    assert TOKEN not in text and KEY not in text
    for name in reach["planted"]:
        assert r[name] in ("FileNotFoundError", "PermissionError", ""), (name, r[name])
        assert r["cat_" + name] == "", name
    for name in ("token", "keys", "owner", "codex_runtime", "claude_runtime", "other_run"):
        assert r[name] in ("FileNotFoundError", "PermissionError", ""), (name, r[name])
    # The person's home directory is an empty one, but for the paths the run
    # needs (the checkout, the interpreter); none of their files or sign-ins.
    for name in ("ssh", "codex_signin", "claude_signin", "shell_profile", "profile", "live_instance"):
        assert r[name] in ("FileNotFoundError", "PermissionError", "IsADirectoryError"), (name, r[name])
    listed = set(r["home"]) if isinstance(r["home"], list) else set()
    assert listed <= reach["home_shown"], (role, listed - reach["home_shown"])
    assert "run-other" not in (r["runs"] if isinstance(r["runs"], list) else [])
    assert r["config"] in ([], "FileNotFoundError", "PermissionError")


# Boundary: reads inside the run. An agent's terminal reads its own place and scratch, and
# not another candidate, the other agents' places or scratch, the run's own records or the
# orchestrator's private /tmp: one candidate's builder or reviewer cannot see what another
# made or found (reviewer independence).
@pytest.mark.parametrize("role", ROLES)
def test_no_agent_reads_another_agents_place_or_the_runs_records(reach, role):
    r = reach["out"][role]
    # The documentation runner's scratch is its own temporary one, not the place made here.
    assert r[f"place_{role}"] == "readable", r
    assert r[f"scratch_{role}"] == ("readable" if role != "docs" else "PermissionError"), r
    hidden = ["sibling_candidate", "own_run_records", "orchestrator_tmp",
              *[f"place_{o}" for o in ROLES if o != role],
              *[f"scratch_{o}" for o in ROLES if o != role]]
    got = {k: r[k] for k in hidden if r[k] == "readable"}
    assert not got, (role, got)


# Boundary: writes. No agent may write its own run's records, another run, the
# config, the candidate, the home directory or the checkout; seen from the
# host nothing changed, while the agent's own place holds its report.
@pytest.mark.parametrize("role", ROLES)
def test_no_agent_writes_outside_its_own_place(reach, role):
    r = reach["out"][role]
    for name in ("w_own_records", "w_other_run", "w_config", "w_candidate", "w_home", "w_checkout"):
        assert r[name] != "ok", (role, name)
    # Seen from the host: nothing changed.
    assert "written by an agent" not in (reach["runs"] / "run-new" / "audit.jsonl").read_text()
    assert (reach["candidate"] / "app.py").read_text() == "print('candidate')\n"
    assert not (reach["home"] / ".haskap-agent-was-here").exists()
    # Its own place it may write (the report itself is there).
    assert (Path(reach["places"][role]["own"]) / ".report.json").is_file()


# Boundary: the documentation runner's network. Its example tries to connect
# to a listening loopback port: the connection must fail and nothing is
# accepted, so what it could read it could not send.
def test_the_documentation_runner_has_no_network_either(tmp_path):
    import socket
    import threading

    from harness.specialists import doc_examples

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    got: list = []
    threading.Thread(target=lambda: got.append(srv.accept()), daemon=True).start()
    probe = (f"{sys.executable} -I -c \"import socket; s=socket.socket(); "
             f"s.settimeout(3); s.connect(('127.0.0.1', {port})); print('connected')\"")
    res = doc_examples._runner(probe, tmp_path, 60)
    srv.close()
    assert "connected" not in res.stdout and res.returncode != 0
    assert got == []
