# tests/execution/test_high_file_descriptors.py
# Purpose: Checks that the waits a long-running UI or run process makes on a descriptor work when
#   that descriptor is numbered 1024 or higher (select cannot take one): a pinned process's end
#   (harness.runtime.run_control._ended), the Claude usage read (harness.providers.quota_claude),
#   and the package proxy's relay (harness.runtime.terminal_net._relay). Also checks that the
#   usage read finds an answer that arrives in the same write as an earlier line, and that
#   what a long-running process repeats (a UI's audit events, a dropped audit log, a stopped
#   model-call proxy) leaves no descriptor open, that a closed role-call tool server
#   (harness.subscription.tool_server) ends its connections and threads, and that each socket
#   service's stop ends its accept loop and the connections it still serves
#   (harness.runtime.served), the entry run's services' too (harness.entries: risk, ask,
#   meter, skill and sign-in hold services; the risk service's event loop is closed), and that
#   Copilot's tool gate keeps no thread or connection of a bridge that ended. And the
#   agents' confined terminals
#   (harness.agents.confined_terminal): one whose pty is numbered 1024 or higher works, and
#   terminals opened and closed one after another leave no pty descriptor or reader thread.
# Used by: pytest (scripts/run_tests.py collects it).
# Every process here is a stand-in started by this test; nothing is sent anywhere.

from __future__ import annotations

import contextlib
import json
import os
import resource
import socket
import subprocess
import sys
import threading
import time

import pytest

from harness.providers import quota_claude
from harness.runtime import run_control, terminal_net
from harness.subscription import claude_code

LOW = 1100


# Fixture: this process with every descriptor below LOW open (on /dev/null), so the next one
# opened is numbered LOW or higher; the soft open-file limit is raised for it and put back
# afterwards with the descriptors closed.
@pytest.fixture
def high_fds():
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard != resource.RLIM_INFINITY and hard < LOW + 100:
        pytest.skip(f"the open-file limit ({hard}) is below {LOW + 100}")
    if soft != resource.RLIM_INFINITY and soft < LOW + 100:
        resource.setrlimit(resource.RLIMIT_NOFILE, (LOW + 100, hard))
    held = []
    try:
        while True:
            fd = os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC)
            if fd >= LOW:
                os.close(fd)
                break
            held.append(fd)
        yield
    finally:
        for fd in held:
            os.close(fd)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


# A pinned process's pidfd numbered 1024 or higher: _ended says it runs, then that it ended,
# and signal_group reaches it (no ValueError from select).
def test_a_pinned_process_s_end_is_seen_on_a_high_descriptor(high_fds):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                         start_new_session=True)
    try:
        pin = run_control.pin_child(p)
        assert pin is not None
        fd = pin[0]
        try:
            assert fd >= 1024, fd
            assert run_control._ended(fd) is False
            assert run_control._ended(fd, 0.2) is False
            run_control.signal_group(fd, p.pid, 15)
            assert run_control._ended(fd, 10) is True
        finally:
            os.close(fd)
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()


# Returns: get_usage's answer and seconds taken, with Claude Code a stand-in that writes a
#   stray JSON line and the answer in one write, then stays running until its stdin closes
#   (as Claude Code does).
def _usage_read(tmp_path, monkeypatch, timeout: float):
    answer = {"type": "control_response",
              "response": {"request_id": quota_claude.REQUEST_ID, "subtype": "success",
                           "response": {"five_hour": {"utilization": 31}}}}
    script = ("import sys\nsys.stdin.readline()\n"
              f"sys.stdout.write('[1, 2]\\n' + {json.dumps(json.dumps(answer))} + '\\n')\n"
              "sys.stdout.flush()\nsys.stdin.readline()\n")
    monkeypatch.setattr(claude_code, "prepare", lambda: None)
    monkeypatch.setattr(claude_code, "jail_argv", lambda args: [sys.executable, "-c", script])
    monkeypatch.setattr(claude_code, "work_dir", lambda: tmp_path)
    t0 = time.monotonic()
    got = quota_claude.get_usage(timeout=timeout)
    return got, time.monotonic() - t0


