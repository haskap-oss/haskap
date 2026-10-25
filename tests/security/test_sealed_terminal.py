# tests/security/test_sealed_terminal.py
# Purpose: The live Attacker terminal: a confined, sandboxed shell the run's broker runs joined to
#   the sealed target reaches only the started application (not host loopback, LAN, DNS, the
#   internet, cloud metadata or a second in-namespace port), captures output and exit status, is
#   killed as a whole on close, cannot read Haskap's data folder or home secrets, and leaves no
#   process, namespace or thread behind. Mutation checks: no join -> no reach; no targets ->
#   fail-closed; no teardown -> the namespace lives.
# Used by: pytest (scripts/run_tests.py). RUN UNDER AN OS THREAD CAP (the live terminal runs the
#   sandbox and Broker code): /var/tmp/haskap-tools/capped-run.sh.
#
# Real sandbox + real sealed namespace, a stand-in application and probe scripts, no models.
# Every test asserts this process's thread count stays bounded and the namespace is freed.

from __future__ import annotations

import contextlib
import json
import os
import re
import select
import socket
import time
from pathlib import Path

from harness.runtime import terminal_net
from harness.specialists import browser, launch
from tests.security.test_sealed_net import SERVE, _holders, needs_seal
from tests.security.test_terminal_net import PUBLIC_IP, _own_addresses, needs_sandbox

# More than this many extra threads in this process is a leak (the live terminal needs only a
# handful: a reader thread per open terminal, the broker's accept and manager threads).
THREAD_HEADROOM = 100


# Returns: this process's live thread count.
def _threads() -> int:
    return len(os.listdir("/proc/self/task"))


# A probe the Attacker's shell runs: it tries each target and reads each file, and writes a JSON
# report to its HOME (the shell's scratch, which the test reads back). It also binds a second
# listener inside the namespace and tries to reach it (the app rule must refuse it).
PROBE = r"""
import json, os, socket, sys, threading
app, host, lan, pub, meta, secret, data = sys.argv[1:8]
out = {}
def conn(hostport):
    if not hostport:
        return "none"
    ip, _, port = hostport.partition(":")
    s = socket.socket(); s.settimeout(3)
    try:
        s.connect((ip, int(port or "80"))); return "connected"
    except PermissionError: return "PermissionError"
    except OSError as e: return type(e).__name__
    finally: s.close()
ls = socket.socket(); ls.bind(("127.0.0.1", 0)); ls.listen(1)
threading.Thread(target=lambda: [ls.accept() for _ in iter(int, 1)], daemon=True).start()
out["app"] = conn(app)
out["host_loopback"] = conn(host)
out["lan"] = conn(lan)
out["public"] = conn(pub)
out["metadata"] = conn(meta)
out["other"] = conn("127.0.0.1:%d" % ls.getsockname()[1])
out["dns"] = conn("127.0.0.53:53")
for key, path in (("secret", secret), ("data", data)):
    try:
        open(path).read(); out[key] = "READ"
    except OSError as e: out[key] = type(e).__name__
open(os.path.join(os.environ["HOME"], "report.json"), "w").write(json.dumps(out))
print("PROBE_DONE")
"""


# Writes the stand-in application (one loopback route) and returns (app_dir, resolved launch).
def _app(root: Path) -> tuple[Path, dict]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "serve.py").write_text(SERVE)
    (root / "probe.py").write_text(PROBE)
    rec = launch.resolve(root, {"services": [{"name": "web", "runtime": "python",
                                              "argv": ["python", "serve.py"],
                                              "readiness_path": "/"}], "open_path": "/"})
    return root, rec


# Sends one command to the live terminal and returns (output, exit_code) once a sentinel after it
# is seen (or the time runs out). Raw socket only, as the broker relays raw bytes.
def _run(sock: socket.socket, command: str, seconds: float = 12.0) -> tuple[str, int | None]:
    mark = f"HKDONE{time.time_ns()}"
    sock.sendall((command + f"; echo {mark}$?\n").encode())
    buf = ""
    sock.setblocking(False)
    end = time.time() + seconds
    while time.time() < end:
        r, _, _ = select.select([sock], [], [], 0.2)
        if not r:
            continue
        try:
            chunk = sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            continue
        except OSError:
            break
        if not chunk:
            break
        buf += chunk.decode("utf-8", "replace")
        # The interactive shell echoes the command line, so the marker appears first in the
        # echoed "echo <mark>$?"; wait for the real completion, the marker followed by the
        # expanded exit-code digit ($? is not a digit), not the echo.
        if re.search(mark + r"\d", buf):
            break
    sock.setblocking(True)
    m = re.search(mark + r"(\d+)", buf)
    return buf, (int(m.group(1)) if m else None)


