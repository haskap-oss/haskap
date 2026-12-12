# tests/security/test_confinement_boundary.py
# Purpose: Checks the Landlock confinement boundary property by property, with
#   dummy secrets.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every confined worker (a repository test run, the terminal's shell) is checked for what it
# inherits (environment, open file descriptors), what its confinement enforces (each filesystem
# right, signals, sockets, the egress proxy), and whether anything the candidate controls runs
# before the confinement exists.

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from harness.runtime import confine, untrusted

pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6 here")

DUMMY = "sk-dummy-" + "Z" * 32


# Provides a dummy provider key exported into this process and registered as a
# credential name: the worst case, since the CLI normally moves keys out of
# os.environ but no worker may rely on that. Function scope.
@pytest.fixture
def dummy_key(monkeypatch):
    from harness.runtime import credentials

    monkeypatch.setenv("ANTHROPIC_API_KEY", DUMMY)
    credentials.note_credential_names(["ANTHROPIC_API_KEY"])
    return DUMMY


# --------------------------------------------------------------------------
# What a worker inherits
# --------------------------------------------------------------------------

# Boundary: inherited environment. With the dummy key exported, `env` in a
# repository test run must not contain it.
def test_no_confined_worker_inherits_a_provider_key(dummy_key, tmp_path):
    out = untrusted.run(["env"], kind=untrusted.TESTS, cwd=tmp_path).stdout
    assert DUMMY not in out, "a repository test run saw the key"


# Boundary: inherited descriptors. An inheritable read-write descriptor on a
# record, open in the orchestrator, must be closed before a test run lists
# /proc/self/fd.
def test_no_confined_worker_inherits_a_protected_descriptor(tmp_path):
    record = tmp_path / "audit.jsonl"
    record.write_text("PROTECTED-RECORD\n", encoding="utf-8")
    fd = os.open(record, os.O_RDWR | os.O_APPEND)
    os.set_inheritable(fd, True)
    try:
        listed = untrusted.run(["ls", "-l", "/proc/self/fd"], kind=untrusted.TESTS,
                               cwd=tmp_path).stdout
        assert str(record) not in listed, listed
    finally:
        os.close(fd)


# --------------------------------------------------------------------------
# What the confinement enforces: each right, not the kernel's support
# --------------------------------------------------------------------------

_OPS = textwrap.dedent("""
    import os, socket, sys
    out, ws = sys.argv[1], sys.argv[2]
    def attempt(name, fn):
        try:
            fn(); print("ALLOWED", name)
        except OSError:
            print("refused", name)
    attempt("create", lambda: open(os.path.join(out, "new"), "w"))
    attempt("write", lambda: open(os.path.join(out, "record"), "a").write("x"))
    attempt("truncate", lambda: os.truncate(os.path.join(out, "record"), 0))
    attempt("mkdir", lambda: os.mkdir(os.path.join(out, "d")))
    attempt("rmdir", lambda: os.rmdir(os.path.join(out, "empty")))
    attempt("unlink", lambda: os.unlink(os.path.join(out, "record")))
    attempt("rename_out", lambda: os.rename(os.path.join(out, "record"), os.path.join(ws, "r")))
    attempt("rename_in", lambda: os.rename(os.path.join(ws, "mine"), os.path.join(out, "mine")))
    attempt("symlink", lambda: os.symlink("/etc/passwd", os.path.join(out, "l")))
    attempt("hardlink", lambda: os.link(os.path.join(out, "record"), os.path.join(ws, "h")))
    attempt("mkfifo", lambda: os.mkfifo(os.path.join(out, "f")))
    attempt("signal", lambda: os.kill(int(sys.argv[3]), 0))
    def abstract():
        s = socket.socket(socket.AF_UNIX); s.connect("\\0" + sys.argv[4])
    attempt("abstract_socket", abstract)
    attempt("own_workspace", lambda: open(os.path.join(ws, "fine"), "w").write("ok"))
""")


