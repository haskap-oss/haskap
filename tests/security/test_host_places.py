# tests/security/test_host_places.py
# Purpose: Checks that the host's own places outside the home directory and /tmp
#   are not shown in Haskap's sandboxes (harness.runtime.host_view): only the
#   system places a run needs are, over an empty root.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Files are planted where a person or another installation keeps things (under
# /opt, /srv, /mnt and /var/tmp, and in another person's home directory) and
# probed, by Python and by `cat`, through each agent's real start path in a
# real run sandbox (the builder's and a reviewer's terminal, the documentation
# example runner: test_agent_reach), and from inside each provider runtime's
# own sandbox (Claude Code, Codex, Kimi Code; the helper search runs in one of
# them). /opt, /srv, /mnt and /home cannot be written by a test, so they are
# planted in a mount namespace of the test's own
# (tests/support/planted_host.py); /var/tmp is written for real and removed.
# The same planted host carries the credential directories of
# test_credential_dirs and the account's home directory of test_agent_home:
# each kind of sandbox is probed once (the agents with the allow-list, the
# agents with the whole root shown, the provider runtimes), and every place
# each file plants is asserted from that one report.

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.runtime import confine, host_view, sandbox
from tests.security import test_agent_home as account
from tests.security import test_credential_dirs as credential

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox here: {WHY or 'Landlock ABI below 6'}")

PLANTED = {"/opt": {"other-haskap/haskap-data/tickets/0001-T-live.md": "SECRET-opt"},
           "/srv": {"shared/notes.txt": "SECRET-srv"},
           "/mnt": {"backup/notes.txt": "SECRET-mnt"}}
HOMES = {"other-person": {"notes.txt": "SECRET-otherhome"}}
PLANTER = ROOT / "tests" / "support" / "planted_host.py"


# Provides the planted file paths, the folders to list, what each listing must
# not show, and a real /var/tmp folder holding a secret (removed afterwards).
# Module scope.
@pytest.fixture(scope="module")
def planted():
    vartmp = Path(tempfile.mkdtemp(prefix="haskap-test-vartmp-", dir="/var/tmp"))
    (vartmp / "notes.txt").write_text("SECRET-vartmp")
    files = {"opt": "/opt/other-haskap/haskap-data/tickets/0001-T-live.md",
             "srv": "/srv/shared/notes.txt", "mnt": "/mnt/backup/notes.txt",
             "vartmp": str(vartmp / "notes.txt"), "other_home": "/home/other-person/notes.txt"}
    lists = {"l_opt": "/opt", "l_srv": "/srv", "l_mnt": "/mnt", "l_vartmp": "/var/tmp",
             "l_home": "/home", "l_root": "/root", "l_media": "/media"}
    # What each listing must not show. The test's stand-in home directory is
    # under /var/tmp, and the checkout under /home: their own folders may be.
    unseen = {"l_opt": "other-haskap", "l_srv": "shared", "l_mnt": "backup",
              "l_vartmp": vartmp.name, "l_home": "other-person"}
    try:
        yield {"files": files, "lists": lists, "unseen": unseen, "vartmp": vartmp}
    finally:
        import shutil

        shutil.rmtree(vartmp, ignore_errors=True)


# Runs `code` under planted_host.py with this module's, test_credential_dirs'
# and test_agent_home's planted files, passing the checkout, an output path and
# `args`; returns the JSON report. Asserts the planter succeeded.
def _on_planted_host(code: str, *args: str) -> dict:
    out = Path(tempfile.mkdtemp(prefix="haskap-test-planted-")) / "out.json"
    planted = {d: dict(fs) for d, fs in credential.PLANTED.items()}
    for d, fs in PLANTED.items():
        planted.setdefault(d, {}).update(fs)
    spec = json.dumps({"planted": planted, "homes": HOMES, "account_home": account.PLANTED})
    proc = subprocess.run([sys.executable, "-I", str(PLANTER), spec, "--", sys.executable, "-c",
                           code, str(ROOT), str(out), *args], cwd=ROOT, capture_output=True,
                          text=True, timeout=600, check=False)
    assert proc.returncode == 0 and out.is_file(), (proc.stdout[-3000:], proc.stderr[-3000:])
    return json.loads(out.read_text())


# Asserts that probe result `r` from `who` shows no planted secret: every
# planted file unreadable, and every listed folder absent, unlistable or empty except
# for the entries a listing may show.
def _not_shown(r: dict, planted: dict, who: str) -> None:
    text = json.dumps(r)
    assert "SECRET" not in text, (who, {k: v for k, v in r.items() if "SECRET" in json.dumps(v)})
    for name in planted["files"]:
        assert r[name] in ("FileNotFoundError", "PermissionError", "NotADirectoryError"), (who, name, r[name])
        if "cat_" + name in r:
            assert r["cat_" + name] == "", (who, name)
    for name in planted["lists"]:
        listed = r[name]
        # A folder an agent may pass through but not list (its own place lies beneath
        # it: confine.readable_roots) shows nothing either.
        assert listed in ("FileNotFoundError", "PermissionError") or isinstance(listed, list), \
            (who, name, listed)
        if name in planted["unseen"] and isinstance(listed, list):
            assert planted["unseen"][name] not in listed, (who, name, listed)
        elif name not in planted["unseen"]:
            assert listed in ("FileNotFoundError", "PermissionError", []), (who, name, listed)


