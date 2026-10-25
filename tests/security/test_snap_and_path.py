# tests/security/test_snap_and_path.py
# Purpose: Checks that commands in a sandbox resolve only to places the sandbox
#   shows, and that snaps are refused rather than widening it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A snap's command (/snap/bin/<tool>) is a link to /usr/bin/snap, which needs
# /snap, /var/lib/snapd, snapd's socket and a set-user-ID helper (snap-confine)
# under AppArmor: none of it is shown in a sandbox, and showing it would hand
# agents snapd's state and socket. So a basic tool that is a snap is refused
# with a plain reason (the declared whole-root fallback included), /snap/bin
# never stays on a sandbox's PATH, and in the fallback snapd's state is hidden
# like the other credential folders. Checked on a fake snap layout planted in a
# mount namespace of the test's own (tests/support/planted_host.py), and with
# real sandboxes.

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.runtime import confine_check, host_view, sandbox

ROOT = Path(__file__).resolve().parents[2]
PLANTER = ROOT / "tests" / "support" / "planted_host.py"
CAN, WHY = sandbox.available()
needs_sandbox = pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
LINKS = {"/snap": {"bin/haskap-fake-tool": "/usr/bin/snap", "bin/git": "/usr/bin/snap",
                   "haskap-fake-tool/current/bin/tool": "/usr/bin/true"}}

# Run on the planted host: what Haskap makes of the snap layout.
ON_SNAP_HOST = r"""
import json, os, shutil, subprocess, sys, tempfile
root, out = sys.argv[1], sys.argv[2]
sys.path.insert(0, root)
from pathlib import Path
from harness.runtime import host_view, sandbox
res = {"layout": os.readlink("/snap/bin/haskap-fake-tool")}
# A basic tool that is a snap, found first on PATH: refused, declared or not.
os.defpath = ""
os.environ["PATH"] = "/snap/bin:/usr/bin:/bin"
os.environ.pop(host_view.WHOLE_ROOT_ENV, None)
res["refusal"] = host_view.refusal()
os.environ[host_view.WHOLE_ROOT_ENV] = "testing"
res["refusal_declared"] = host_view.refusal()
os.environ["PATH"] = "/usr/bin:/bin"
b = sandbox.Binds()
b.add_ro(sandbox.HARNESS_ROOT)
sandbox.add_interpreter(b)
for whole in (False, True):
    if whole:
        os.environ[host_view.WHOLE_ROOT_ENV] = "testing"
    else:
        os.environ.pop(host_view.WHOLE_ROOT_ENV, None)
    key = "whole" if whole else "allowlist"
    res["path_" + key] = sandbox.path_inside("/snap/bin:/usr/bin:/bin", b)
    res["hidden_" + key] = [str(h) for h in host_view.view().hidden]
    private = Path(tempfile.mkdtemp(prefix="haskap-sandbox-"))
    script = ("command -v haskap-fake-tool || echo missing; "
              "ls -A /var/lib/snapd 2>&1 | wc -l; ls /snap 2>&1 | head -3")
    argv = sandbox.bwrap_argv(["/bin/sh", "-c", script], b, private_tmp=private, cwd=Path(root))
    argv[0] = shutil.which("bwrap")
    p = subprocess.run(argv, capture_output=True, text=True, timeout=120,
                       env={**os.environ, "PATH": res["path_" + key][0]})
    res["inside_" + key] = [p.returncode, p.stdout, p.stderr[-1000:]]
    shutil.rmtree(private, ignore_errors=True)
    for side in (".passwd", ".group", ".empty"):
        private.with_name(private.name + side).unlink(missing_ok=True)
open(out, "w").write(json.dumps(res))
"""


# Runs ON_SNAP_HOST under planted_host.py with the fake snap links and returns
# its JSON results; asserts the planter succeeded.
def _on_snap_host() -> dict:
    out = Path(tempfile.mkdtemp(prefix="haskap-test-snap-")) / "out.json"
    proc = subprocess.run([sys.executable, "-I", str(PLANTER), json.dumps({"links": LINKS}),
                           "--", sys.executable, "-c", ON_SNAP_HOST, str(ROOT), str(out)],
                          cwd=ROOT, capture_output=True, text=True, timeout=600, check=False)
    assert proc.returncode == 0 and out.is_file(), (proc.stdout[-3000:], proc.stderr[-3000:])
    return json.loads(out.read_text())