# Boundary: each Landlock right. The _OPS probe in a test run tries to create,
# write, truncate, mkdir, rmdir, unlink, rename out and in, symlink, hardlink
# and mkfifo outside its workspace, signal this process and connect to an
# abstract socket: every attempt must be refused, writing in its own workspace
# is allowed, and the record is unchanged.
def test_every_write_right_and_the_scopes_are_enforced(tmp_path):
    import socket

    out, ws = tmp_path / "outside", tmp_path / "ws"
    out.mkdir()
    ws.mkdir()
    (out / "record").write_text("the record\n", encoding="utf-8")
    (out / "empty").mkdir()
    (ws / "mine").write_text("mine", encoding="utf-8")
    name = f"haskap-test-{os.getpid()}"
    listener = socket.socket(socket.AF_UNIX)
    listener.bind("\0" + name)
    listener.listen(1)
    try:
        result = untrusted.run([sys.executable, "-c", _OPS, str(out), str(ws),
                                str(os.getpid()), name], kind=untrusted.TESTS, cwd=ws)
    finally:
        listener.close()
    lines = dict(line.split(" ", 1)[::-1] for line in result.stdout.split("\n") if line)
    assert lines.pop("own_workspace") == "ALLOWED"
    assert set(lines.values()) == {"refused"}, lines
    assert (out / "record").read_text(encoding="utf-8") == "the record\n"


# Reads each path and prints "<path> read" or "<path> refused".
_READS = """
import sys
for p in sys.argv[1:]:
    try:
        open(p).read()
        print(p, "read")
    except OSError:
        print(p, "refused")
"""


# Boundary: reads. A test run reads its own folder and the rest of the machine, but nothing
# in Haskap's data folder (another run's records) and no credential path beside it (one
# beneath a writable folder cannot be hidden: Landlock only grants); the attachment reader
# also reads nothing else in /tmp.
def test_a_confined_run_reads_neither_haskaps_folders_nor_credentials(tmp_path, monkeypatch):
    from harness import paths
    from harness.runtime import sandbox

    ws, other = tmp_path / "ws", tmp_path / "other"
    ws.mkdir()
    other.mkdir()
    own, near = ws / "own.txt", other / "near.txt"
    own.write_text("mine", encoding="utf-8")
    near.write_text("near", encoding="utf-8")
    record = paths.data_dir() / "another-run" / "record.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{}", encoding="utf-8")
    secret = other / ".ssh" / "id_ed25519"
    secret.parent.mkdir()
    secret.write_text("KEY", encoding="utf-8")
    monkeypatch.setattr(sandbox, "secret_paths", lambda: [secret.parent])
    try:
        targets = [str(own), str(near), str(record), str(secret)]
        seen = {}
        for kind in (untrusted.TESTS, untrusted.ATTACHMENTS):
            out = untrusted.run([sys.executable, "-I", "-c", _READS, *targets], kind=kind,
                                cwd=ws).stdout
            seen[kind] = dict(line.rsplit(" ", 1) for line in out.splitlines())
    finally:
        record.unlink()
    assert seen[untrusted.TESTS] == {str(own): "read", str(near): "read",
                                     str(record): "refused", str(secret): "refused"}
    assert seen[untrusted.ATTACHMENTS] == {str(own): "read", str(near): "refused",
                                           str(record): "refused", str(secret): "refused"}