# The usage read with its pipe numbered 1024 or higher finds the answer.
def test_the_usage_read_works_on_a_high_descriptor(tmp_path, monkeypatch, high_fds):
    got, _secs = _usage_read(tmp_path, monkeypatch, 20)
    assert got == {"five_hour": {"utilization": 31}}


# The answer arrives in the same write as a line before it, and Claude Code goes on running:
# the read finds it at once, not after its time is up (a buffered reader would hold it while
# the pipe shows nothing more to read).
def test_the_usage_read_finds_an_answer_written_with_an_earlier_line(tmp_path, monkeypatch):
    got, secs = _usage_read(tmp_path, monkeypatch, 15)
    assert got == {"five_hour": {"utilization": 31}}
    assert secs < 10, secs


# The package proxy's relay between sockets numbered 1024 or higher passes bytes both ways and
# ends when the client closes.
def test_the_proxy_relay_works_on_high_descriptors(high_fds):
    client, a = socket.socketpair()
    up, b = socket.socketpair()
    assert min(a.fileno(), b.fileno()) >= 1024
    relay = threading.Thread(target=terminal_net._relay, args=(a, b), daemon=True)
    relay.start()
    try:
        for s in (client, up):
            s.settimeout(10)
        client.sendall(b"hello upstream")
        assert up.recv(100) == b"hello upstream"
        up.sendall(b"hello client")
        assert client.recv(100) == b"hello client"
        client.close()
        relay.join(10)
        assert not relay.is_alive()
        assert b.fileno() == -1, "the relay closes the upstream side"
    finally:
        for s in (client, a, up, b):
            s.close()


# Returns: This process's open descriptors (after a garbage collection) that are files under
#   folder or Unix sockets bound to a path under it: other tests' threads in this worker may
#   open descriptors of their own meanwhile, so only these are counted.
def _open_under(folder) -> list[str]:
    import gc

    gc.collect()
    folder = str(folder)
    bound = {}
    with open("/proc/net/unix") as fh:
        for line in fh.read().splitlines()[1:]:
            parts = line.split()
            if len(parts) > 7:
                bound[parts[6]] = parts[7]
    out = []
    for n in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{n}")
        except OSError:
            continue
        if target.startswith("socket:["):
            target = bound.get(target[len("socket:["):-1], "")
        if target.startswith(folder):
            out.append(target)
    return sorted(out)


# The UI's own audit events (run_orphaned, control_reattached) appended many times to a run whose
# process is gone: each is on the record, and no descriptor stays open for any of them.
def test_the_ui_s_events_keep_no_descriptor_open(tmp_path):
    from harness.record import events
    from harness.record.audit import AuditLog
    from tests.support import audit_fixture as af

    run_dir = af.write(tmp_path / "runs" / "run-gone", af.run_start())
    for _ in range(40):
        assert run_control.append_event(run_dir, "run-gone", events.ControlReattached(pid=1234),
                                        process_gone=True)
    assert _open_under(tmp_path) == []
    got = [e["event"] for e in AuditLog(run_dir.parent, run_dir.name).entries()]
    assert got.count("control_reattached") == 40


# An audit log written and then dropped keeps no descriptor; a closed one opens again on its
# next write.
def test_a_dropped_or_closed_audit_log_keeps_no_descriptor(tmp_path):
    from harness.record import events
    from harness.record.audit import AuditLog

    for i in range(40):
        AuditLog(tmp_path / "runs", f"run-{i}").record(events.ControlReattached(pid=1234))
    assert _open_under(tmp_path) == []
    log = AuditLog(tmp_path / "runs", "run-kept")
    log.record(events.ControlReattached(pid=1234))
    log.close()
    assert _open_under(tmp_path) == []
    log.record(events.ControlReattached(pid=1234))
    assert [e["event"] for e in log.entries()] == ["control_reattached"] * 2
    log.close()


# A model-call proxy started, written to and stopped many times (one per run or turn in one
# process) keeps none of its log descriptors.
def test_a_stopped_proxy_keeps_no_descriptor(tmp_path):
    from harness.runtime import proxy as proxy_mod

    # Starts, records one request and stops a proxy logging into run i.
    def cycle(i: int) -> None:
        p = proxy_mod.Proxy({}, log_path=tmp_path / f"run-{i}" / "proxy.jsonl",
                            run_id=f"run-{i}").start()
        p.state.record_sent({"call_id": f"call-{i}"})
        p.stop()

    for i in range(15):
        cycle(i)
    assert _open_under(tmp_path) == []
    assert (tmp_path / "run-14" / "requests.jsonl").read_text().count("call-14") == 1


