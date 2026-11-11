# tests/security/test_python_index.py
# Purpose: Checks that a run's installs use only the package indexes named to
#   Haskap, given to uv and pip explicitly, and never an index with credentials.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The indexes are HASKAP_PYTHON_INDEX, HASKAP_PYTHON_EXTRA_INDEX and
# HASKAP_PYTHON_TRUSTED_HOST (harness.runtime.python_index). No host or personal
# pip configuration applies, and an index carrying a user name or password is
# never used. Two index stand-ins (tests/support/pypi_standin.py): the main one
# serves tinypkg, the extra one extrapkg and extrapkg2. Inside a real run
# sandbox, an agent's terminal (its real start path) installs from both with
# uv's pip and downloads with the system's own pip, and Haskap's install of a
# tree's declared dependencies takes one from the extra index.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import paths
from harness.runtime import confine, python_index, record_scope, sandbox, toolchains
from tests.support.pypi_standin import Index

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox here: {WHY or 'Landlock ABI below 6'}")


# Unit check: python_index.settings refuses an extra index with credentials and
# a malformed trusted host without echoing the password; apply sets the uv and
# pip variables to the named indexes and PIP_CONFIG_FILE to /dev/null; a main
# index with credentials is not used; confine.untrusted_environment drops index
# URLs that carry credentials.
def test_the_settings_are_checked_and_given_to_both_installers(monkeypatch):
    monkeypatch.delenv("HASKAP_LOCAL_ONLY", raising=False)
    env = {"HASKAP_PYTHON_INDEX": "https://mirror.example/simple",
           "HASKAP_PYTHON_EXTRA_INDEX": "https://extra.example/simple https://u:pw@private.example/simple",
           "HASKAP_PYTHON_TRUSTED_HOST": "extra.example bad/host"}
    s = python_index.settings(env)
    assert s.index == "https://mirror.example/simple"
    assert s.extra == ["https://extra.example/simple"] and s.trusted == ["extra.example"]
    assert len(s.refused) == 2 and "pw" not in json.dumps(s.refused)
    got = python_index.apply({"PIP_INDEX_URL": "https://u:pw@host.example/simple", "PATH": "/bin",
                              "UV_INDEX": "https://old.example"}, s)
    assert got["UV_DEFAULT_INDEX"] == got["PIP_INDEX_URL"] == s.index
    assert got["UV_INDEX"] == got["PIP_EXTRA_INDEX_URL"] == "https://extra.example/simple"
    assert got["UV_INSECURE_HOST"] == got["PIP_TRUSTED_HOST"] == "extra.example"
    assert got["PIP_CONFIG_FILE"] == "/dev/null" and got["PATH"] == "/bin"
    assert python_index.uv_args(s) == ["--default-index", s.index, "--index", s.extra[0],
                                       "--allow-insecure-host", "extra.example"]
    # A main index with credentials is not used at all, and never reaches untrusted code.
    s = python_index.settings({"HASKAP_PYTHON_INDEX": "https://u:pw@mirror.example/simple"})
    assert s.index == "" and s.refused
    for name in python_index.URL_NAMES:
        assert name not in confine.untrusted_environment({name: "https://x:y@h.example/simple"})
        assert name in confine.untrusted_environment({name: "https://h.example/simple"})


# Provides a Haskap home under .pytest_cache with a clone, run, archive and copy
# roots, and two running index stand-ins named in the HASKAP_PYTHON_* variables;
# yields the config namespace, repository, tickets folder and both indexes, and
# removes the home afterwards. Function scope.
@pytest.fixture
def world(monkeypatch, tmp_path):
    from tests.support import testroot

    # Changing the test data root must not hide the already-installed pinned uv.
    installed_toolchains = toolchains.install_root()
    if toolchains.pinned_uv() is None:
        pytest.skip("the integration probe requires setup's pinned uv")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(installed_toolchains))
    home = ROOT / ".pytest_cache" / f"haskap-test-pyindex-{uuid.uuid4().hex[:10]}"
    home.mkdir(parents=True)
    testroot.own_external(home)
    for name in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
                 "XDG_DATA_HOME", "XDG_CACHE_HOME", "HASKAP_ARCHIVE_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(home))
    repo = paths.clones_root() / "owner" / "shapes"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    cfg = SimpleNamespace(
        repo_path=str(repo), runs_root=paths.resolve("runs"),
        worktree_root=paths.resolve("worktrees"), resolved_archive_root=paths.resolve("archive"),
        resolved_copy_root=paths.resolve("copies"),
        resolved_snapshot_root=paths.resolve("copies") / ".snapshots",
        resolved_project_root=paths.resolve("projects"))
    tickets = paths.resolve("tickets")
    tickets.mkdir(parents=True)
    with Index(tmp_path / "main", ["tinypkg"]) as main, \
            Index(tmp_path / "extra", ["extrapkg", "extrapkg2"]) as extra:
        monkeypatch.setenv("HASKAP_PYTHON_INDEX", main.url)
        monkeypatch.setenv("HASKAP_PYTHON_EXTRA_INDEX", extra.url)
        monkeypatch.setenv("HASKAP_PYTHON_TRUSTED_HOST", "127.0.0.1")
        yield {"cfg": cfg, "repo": repo, "tickets": tickets, "main": main, "extra": extra}
    shutil.rmtree(home, ignore_errors=True)