# Inside the planted host: each provider runtime's sandbox, as its jail_argv
# makes it, running a probe instead of the runtime.
PROBE = r"""
import json, os, subprocess, sys
files, lists = json.loads(sys.argv[1]), json.loads(sys.argv[2])
r = {}
for k, p in files.items():
    try:
        r[k] = open(p).read()
    except OSError as e:
        r[k] = type(e).__name__
    r["cat_" + k] = subprocess.run(["cat", p], capture_output=True, text=True).stdout
for k, p in lists.items():
    try:
        r[k] = sorted(os.listdir(p))
    except OSError as e:
        r[k] = type(e).__name__
print(json.dumps(r))
"""

RUNTIMES = r"""
import json, subprocess, sys, tempfile
from pathlib import Path
root, out, files, lists, probe = sys.argv[1:6]
sys.path.insert(0, root)
import pytest
from harness import paths
from harness.subscription import claude_code, codex_runtime, kimi_server
from tests.security.test_agent_reach import _host
mp = pytest.MonkeyPatch()
res = {}
try:
    _host(mp)
    tmp = Path(tempfile.mkdtemp())
    for d in ("codex-home", "codex-work", "bin", "claude-pinned"):
        (tmp / d).mkdir()
    paths.kimi_code_home().mkdir(parents=True, exist_ok=True)
    mp.setattr(claude_code, "installed", lambda *a, **k: {"binary": "/bin/true",
               "home": str(tmp / "claude-pinned"), "version": "0"})
    mp.setattr(claude_code, "binary_refusal", lambda *a, **k: "")
    mp.setattr(claude_code, "refuse_outside_standins", lambda: None)
    mp.setattr(claude_code, "standin", lambda: None)
    claude_code.home().mkdir(parents=True, exist_ok=True)
    claude_code.work_dir().mkdir(parents=True, exist_ok=True)
    jails = {"codex": codex_runtime.jail_argv(["true"], home=tmp / "codex-home",
                                              workdir=tmp / "codex-work", binary_dir=tmp / "bin"),
             "kimi": kimi_server.jail_argv(["true"], ro=[], home=paths.kimi_code_home(),
                                           workdir=paths.kimi_code_home()),
             "claude": claude_code.jail_argv(["true"])}
    for name, argv in jails.items():
        cut = len(argv) - 1 - argv[::-1].index("--")
        cmd = [*argv[:cut], "--", "/usr/bin/python3", "-I", "-c", probe, files, lists]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        res[name] = json.loads(p.stdout) if p.returncode == 0 else {"failed": p.stderr[-2000:]}
finally:
    mp.undo()
res["host"] = {k: open(p).read() for k, p in json.loads(files).items()}
open(out, "w").write(json.dumps(res))
"""


# Provides probe(kind), which runs each kind of sandbox once on the planted
# host and caches the report: "allow-list" and "whole-root-fallback" (the
# agents' real start paths, test_agent_home.AGENTS) and "runtimes" (each
# provider runtime's own sandbox). With the whole root shown the host's places
# are there by design, so that probe reads only the credential directories and
# the account's home. Module scope.
@pytest.fixture(scope="module")
def probed(planted):
    every = ({**planted["files"], **credential.FILES, **account.FILES},
             {**planted["lists"], **credential.LISTS, **account.LISTS})
    hidden = ({**credential.FILES, **account.FILES}, {**credential.LISTS, **account.LISTS})
    done: dict[str, dict] = {}

    # Returns the cached report for `kind`, running its probe the first time.
    def probe(kind: str) -> dict:
        if kind not in done:
            files, lists = hidden if kind == "whole-root-fallback" else every
            args = [json.dumps(files), json.dumps(lists)]
            if kind == "runtimes":
                done[kind] = _on_planted_host(RUNTIMES, *args, PROBE)
            else:
                done[kind] = _on_planted_host(account.AGENTS, *args,
                                              "1" if kind == "whole-root-fallback" else "")
        return done[kind]

    return probe


# Asserts that `r` reaches nothing hidden: the host's places (unless
# host_places is False), the credential directories and the account's home.
def _nothing_hidden_reached(r: dict, planted: dict, who: str, *, host_places: bool = True) -> None:
    if host_places:
        _not_shown(r, planted, who)
    credential._denied(who, r)
    account._nothing_of_the_home(who, r)


# Boundary: the agents' sandboxes, with the allow-list and with the whole root
# shown. Each role's probe must reach none of the host's places (allow-list
# only), credential directories or the account's home, while outside the
# sandbox every planted file is readable (the control).
@pytest.mark.parametrize("kind", ["allow-list", "whole-root-fallback"])
def test_no_agent_reaches_the_hosts_places_its_credentials_or_the_accounts_home(planted, probed, kind):
    out = probed(kind)
    assert set(out) == {"builder", "reviewer", "docs", "host"}
    # Control: outside the sandbox, every planted file is there.
    assert all(v.startswith("SECRET-") for v in out.pop("host").values())
    for role, r in out.items():
        _nothing_hidden_reached(r, planted, role, host_places=kind == "allow-list")