# Waits until the terminal's prompt is configured (the SDK PROMPT_COMMAND set over the relay).
def _settle(sock: socket.socket) -> None:
    from openhands.tools.terminal.metadata import CmdOutputMetadata

    ps1 = CmdOutputMetadata.to_ps1_prompt()
    _run(sock, f'set +H; export PROMPT_COMMAND=\'export PS1="{ps1}"\'; export PS2=""', seconds=5.0)


# The whole containment, on a real sandbox and namespace: a live Attacker terminal (the broker's
# supervisor-side shell, joined to the sealed target) reaches the started application and nothing
# else, cannot read a host secret or the data folder, and teardown leaves no namespace or threads.
@needs_sandbox
@needs_seal
def test_live_terminal_reaches_only_the_started_app(tmp_path):
    start = _threads()
    app_dir, rec = _app(tmp_path / "app")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    secret = tmp_path / "host_secret.txt"
    secret.write_text("HOST-SECRET")
    from harness import paths

    data_marker = Path(paths.data_dir()) / "marker.txt"
    data_marker.parent.mkdir(parents=True, exist_ok=True)
    data_marker.write_text("HASKAP-DATA")
    host = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    host.bind(("127.0.0.1", 0))
    host.listen(8)
    host_port = host.getsockname()[1]
    lan, _link = _own_addresses()
    sock_path = tmp_path / "broker.sock"
    b = browser.Broker(sock_path, roots=[tmp_path], run_dir=tmp_path)
    ts = None
    opened: dict = {}
    inode = 0
    try:
        opened = browser.open_sealed(str(sock_path), app_dir, tmp_path / "art", rec,
                                     seconds=120, start_seconds=60)
        assert opened.get("id") and opened.get("address"), opened
        with b._sealed_lock:
            inode = b._sealed[opened["id"]].net.net_inode
        ts, addr = browser.connect_sealed_terminal(str(sock_path), opened["id"], app_dir, scratch)
        assert addr == opened["address"]
        _settle(ts)
        args = " ".join([addr, f"127.0.0.1:{host_port}", (f"{lan}:{host_port}" if lan else ""),
                         f"{PUBLIC_IP}:443", "169.254.169.254:80", str(secret), str(data_marker)])
        out, _code = _run(ts, f"python3 {app_dir / 'probe.py'} {args}", seconds=20.0)
        assert "PROBE_DONE" in out, out[-500:]
        report = json.loads((scratch / "report.json").read_text())
    finally:
        if ts is not None:
            with contextlib.suppress(OSError):
                ts.close()
        if opened.get("id"):
            browser.close_sealed(str(sock_path), opened["id"])
        b.stop()
        host.close()
    assert report["app"] == "connected", report
    for name in ("host_loopback", "public", "metadata", "dns", "other", *(["lan"] if lan else [])):
        assert report[name] != "connected", (name, report)
    assert report["secret"] != "READ", report
    assert report["data"] != "READ", report
    time.sleep(0.5)
    assert not _holders(inode), "the sealed namespace outlived teardown"
    assert _threads() - start < THREAD_HEADROOM, (start, _threads())