# A role call's tool server closed while its runtime still holds a connection (a runtime that
# lives on after the call): the connection is ended (the runtime sees its end), the accept
# thread ends, and nothing of it stays open, call after call.
def test_a_closed_tool_server_keeps_no_connection_or_thread(tmp_path):
    from openhands.sdk import Conversation
    from pydantic import BaseModel

    from harness.agents import roles
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.subscription.plan_role import _placeholder_llm
    from harness.subscription.tool_server import ToolServer
    from tests.support import testroot

    # Minimal response schema for the agent behind the tools.
    class Out(BaseModel):
        answer: str

    repo = tmp_path / "repo"
    repo.mkdir()
    agent = roles.build_agent(
        role=Role.SPEC, spec=ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY"),
        response_schema=Out, usage_id="t", llm=_placeholder_llm(), sandbox_root=repo)
    conv = Conversation(agent=agent, workspace=str(repo), max_iteration_per_run=1,
                        stuck_detection=False)

    # One call: a server, a runtime connection that asks once and stays, then the close.
    # Returns: what the runtime read after the close (b"" when its connection was ended).
    def cycle(servers: list) -> bytes:
        server = ToolServer(conv, socket_path=testroot.tools_socket("close"))
        servers.append(server)
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(10)
        try:
            client.connect(str(server.path))
            client.sendall(b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n')
            assert client.recv(65536)
            server.close()
            try:
                return client.recv(65536)
            except TimeoutError:
                return b"(still open)"
        finally:
            client.close()

    servers: list = []
    for _ in range(10):
        assert cycle(servers) == b""
    end = time.monotonic() + 10
    while any(t.is_alive() for t in _threads_of(servers)) and time.monotonic() < end:
        time.sleep(0.05)
    assert not [t for t in _threads_of(servers) if t.is_alive()], "threads left running"
    assert _open_under("/tmp/haskap-tools-close") == []


# Returns: The live threads running a method of one of servers (its accept loop, a connection).
def _threads_of(servers: list) -> list[threading.Thread]:
    return [t for t in threading.enumerate()
            if getattr(getattr(t, "_target", None), "__self__", None) in servers]


# Starts the service named kind with its socket in folder (an upstream Unix listener there
# for the registry forwarder, which relays to it).
# Returns: (the service, its stop function, the address a client connects to, a cleanup run
#   after the checks).
def _service(kind: str, folder, monkeypatch):
    from pathlib import Path

    folder = Path(folder)
    if kind == "registry-forwarder":
        from harness.specialists import deps
        from tests.support import testroot

        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        up.bind(str(folder / "registry.sock"))
        up.listen(4)
        held: list = []
        threading.Thread(target=lambda: held.append(up.accept()), daemon=True).start()
        svc = deps.Forwarder(str(folder / "registry.sock"), port=testroot.free_port())

        # Closes the upstream stand-in (after the checks: the relay must end without it).
        def cleanup():
            for conn, _ in held:
                conn.close()
            up.close()

        return svc, svc.stop, ("127.0.0.1", svc.port), cleanup
    path = folder / "s.sock"
    if kind == "browser-broker":
        from harness.specialists.browser import Broker

        svc = Broker(path, [folder], folder)
        return svc, svc.stop, str(path), None
    if kind == "record-service":
        from harness.runtime.record_scope import Service

        svc = Service(path, "k", None)
        return svc, svc.stop, str(path), None
    if kind == "protect-service":
        from harness.runtime.protected_fs import Service

        svc = Service(path, "k", lambda: None, [folder])
        return svc, svc.stop, str(path), None
    if kind == "switch-service":
        from harness.runtime.switchgate import Service

        svc = Service(path, "k")
        return svc, svc.stop, str(path), None
    if kind == "switch-gate":
        from harness.runtime import switchgate

        svc = switchgate.Gate()
        svc.listen()
        return svc, svc.close, str(svc._dir / "gate.sock"), None
    if kind == "plan-broker":
        from harness.subscription import broker

        monkeypatch.setattr(broker, "OUTCOME_GRACE", 0.5)
        svc = broker.Broker(path, folder, [folder], key="k", models=set())
        return svc, svc.stop, str(path), None
    if kind == "zai-gate":
        from harness.subscription.zai_gate import Gate

        svc = Gate(("api.z.ai",))
        return svc, svc.close, str(svc.path), None
    raise AssertionError(kind)


# Returns: The descriptors of this process that are TCP sockets on port (either end).
def _tcp_on(port: int) -> list[str]:
    import gc

    gc.collect()
    inodes = set()
    for name in ("tcp", "tcp6"):
        with open(f"/proc/net/{name}") as fh:
            for line in fh.read().splitlines()[1:]:
                parts = line.split()
                if port in (int(parts[1].rsplit(":", 1)[1], 16), int(parts[2].rsplit(":", 1)[1], 16)):
                    inodes.add(parts[9])
    out = []
    for n in os.listdir("/proc/self/fd"):
        with contextlib.suppress(OSError):
            target = os.readlink(f"/proc/self/fd/{n}")
            if target.startswith("socket:[") and target[8:-1] in inodes:
                out.append(target)
    return out


# Each socket service stopped while a client is still connected and silent (a sandboxed
# command that went on holding its connection): the client sees its connection end, the
# service's accept loop and connection threads end, and no descriptor of it stays open.
@pytest.mark.parametrize("kind", ["registry-forwarder", "browser-broker", "record-service",
                                  "protect-service", "switch-service", "switch-gate",
                                  "plan-broker", "zai-gate"])
def test_a_stopped_service_leaves_no_thread_connection_or_descriptor(kind, monkeypatch):
    import shutil
    import tempfile
    from pathlib import Path

    folder = tempfile.mkdtemp(prefix="haskap-served-", dir="/tmp")
    cleanup = None
    try:
        svc, stop, address, cleanup = _service(kind, folder, monkeypatch)
        tcp = isinstance(address, tuple)
        client = socket.socket(socket.AF_INET if tcp else socket.AF_UNIX, socket.SOCK_STREAM)
        # Shorter than any service's own read timeout (the switch gate's is 5 s).
        client.settimeout(3)
        try:
            client.connect(address)
            end = time.monotonic() + 10
            while not svc._conns._open and time.monotonic() < end:
                time.sleep(0.02)
            assert svc._conns._open, "the connection is being served"
            stop()
            try:
                got = client.recv(65536)
            except TimeoutError:
                got = b"(still open)"
            except OSError:
                got = b""
        finally:
            client.close()
        assert got == b"", "the service's connection outlived its stop"
        end = time.monotonic() + 10
        while _threads_of([svc]) and time.monotonic() < end:
            time.sleep(0.05)
        assert not _threads_of([svc]), "threads of the service left running"
        assert (_tcp_on(address[1]) if tcp else _open_under(Path(address).parent)) == []
    finally:
        if cleanup is not None:
            cleanup()
        shutil.rmtree(folder, ignore_errors=True)


# Starts the entry run's service named kind with its socket in folder.
# Returns: (the service, the objects whose methods its threads run).
def _entry_service(kind: str, folder):
    from pathlib import Path

    folder = Path(folder)
    if kind == "risk-service":
        from harness.entries.risk_service import RiskService

        # A checker that is never asked here.
        class Never:
            async def check(self, action, **kw):
                raise AssertionError("not asked")

        svc = RiskService(folder / "risk.sock", Never(), agent="test").start()
        return svc, [svc, svc._loop]
    if kind == "ask-service":
        from harness.entries.ask_person import AskService

        svc = AskService(folder / "ask.sock", folder / "run").start()
        return svc, [svc]
    if kind == "meter-service":
        from harness.entries.meter_service import MeterService

        svc = MeterService(folder / "meter.sock", bound=5).start()
        return svc, [svc]
    if kind == "skill-service":
        from harness.entries.rendered_skills import SkillService

        svc = SkillService(folder / "skill.sock", roots=(folder,), offered=None,
                           record=None).start()
        return svc, [svc]
    if kind == "signin-hold":
        from harness.entries.signin_hold import Service

        svc = Service(folder)
        return svc, [svc]
    raise AssertionError(kind)


# Each service an entry run starts (one per run, in a server that runs many) stopped: its accept
# loop ends (a listener closed without shutdown leaves accept() blocked, and the thread keeps
# the service and what it holds for the process's life), the risk service's event loop is closed
# (its selector and wake-up sockets), and no descriptor of it stays open.
@pytest.mark.parametrize("kind", ["risk-service", "ask-service", "meter-service", "skill-service",
                                  "signin-hold"])
def test_a_stopped_entry_service_ends_its_accept_loop_and_keeps_no_descriptor(kind):
    import shutil
    import tempfile

    folder = tempfile.mkdtemp(prefix="haskap-entry-served-", dir="/tmp")
    try:
        svc, owners = _entry_service(kind, folder)
        end = time.monotonic() + 10
        while not _threads_of(owners) and time.monotonic() < end:
            time.sleep(0.02)
        assert _threads_of(owners), "the service is accepting"
        svc.close()
        end = time.monotonic() + 10
        while _threads_of(owners) and time.monotonic() < end:
            time.sleep(0.05)
        assert not _threads_of(owners), "threads of the service left running"
        if kind == "risk-service":
            assert svc._loop.is_closed()
        assert _open_under(folder) == []
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# Copilot's tool gate: a bridge connection the CLI's bridge ends (each turn's, the CLI having
# exited) ends both of the gate's threads for it and Haskap's side of the connection (the tool
# server sees its end), turn after turn; a closed gate ends its accept loop.
def test_the_copilot_gate_keeps_no_thread_or_connection_of_an_ended_bridge(tmp_path):
    from harness.subscription.copilot_runtime import ToolGate

    upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    upstream.bind(str(tmp_path / "tools.sock"))
    upstream.listen(8)
    gate = ToolGate(tmp_path / "tools.sock")

    # The gate's threads: its accept loop, a bridge connection's and its copy back.
    def threads() -> list[threading.Thread]:
        return [t for t in threading.enumerate()
                if getattr(getattr(t, "_target", None), "__self__", None) is gate
                or getattr(getattr(t, "_target", None), "__qualname__", "") ==
                "ToolGate._serve.<locals>.back"]

    try:
        for _ in range(5):
            bridge = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            bridge.connect(str(gate.path))
            server_side, _ = upstream.accept()
            server_side.settimeout(10)
            bridge.close()
            assert server_side.recv(100) == b"", "Haskap's side of the connection is ended"
            server_side.close()
        end = time.monotonic() + 10
        while len(threads()) > 1 and time.monotonic() < end:
            time.sleep(0.05)
        left = [t._target.__name__ for t in threads()]
        assert left == ["_accept"], f"threads of ended bridges left running: {left}"
        gate.close()
        end = time.monotonic() + 10
        while threads() and time.monotonic() < end:
            time.sleep(0.05)
        assert not threads(), "the gate's accept loop left running"
    finally:
        gate.close()
        upstream.close()


# ------------------------------------------------------------------ the agents' terminals

# Returns: the environment a confined terminal is started with in work, with no network.
def _terminal_env(work) -> dict[str, str]:
    from harness.runtime import confine

    return {"PATH": os.environ["PATH"], "TERM": "xterm", "HOME": str(work),
            confine.ENV_NET: "none", confine.ENV_WRITE: str(work),
            "HASKAP_CONFINE_PYTHON": sys.executable, "HASKAP_CONFINE_PY": str(confine.CONFINE_PY),
            "HASKAP_CONFINE_SHELL": "/bin/bash"}


# Skips the test where the confined shell cannot start (Landlock ABI below 6).
def _needs_landlock() -> None:
    from harness.runtime import confine

    if confine.abi() < 6:
        pytest.skip("Landlock ABI below 6 here")


# Returns: this process's descriptors on a pseudo-terminal (/dev/ptmx or /dev/pts/N).
def _ptys() -> list[str]:
    out = []
    for n in os.listdir("/proc/self/fd"):
        with contextlib.suppress(OSError):
            target = os.readlink(f"/proc/self/fd/{n}")
            if target == "/dev/ptmx" or target.startswith("/dev/pts/"):
                out.append(target)
    return out


# Returns: the live reader threads of the confined terminals.
def _terminal_readers() -> list[threading.Thread]:
    from harness.agents import confined_terminal as ct

    return [t for t in threading.enumerate()
            if isinstance(getattr(getattr(t, "_target", None), "__self__", None),
                          ct.ConfinedSubprocessTerminal)]


# An agent's confined terminal whose pty is numbered 1024 or higher (a long-running server's
# process): the shell answers, a command longer than the SDK's line-by-line threshold (which
# waits for the pty to take more input) runs whole, and a reset's new session answers too.
# With select() the reader ended at once ("filedescriptor out of range in select()").
def test_a_confined_terminal_works_on_a_high_descriptor(tmp_path, high_fds):
    from openhands.tools.terminal.definition import TerminalAction

    from harness.agents import confined_terminal as ct
    from harness.agents.confined_tools import CONFINED_SHELL

    _needs_landlock()
    ex = ct.ConfinedTerminalExecutor(str(tmp_path), shell_path=str(CONFINED_SHELL),
                                     env=_terminal_env(tmp_path))
    try:
        assert ex._session.terminal._pty_master_fd >= 1024
        with terminal_net.recording(tmp_path / "call-run", "builder"):
            out = ex(TerminalAction(command="echo high-$((6*7))"))
            assert "high-42" in out.text, out.text
            # A heredoc of 30 lines: one command, sent line by line.
            lines = "\n".join(f"line-{i}" for i in range(30))
            out = ex(TerminalAction(command=f"tr a-z A-Z <<'END'\n{lines}\nEND"))
            assert "LINE-0" in out.text and "LINE-29" in out.text, out.text
            ex(TerminalAction(command="echo again", reset=True))
            assert ex._session.terminal._pty_master_fd >= 1024
            out = ex(TerminalAction(command="echo after-$((6*7))"))
            assert "after-42" in out.text, out.text
    finally:
        ex.close()


# The polled reader (every Haskap terminal's: local, sealed and macOS) reads what arrives on a
# descriptor numbered 1024 or higher and ends when the other side closes; no confinement needed.
def test_the_terminal_reader_reads_a_high_descriptor(tmp_path, high_fds):
    from harness.agents import confined_terminal as ct

    near, far = socket.socketpair()
    assert near.fileno() >= 1024
    term = ct.ConfinedSubprocessTerminal(str(tmp_path), None, "/bin/bash")
    term._pty_master_fd = near.fileno()
    reader = threading.Thread(target=term._read_output_continuously_pty, daemon=True)
    reader.start()
    try:
        assert term._wait_for_pty_writable(5)
        far.sendall(b"first line\nsecond")
        end = time.monotonic() + 10
        while "second" not in "".join(term.output_buffer) and time.monotonic() < end:
            time.sleep(0.02)
        assert "".join(term.output_buffer) == "first line\nsecond"
        far.close()
        reader.join(10)
        assert not reader.is_alive() and term._reader_finished.is_set()
    finally:
        far.close()
        near.close()


# Confined terminals opened, used, reset and closed one after another in one process (a server's
# agents over a long uptime) leave no pseudo-terminal descriptor and no reader thread behind.
def test_terminals_opened_and_closed_leave_no_descriptor_or_thread(tmp_path):
    from openhands.tools.terminal.definition import TerminalAction

    from harness.agents import confined_terminal as ct
    from harness.agents.confined_tools import CONFINED_SHELL

    _needs_landlock()
    before = len(_ptys())
    for i in range(6):
        ex = ct.ConfinedTerminalExecutor(str(tmp_path), shell_path=str(CONFINED_SHELL),
                                         env=_terminal_env(tmp_path))
        try:
            with terminal_net.recording(tmp_path / "call-run", "builder"):
                assert f"run-{i}" in ex(TerminalAction(command=f"echo run-{i}")).text
                if i % 2:
                    ex(TerminalAction(command="echo reset", reset=True))
        finally:
            ex.close()
    end = time.monotonic() + 10
    while _terminal_readers() and time.monotonic() < end:
        time.sleep(0.05)
    assert not _terminal_readers(), "reader threads left running"
    assert len(_ptys()) <= before, _ptys()