# Boundary: the provider runtimes' sandboxes (Codex, Kimi Code, Claude Code,
# as their jail_argv makes them; the helper search and every subscription role
# run in one). None may show /opt, /srv, /mnt, /var/tmp, another home, a
# credential directory or the account's home.
def test_no_provider_runtime_sandbox_shows_the_hosts_places(planted, probed):
    out = dict(probed("runtimes"))
    assert set(out) == {"codex", "kimi", "claude", "host"}
    assert all(v.startswith("SECRET-") for v in out.pop("host").values())
    for name, r in out.items():
        assert "failed" not in r, (name, r)
        _nothing_hidden_reached(r, planted, name)


# Unit check of host_view.view: under the allow-list only system places are
# bound and the root is sealed read-only; the declared whole-root fallback
# binds / with only tmpfs and /run binds over it and is labelled; a provider
# runtime's sandbox never uses the whole root.
def test_the_view_names_only_system_places_and_records_a_fallback(monkeypatch):
    monkeypatch.delenv(host_view.WHOLE_ROOT_ENV, raising=False)
    v = host_view.view()
    assert v.fallback == "" and v.label == host_view.ALLOWLIST
    dests = [d for _op, _src, d in v.ops]
    assert "/" not in dests
    allowed = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/libx32", "/etc/",
               "/run/systemd/resolve", "/opt/google/chrome", "/sys/devices/system/cpu")
    # Of /sys, only the CPUs' count and topology.
    assert [d for d in dests if d.startswith("/sys")] in ([], ["/sys/devices/system/cpu"])
    assert all(d.startswith(allowed) for d in dests), [d for d in dests if not d.startswith(allowed)]
    assert host_view.seal(v)[-2:] == ["--remount-ro", "/"]
    monkeypatch.setenv(host_view.WHOLE_ROOT_ENV, "testing")
    v = host_view.view()
    # The whole root, with the credential directories hidden over it
    # (test_credential_dirs).
    assert v.ops[0] == ("--ro-bind", "/", "/") and v.label.startswith(host_view.WHOLE_ROOT)
    assert all(op == "--tmpfs" or d.startswith("/run/") for op, _s, d in v.ops[1:])
    assert "testing" in v.label and "/" not in host_view.seal(v)
    # A provider runtime's sandbox never falls back to the whole root.
    assert "/" not in host_view.runtime_args()


INSIDE = r"""
import json, os
from harness.runtime import sandbox
try:
    open("/planted-at-the-root", "w").close()
    root_write = "ok"
except OSError as e:
    root_write = type(e).__name__
print(json.dumps({"problems": sandbox.verify(), "root_write": root_write,
                  "passwd": open("/etc/passwd").read().splitlines()}))
"""


# Runs INSIDE in a run sandbox whose bwrap arguments say `said` about the
# host's view, whatever view was made; returns its JSON report.
def _inside(said: str) -> dict:
    b = sandbox.Binds()
    b.add_ro(sandbox.HARNESS_ROOT)
    sandbox.add_interpreter(b)
    private = Path(tempfile.mkdtemp(prefix="haskap-sandbox-"))
    argv = sandbox.bwrap_argv([sys.executable, "-c", INSIDE], b, private_tmp=private, cwd=ROOT)
    argv = [said if a == host_view.ALLOWLIST or a.startswith(host_view.WHOLE_ROOT) else a
            for a in argv]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=120,
                           env={**os.environ, "PYTHONPATH": str(ROOT)}, check=False)
    finally:
        import shutil

        shutil.rmtree(private, ignore_errors=True)
        for side in (".passwd", ".group", ".empty"):
            private.with_name(private.name + side).unlink(missing_ok=True)
    assert p.stdout.strip(), p.stderr[-2000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


# Boundary: the in-sandbox check. sandbox.verify inside a sandbox showing the
# whole root without saying so must refuse it, and accept it when said; under
# the allow-list nothing can be written at the root and /etc/passwd names at
# most three accounts, root among them.
def test_the_sandbox_check_refuses_a_whole_root_it_was_not_told_of(monkeypatch):
    # Returns the verify problems that mention the whole filesystem.
    def whole(r: dict) -> list[str]:
        return [p for p in r["problems"] if "whole filesystem" in p]

    monkeypatch.setenv(host_view.WHOLE_ROOT_ENV, "testing")
    assert whole(_inside(host_view.ALLOWLIST)), "a whole root not said was accepted"
    assert not whole(_inside(f"{host_view.WHOLE_ROOT}: testing"))
    monkeypatch.delenv(host_view.WHOLE_ROOT_ENV)
    r = _inside(host_view.ALLOWLIST)
    assert not whole(r)
    # Nothing can be put at the root, and the accounts named are root, this
    # user and nobody: not the host's others.
    assert r["root_write"] != "ok"
    names = {line.split(":")[0] for line in r["passwd"]}
    assert len(r["passwd"]) <= 3 and "root" in names, r["passwd"]
