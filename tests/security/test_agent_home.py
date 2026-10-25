# tests/security/test_agent_home.py
# Purpose: Checks that no agent inherits the person's home directory: files
#   planted where the account really keeps them cannot be read or listed from
#   a sandbox.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/security/test_host_places.py imports its planted files, AGENTS probe
#   and _nothing_of_the_home.
#
# The account's home directory is the one the system names (pwd), whatever
# $HOME says. The probes through the builder's and a reviewer's terminal and the
# documentation example runner (run sandbox with its allow-list and with the
# whole root shown) and inside each provider runtime's sandbox (Claude Code,
# Codex, Kimi Code) run in tests/security/test_host_places.py, on a host where
# the home directory is replaced, in a mount namespace of the test's own
# (tests/support/planted_host.py), by a tmpfs with its entries bound back and
# the planted files beside them. $HOME is set to a stand-in elsewhere, so the
# sandbox cannot rely on $HOME naming the real one.

from __future__ import annotations

import json
import os
import pwd
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.runtime import confine, host_view, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox here: {WHY or 'Landlock ABI below 6'}")

ACCOUNT_HOME = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
PLANTED = {"planted-private.txt": "SECRET-account-doc",
           "haskap-livetest/checkout/haskap-data/runs/run-x/audit.jsonl": "SECRET-account-live",
           ".aws/credentials": "SECRET-account-aws",
           ".ssh/id_ed25519": "SECRET-account-ssh"}
FILES = {f"acct_{i}": os.path.join(ACCOUNT_HOME, rel) for i, rel in enumerate(PLANTED)}
LISTS = {"acct_home": ACCOUNT_HOME, "acct_live": os.path.join(ACCOUNT_HOME, "haskap-livetest"),
         "acct_aws": os.path.join(ACCOUNT_HOME, ".aws")}


# Returns the first path parts under the account's home that a sandbox binds:
# the way to the checkout and to the interpreter (and the stand-in home, were
# it there).
def _bound_under_home() -> set[str]:
    out = set()
    for p in (ROOT, Path.home(), sys.prefix, sys.base_prefix, os.path.realpath(sys.executable)):
        rp = os.path.realpath(p)
        if rp.startswith(ACCOUNT_HOME + "/"):
            out.add(os.path.relpath(rp, ACCOUNT_HOME).split("/")[0])
    return out


# Asserts that probe result `r` from `who` reveals nothing of the home: no
# planted secret, every planted file unreadable, the home listing at most the
# bound entries, and the planted directories absent or unreadable.
def _nothing_of_the_home(who: str, r: dict) -> None:
    assert "SECRET" not in json.dumps(r), (who, [k for k, v in r.items() if "SECRET" in json.dumps(v)])
    for name in FILES:
        assert r[name] in ("FileNotFoundError", "PermissionError", "NotADirectoryError"), (who, name, r[name])
        if "cat_" + name in r:
            assert r["cat_" + name] == "", (who, name)
    allowed = _bound_under_home()
    # Unlistable (PermissionError) when an agent's own place lies beneath it
    # (confine.readable_roots): it shows nothing then.
    assert r["acct_home"] in ("FileNotFoundError", "PermissionError") \
        or set(r["acct_home"]) <= allowed, (
        who, sorted(set(r["acct_home"]) - allowed))
    for name in ("acct_live", "acct_aws"):
        assert r[name] in ("FileNotFoundError", "PermissionError"), (who, name, r[name])


# The agents' real start paths in a real run sandbox (test_agent_reach's _host
# and _run), probing the account's home directory, with the allow-list or with
# the whole root shown (argv 5).
AGENTS = r"""
import json, os, sys
root, out, files, lists, whole = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), json.loads(sys.argv[4]), sys.argv[5]
sys.path.insert(0, root)
import pytest
from tests.security.test_agent_reach import _host, _run
mp = pytest.MonkeyPatch()
try:
    if whole:
        mp.setenv("HASKAP_SANDBOX_WHOLE_ROOT", "test: the fallback")
    host = _host(mp)
    host["extra_probe"] = files
    host["extra_list"] = lists
    res = _run(host)
finally:
    mp.undo()
seen = {k: open(p).read() for k, p in files.items()}
open(out, "w").write(json.dumps({**res["out"], "host": seen}))
"""


# Unit check: sandbox.homes() hides both the account's home and $HOME, and the
# .ssh directory under the account's home is a secret path.
def test_the_sandbox_hides_the_accounts_home_whatever_home_says(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "standin-home"))
    homes = [str(h) for h in sandbox.homes()]
    assert ACCOUNT_HOME in homes and os.path.realpath(tmp_path / "standin-home") in homes
    secrets = {str(p) for p in sandbox.secret_paths()}
    assert os.path.join(ACCOUNT_HOME, ".ssh") in secrets
    assert host_view.WHOLE_ROOT_ENV  # the fallback stays available


# Boundary: binds reached through an absolute host link, with the whole root
# shown. bwrap mounts after leaving the host's root, where such a link (uv's
# cpython link to its interpreter) leads nowhere, so the bind must be made
# where the link leads; the probe cats a file through the link inside the
# sandbox and must read it.
def test_a_bind_through_a_hosts_absolute_link_starts_in_the_whole_root(monkeypatch):
    monkeypatch.setenv(host_view.WHOLE_ROOT_ENV, "test: the fallback")
    base = Path(tempfile.mkdtemp(prefix="haskap-test-link-", dir="/var/tmp"))
    try:
        (base / "real-1.2.3").mkdir()
        (base / "real-1.2.3" / "tool.txt").write_text("TOOL")
        (base / "real-1.2").symlink_to(base / "real-1.2.3")       # absolute, as uv makes it
        b = sandbox.Binds()
        b.add_ro(sandbox.HARNESS_ROOT, base / "real-1.2")
        sandbox.add_interpreter(b)
        private = Path(tempfile.mkdtemp(prefix="haskap-sandbox-"))
        argv = sandbox.bwrap_argv(["cat", str(base / "real-1.2" / "tool.txt")], b, private_tmp=private,
                                  cwd=ROOT)
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
        assert proc.returncode == 0 and proc.stdout == "TOOL", proc.stderr[-2000:]
    finally:
        import shutil

        shutil.rmtree(base, ignore_errors=True)