PROBE = r"""
import json, os, subprocess, sys
from pathlib import Path
args = json.loads(sys.argv[1])
from harness.record.audit import AuditLog
from harness.runtime import run_python
from harness.agents.confined_tools import CONFINED_SHELL, terminal_env
audit = AuditLog(Path(args["runs_root"]), args["run_id"])
rp = run_python.ensure(audit)
assert rp is not None, "run Python setup unavailable: " + (Path(args["runs_root"]) / args["run_id"] / "audit.jsonl").read_text()
work, scratch = rp.place / "work", rp.place / "scratch" / "probe"
work.mkdir(parents=True, exist_ok=True)
scratch.mkdir(parents=True, exist_ok=True)
cmd = ("pip install extrapkg > pip.txt 2>&1; uv pip install tinypkg > uv.txt 2>&1; "
       "python -c 'import tinypkg, extrapkg; print(tinypkg.VALUE, extrapkg.VALUE)' > seen.txt 2>&1; "
       "env | grep -E '^(PIP|UV)_' | sort > env.txt; "
       "/usr/bin/python3 -I -m pip --version > syspip.txt 2>&1 || echo absent > syspip.txt; "
       "/usr/bin/python3 -I -m pip download --no-deps -d dl extrapkg2 > download.txt 2>&1; ls dl > dl.txt; "
       "/usr/bin/python3 -I -m pip config list > pipconf.txt 2>&1; "
       "test -e /etc/pip.conf && echo shown > etc.txt || echo absent > etc.txt")
env = {**os.environ, **terminal_env([work], scratch)}
subprocess.run([str(CONFINED_SHELL), "-c", cmd], env=env, cwd=work, timeout=300, check=False)
tree = rp.place / "tree"
tree.mkdir(exist_ok=True)
(tree / "requirements.txt").write_text("extrapkg2\n")
out = {k: (work / f"{k}.txt").read_text() for k in ("seen", "env", "dl", "pipconf", "etc", "pip", "uv",
                                                    "syspip", "download")}
out["install"] = run_python.install_declared(tree, audit, tree_kind="candidate", candidate_id="c1")
Path(args["report"]).write_text(json.dumps(out))
"""


# Whether /usr/bin/python3 has no pip module, seen from outside the sandbox: the probe
# may skip the system pip's checks only where the system has none.
def _no_system_pip() -> bool:
    if not os.path.exists("/usr/bin/python3"):
        return True
    return subprocess.run(["/usr/bin/python3", "-I", "-c", "import pip"], capture_output=True,
                          timeout=60, check=False).returncode != 0


# Boundary: the run's package index settings. The PROBE program in a supervised
# run sandbox installs with uv's pip and pip from an agent's terminal, downloads
# with the system pip and installs declared dependencies: each installer must
# use only the named indexes, PIP_CONFIG_FILE is /dev/null, /etc/pip.conf is
# absent and pip reports only environment settings.
def test_inside_a_run_both_installers_use_the_indexes_named_to_haskap(world):
    from harness import cli
    from harness.runtime import run_python

    cfg, run_id = world["cfg"], "run-pyidx" + uuid.uuid4().hex[:6]
    args = SimpleNamespace(func=cli.cmd_run, ticket=None, tickets_root=str(world["tickets"]))
    records = record_scope.View(cli._record_scope_for(args, cfg, run_id, []))
    place = cli._python_place(cli.cmd_run, run_id, [])
    binds = sandbox.binds_for(cfg, harness_root=sandbox.HARNESS_ROOT, tickets_root=world["tickets"],
                              run_id=run_id, records=records,
                              own=[*cli._own_places(args, cfg, run_id, []), *place])
    report = Path(cfg.runs_root) / run_id / "probe.json"
    probe = {"run_id": run_id, "runs_root": str(cfg.runs_root), "report": str(report)}
    try:
        code = sandbox.run_supervised([sys.executable, "-c", PROBE, json.dumps(probe)], binds,
                                      cwd=world["repo"], services=record_scope.with_service(records),
                                      env_extra={run_python.ENV: str(place[0])})
    finally:
        records.close()
    assert code == 0
    out = json.loads(report.read_text())
    # uv's pip took one from each index; the system's pip, where the system has one (the
    # desktop app's backend image has none), downloaded from the extra one.
    assert out["seen"].split() == ["tinypkg-ok", "extrapkg-ok"], (out["seen"], out["pip"], out["uv"])
    system_pip = out["syspip"].strip() != "absent"
    assert system_pip or _no_system_pip(), out
    if system_pip:
        assert out["dl"].split() == ["extrapkg2-1.0-py3-none-any.whl"], out["download"]
    assert out["install"] == {"outcome": "installed", "detail": ""}, out["install"]
    env = dict(line.split("=", 1) for line in out["env"].splitlines())
    assert env["PIP_INDEX_URL"] == env["UV_DEFAULT_INDEX"] == world["main"].url
    assert env["PIP_EXTRA_INDEX_URL"] == env["UV_INDEX"] == world["extra"].url
    assert env["PIP_TRUSTED_HOST"] == "127.0.0.1" and env["PIP_CONFIG_FILE"] == "/dev/null"
    # No configuration file of the host's or anyone's: what pip knows is what Haskap named.
    assert out["etc"].strip() == "absent"
    if system_pip:
        assert all(line.startswith(":env:") for line in out["pipconf"].splitlines()
                   if "=" in line), out["pipconf"]
    # Each stand-in was asked for its own packages: returns the package names
    # requested under /simple/ from an index stand-in.
    def asked(idx):
        return {p.strip("/").split("/")[1] for p in idx.requests if p.startswith("/simple/")}
    assert {"extrapkg", "extrapkg2"} <= asked(world["extra"])
    assert "tinypkg" in asked(world["main"])