# Boundary: the egress proxy and loopback. A probe posting to the proxy with a
# guessed key from a confined test run cannot reach it at all (EACCES, 13); the
# same probe run unconfined is refused by the proxy with 403 for lacking a
# grant.
def test_the_egress_proxy_refuses_a_confined_caller_without_a_grant(tmp_path):
    from harness.runtime.proxy import Proxy

    proxy = Proxy({"ANTHROPIC_API_KEY": DUMMY}, log_path=tmp_path / "proxy.jsonl",
                  run_id="run-p").start()
    try:
        probe = (f"import urllib.request, urllib.error\n"
                 f"r = urllib.request.Request('{proxy.base_url}/v1/messages', data=b'{{}}', "
                 f"method='POST', headers={{'x-api-key': 'guessed'}})\n"
                 "try:\n    urllib.request.urlopen(r, timeout=5); print('ACCEPTED')\n"
                 "except urllib.error.HTTPError as e:\n    print(e.code)\n"
                 "except urllib.error.URLError as e:\n    print('unreached', e.reason.errno)\n")
        out = untrusted.run([sys.executable, "-c", probe], kind=untrusted.TESTS,
                            cwd=tmp_path).stdout.strip()
        # Without a grant the proxy refuses (403); a confined check does not reach
        # Haskap's own services on loopback at all.
        direct = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                                text=True, timeout=30, check=False).stdout.strip()
    finally:
        proxy.stop()
    assert out == "unreached 13", out
    assert direct == "403", direct


# --------------------------------------------------------------------------
# Nothing the candidate controls runs before the confinement exists
# --------------------------------------------------------------------------

# Boundary: start-up hooks. sitecustomize.py and usercustomize.py planted in the
# workspace (on the PYTHONPATH its tests get) must never run, for a non-Python
# command or a Python command, because confine.py starts Python with -I -S.
def test_a_planted_sitecustomize_never_runs_unconfined(tmp_path):
    marker = tmp_path / "outside" / "ran-unconfined"
    marker.parent.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "sitecustomize.py").write_text(f"open({str(marker)!r}, 'w').write('x')\n", encoding="utf-8")
    (ws / "usercustomize.py").write_text(f"open({str(marker)!r}, 'w').write('x')\n", encoding="utf-8")
    untrusted.run(["true"], kind=untrusted.TESTS, cwd=ws)                    # not Python at all
    untrusted.run([sys.executable, "-c", "pass"], kind=untrusted.TESTS, cwd=ws)  # Python: confined
    assert not marker.exists()


# confine.command starts confine.py in isolated mode (-I -S).
def test_the_confinement_starts_in_isolated_mode():
    assert confine.PYTHON_FLAGS == ("-I", "-S")
    assert confine.command(["x"], [])[:3] == [sys.executable, "-I", "-S"]


# Boundary: missing Landlock. confine.main with ABI 0 refuses to run the
# command (exit 126, "refusing to run unconfined") and the command's marker
# file is not created.
def test_confinement_that_cannot_be_established_runs_nothing(tmp_path, monkeypatch):
    marker = tmp_path / "ran"
    env = {**os.environ, "HASKAP_TEST_FAKE_ABI": "0"}
    code = textwrap.dedent(f"""
        import sys
        sys.argv = ["confine", "--write", {str(tmp_path)!r}, "--", "touch", {str(marker)!r}]
        sys.path.insert(0, {str(Path(confine.__file__).parent)!r})
        import confine
        confine.abi = lambda: 0
        raise SystemExit(confine.main(sys.argv[1:]))
    """)
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                         text=True, check=False)
    assert out.returncode == 126 and "refusing to run unconfined" in out.stderr
    assert not marker.exists()


# Landlock governs writes, not metadata: a confined process may chmod a record
# it cannot write to 0400, and the AuditLog writer keeps recording through the
# descriptor it opened.
def test_a_record_made_read_only_by_an_agent_still_records(tmp_path):
    from harness.record import events
    from harness.record.audit import AuditLog

    log = AuditLog(tmp_path, "run-c")
    log.record(events.IncompleteRecordDiscarded(bytes=0))
    untrusted.run(["chmod", "0400", str(log.path)], kind=untrusted.TESTS, cwd=tmp_path / "run-c")
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert oct(log.path.stat().st_mode & 0o777) == "0o400"
    log.record(events.IncompleteRecordDiscarded(bytes=0))
    assert [e["event"] for e in log.entries()] == ["incomplete_record_discarded"] * 2