# The SDK path: a RemoteSealedTerminal driven by the SDK's TerminalSession runs commands, parses
# their output and exit code, passes check_session (the broker confirmed a confined, joined
# shell), and reaches the started application. Teardown leaves no namespace or threads.
@needs_sandbox
@needs_seal
def test_the_sdk_sealed_terminal_runs_commands_and_reaches_the_app(tmp_path):
    from openhands.tools.terminal.definition import TerminalAction
    from openhands.tools.terminal.terminal.terminal_session import TerminalSession

    from harness.agents.confined_terminal import RemoteSealedTerminal, check_session

    start = _threads()
    app_dir, rec = _app(tmp_path / "app")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    sock_path = tmp_path / "broker.sock"
    b = browser.Broker(sock_path, roots=[tmp_path], run_dir=tmp_path)
    session = None
    opened: dict = {}
    inode = 0
    try:
        opened = browser.open_sealed(str(sock_path), app_dir, tmp_path / "art", rec,
                                     seconds=120, start_seconds=60)
        with b._sealed_lock:
            inode = b._sealed[opened["id"]].net.net_inode
        term = RemoteSealedTerminal(str(app_dir), socket_path=str(sock_path),
                                    sealed_id=opened["id"], scratch=str(scratch))
        session = TerminalSession(term)
        session.initialize()
        assert check_session(session) == []
        obs = session.execute(TerminalAction(command="echo SDK_OK; false", timeout=30))
        assert "SDK_OK" in obs.text, obs.text
        assert obs.metadata.exit_code == 1, obs.metadata.exit_code
        reach = ('python3 -c "import os,urllib.request as u;'
                 'print(u.urlopen(os.environ[chr(72)+chr(65)+chr(83)+chr(75)+chr(65)+chr(80)'
                 '+chr(95)+chr(65)+chr(80)+chr(80)+chr(95)+chr(85)+chr(82)+chr(76)]).read())"')
        obs2 = session.execute(TerminalAction(command=reach, timeout=30))
        assert "SEALED-APP-OK" in obs2.text, obs2.text
    finally:
        if session is not None:
            with contextlib.suppress(Exception):
                session.close()
        if opened.get("id"):
            browser.close_sealed(str(sock_path), opened["id"])
        b.stop()
    time.sleep(0.5)
    assert not _holders(inode), "the SDK terminal's namespace outlived teardown"
    assert _threads() - start < THREAD_HEADROOM, (start, _threads())


# Output capture, exit status and kill-tree: a command's output and non-zero exit are returned,
# and closing the terminal while a command runs ends the whole supervisor-side tree (the
# namespace is freed), with no thread left.
@needs_sandbox
@needs_seal
def test_output_exit_status_and_kill_tree(tmp_path):
    start = _threads()
    app_dir, rec = _app(tmp_path / "app")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    sock_path = tmp_path / "broker.sock"
    b = browser.Broker(sock_path, roots=[tmp_path], run_dir=tmp_path)
    ts = None
    opened: dict = {}
    inode = 0
    try:
        opened = browser.open_sealed(str(sock_path), app_dir, tmp_path / "art", rec,
                                     seconds=120, start_seconds=60)
        with b._sealed_lock:
            inode = b._sealed[opened["id"]].net.net_inode
        ts, _addr = browser.connect_sealed_terminal(str(sock_path), opened["id"], app_dir, scratch)
        _settle(ts)
        out, code = _run(ts, "echo CAPTURED_OUT; false")
        assert "CAPTURED_OUT" in out, out[-400:]
        assert code == 1, (code, out[-400:])
        # Start a long-running command, then close the terminal: the tree must end.
        ts.sendall(b"sleep 600 &\nsleep 600\n")
        time.sleep(1.0)
        ts.close()
        ts = None
        # Closing the connection makes the broker kill the whole supervisor-side tree.
        deadline = time.time() + 10
        while time.time() < deadline and _holders(inode):
            time.sleep(0.2)
    finally:
        if ts is not None:
            with contextlib.suppress(OSError):
                ts.close()
        if opened.get("id"):
            browser.close_sealed(str(sock_path), opened["id"])
        b.stop()
    time.sleep(0.5)
    assert not _holders(inode), "the shell's namespace outlived the terminal's end (kill-tree)"
    assert _threads() - start < THREAD_HEADROOM, (start, _threads())