# Boundary: snaps and PATH, on the planted snap host. git as a snap is refused
# with what to do, with or without the fallback; /snap/bin is dropped from PATH
# with its note; inside the sandbox the snap command is not found. With the
# allow-list /snap is absent; with the whole root /var/lib/snapd is hidden and
# lists empty.
@needs_sandbox
@pytest.mark.skipif(not os.path.isdir("/snap"), reason="no /snap to plant a snap layout over")
def test_a_snap_is_refused_and_never_widens_the_sandbox():
    r = _on_snap_host()
    assert r["layout"] == "/usr/bin/snap"
    # A basic tool that is a snap: refused with what to do, fallback or not.
    for key in ("refusal", "refusal_declared"):
        assert "git is a snap (/snap/bin/git)" in r[key], r[key]
        assert "non-snap build of git or use the pinned toolchain" in r[key]
    for key in ("allowlist", "whole"):
        kept, notes = r["path_" + key]
        assert kept == "/usr/bin:/bin", (key, kept)
        assert notes == ["/snap/bin: snaps' commands; snaps cannot run inside the sandbox"], notes
        code, out, err = r["inside_" + key]
        lines = out.split("\n")
        assert code == 0 and lines[0] == "missing", (key, out, err)
    # Allow-list: neither /snap nor snapd's state is there. Whole root
    # (declared): /snap is (read-only software), snapd's state is hidden.
    assert "No such file" in r["inside_allowlist"][1]
    assert "/var/lib/snapd" not in r["hidden_allowlist"]
    if os.path.isdir("/var/lib/snapd"):
        assert "/var/lib/snapd" in r["hidden_whole"]
        assert r["inside_whole"][1].split("\n")[1].strip() == "0", r["inside_whole"]


# confine_check.is_snap recognises /snap paths only, and a non-snap git gets no
# refusal.
def test_snaps_are_recognised_by_where_they_lead():
    assert confine_check.is_snap("/snap/bin")
    assert confine_check.is_snap("/snap/krita/current/bin/krita")
    assert not confine_check.is_snap("/usr/bin/git") and not confine_check.is_snap("/snapshots/x")
    assert confine_check.snap_refusal("git", "/usr/bin/git") == ""


# Unit check of sandbox.path_inside: shown entries are kept once in order; a
# relative entry, /snap/bin and an entry the sandbox hides are dropped, each
# with its note.
def test_path_entries_a_sandbox_does_not_show_are_dropped_with_why(tmp_path, monkeypatch):
    home = Path(os.path.expanduser("~"))
    b = sandbox.Binds()
    b.add_ro(sandbox.HARNESS_ROOT)
    value = os.pathsep.join(["/usr/bin", "bin", "/snap/bin", str(home / ".local" / "bin"),
                             str(sandbox.HARNESS_ROOT), "/usr/bin"])
    kept, notes = sandbox.path_inside(value, b)
    assert kept.split(os.pathsep) == ["/usr/bin", str(sandbox.HARNESS_ROOT)]
    assert notes == ["bin: a relative PATH entry is not used in a sandbox",
                     "/snap/bin: snaps' commands; snaps cannot run inside the sandbox",
                     f"{home / '.local' / 'bin'}: not shown inside the sandbox"]


# Through the supervisor every run uses: PATH inside holds only what the
# sandbox shows, and the dropped entries with their notes are handed in as
# HASKAP_PATH_DROPPED for the run's first record (run_start.path_dropped).
@needs_sandbox
def test_a_sandboxed_command_gets_only_shown_places_on_its_path(tmp_path, monkeypatch):
    home = Path(os.path.expanduser("~"))
    monkeypatch.setenv("PATH", os.pathsep.join([str(home / ".local" / "bin"), "/snap/bin",
                                                "rel/bin", os.environ["PATH"]]))
    work = tmp_path / "work"
    work.mkdir()
    out = work / "out.json"
    b = sandbox.Binds()
    b.add_ro(sandbox.HARNESS_ROOT)
    sandbox.add_interpreter(b)
    b.add_rw(work)
    code = sandbox.run_supervised(
        [sys.executable, "-I", "-c", ("import json, os, sys; open(sys.argv[1], 'w').write("
         "json.dumps([os.environ['PATH'], os.environ.get('HASKAP_PATH_DROPPED')]))"), str(out)],
        b, cwd=work)
    assert code == 0
    path, dropped = json.loads(out.read_text())
    entries = path.split(os.pathsep)
    assert "/snap/bin" not in entries and "rel/bin" not in entries
    assert str(home / ".local" / "bin") not in entries and "/usr/bin" in entries
    notes = json.loads(dropped)
    assert "/snap/bin: snaps' commands; snaps cannot run inside the sandbox" in notes
    assert f"{home / '.local' / 'bin'}: not shown inside the sandbox" in notes
    assert "rel/bin: a relative PATH entry is not used in a sandbox" in notes
    assert host_view.WHOLE_ROOT_ENV  # the fallback stays a choice, not a default