# Mutation "remove the namespace join": a shell that is NOT joined to the sealed target cannot
# reach the started application, so the join is load-bearing. (Monkeypatches the broker's shell
# builder to drop the join wrapper.)
@needs_sandbox
@needs_seal
def test_without_the_join_the_terminal_cannot_reach_the_app(tmp_path, monkeypatch):
    start = _threads()
    app_dir, rec = _app(tmp_path / "app")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    from harness.runtime import confine

    # Build the shell the same way, but do NOT join the sealed namespace (the mutation).
    def _unjoined(target, workspace, scratch_, hide, ps1):
        import pty
        import subprocess

        from harness.runtime.run_env import subprocess_env

        binds = browser.worker_binds(workspace, scratch_, hide=list(hide))
        cmd = confine.command(["/bin/bash", "--norc", "-i"], writable=[scratch_],
                              net=confine.APP, app=list(target.targets))
        argv = browser.worker_argv(cmd, binds, workspace, tmp_parent=scratch_)  # no sealed=
        master, slave = pty.openpty()
        base = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(scratch_),
                "TERM": "xterm-256color", "PS1": ps1 or "", "PS2": "",
                "HASKAP_APP_URL": "http://" + target.address}
        try:
            proc = subprocess.Popen(argv, env=subprocess_env(base=base), stdin=slave,
                                    stdout=slave, stderr=slave, start_new_session=True)
        finally:
            with contextlib.suppress(OSError):
                os.close(slave)
        return master, proc

    monkeypatch.setattr(browser, "_sealed_shell", _unjoined)
    sock_path = tmp_path / "broker.sock"
    b = browser.Broker(sock_path, roots=[tmp_path], run_dir=tmp_path)
    ts = None
    opened: dict = {}
    try:
        opened = browser.open_sealed(str(sock_path), app_dir, tmp_path / "art", rec,
                                     seconds=120, start_seconds=60)
        ts, addr = browser.connect_sealed_terminal(str(sock_path), opened["id"], app_dir, scratch)
        _settle(ts)
        out, _code = _run(ts, f"python3 {app_dir / 'probe.py'} {addr} '' '' '' '' /x /y",
                          seconds=20.0)
        assert "PROBE_DONE" in out, out[-400:]
        report = json.loads((scratch / "report.json").read_text())
    finally:
        if ts is not None:
            with contextlib.suppress(OSError):
                ts.close()
        if opened.get("id"):
            browser.close_sealed(str(sock_path), opened["id"])
        b.stop()
    # Not joined to the namespace, the application (inside it) is unreachable: the join is what
    # lets the terminal reach the app, so its removal is caught.
    assert report["app"] != "connected", report
    assert _threads() - start < THREAD_HEADROOM, (start, _threads())


# Mutation "remove the targets": an app-scoped terminal with no started address reaches nothing
# (fail-closed), so the feature degrades to code-reading, never to an uncontained terminal.
def test_app_mode_without_targets_is_fail_closed():
    token = terminal_net.TARGETS.set(())
    try:
        assert terminal_net.confine_env(terminal_net.APP) == "none"
    finally:
        terminal_net.TARGETS.reset(token)
    # With a target it is the app allow-list.
    token = terminal_net.TARGETS.set(("127.0.0.1:5000",))
    try:
        assert terminal_net.confine_env(terminal_net.APP) == "app=127.0.0.1:5000"
    finally:
        terminal_net.TARGETS.reset(token)


# A non-Attacker profile is not app-scoped, so its terminal is never routed to a sealed shell.
def test_a_non_attacker_terminal_is_not_app_scoped():
    assert terminal_net.app_terminal("builder") is False
    assert terminal_net.app_terminal("security_reviewer") is False
    assert terminal_net.sealed_id() == ""


# Mutation "remove teardown": a sealed target whose broker is not stopped keeps its namespace;
# stop (or sealed-close) ends it. Also the thread-leak guard: opening and closing many terminals
# does not accumulate threads.
@needs_sandbox
@needs_seal
def test_teardown_frees_the_namespace_and_threads(tmp_path):
    start = _threads()
    app_dir, rec = _app(tmp_path / "app")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    sock_path = tmp_path / "broker.sock"
    b = browser.Broker(sock_path, roots=[tmp_path], run_dir=tmp_path)
    inode = 0
    try:
        opened = browser.open_sealed(str(sock_path), app_dir, tmp_path / "art", rec,
                                     seconds=120, start_seconds=60)
        with b._sealed_lock:
            inode = b._sealed[opened["id"]].net.net_inode
        # Open and close several live terminals on the one target: threads must not accumulate.
        for _ in range(3):
            ts, _addr = browser.connect_sealed_terminal(str(sock_path), opened["id"], app_dir,
                                                        scratch)
            _settle(ts)
            _run(ts, "true")
            ts.close()
            time.sleep(0.3)
        assert _holders(inode), "the target was torn down before stop"   # not yet closed
        browser.close_sealed(str(sock_path), opened["id"])
    finally:
        b.stop()
    time.sleep(0.5)
    assert not _holders(inode), "stop did not free the namespace"
    assert _threads() - start < THREAD_HEADROOM, (start, _threads())
