# tests/entries/test_signin_hold.py
# Purpose: Checks that a catalog entry's Claude Code on the Claude plan holds the plan's sign-in
#   as Haskap's own do (harness.entries.signin_hold), from outside its jail: a jail on the plan
#   gets Claude Code's own configuration folder, so its renewal spends the stored sign-in every
#   Claude Code of the account uses, and without the hold a Haskap turn and an entry's Claude
#   Code that start together on an expired sign-in both fail. With it: one renewal and both
#   answered, for Claude Code started as its jail starts (StartHold) and for Claude Code an
#   orchestrator starts in its jail through Haskap's wrapper (Service and
#   adapters/_shared/injail/signin_hold.py). The broker chooses which, binds the service's
#   socket only into an orchestrator's jail, and never the lock file; the wrapper asks first.
# Used by: pytest (scripts/run_tests.py collects it). The stand-in for Anthropic
#   (tests/support/claude_standin.py) answers; nothing reaches a provider.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, registry, signin_hold
from harness.subscription import claude_code as cc
from harness.subscription import claude_runtime as cr
from tests.subscriptions.test_claude_refresh import (
    _expire_signin,
    _together,
    _token_requests,
)
from tests.subscriptions.test_claude_runtime import (  # noqa: F401 - the fixture
    _turn,
    world,
)
from tests.support.claude_standin import needs_claude_code

# The dormant sign-in path the provider rules keep Haskap from using, exercised against the
# stand-in only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
CLIENT = ROOT / "adapters" / "_shared" / "injail" / "signin_hold.py"
# The Python a jail runs Haskap's helpers with: the jail's system one, on Windows Haskap's own.
JAIL_PYTHON = "/usr/bin/python3" if sys.platform != "win32" else cc.system_python()
# A program that prints its arguments, then the variable naming the sign-in socket.
ECHO = ("import os, sys; print(' '.join(sys.argv[1:])); "
        "print('HASKAP_SIGNIN_SOCKET=' + os.environ.get('HASKAP_SIGNIN_SOCKET', ''))")
# The plan's own client as an entry starts it (adapters/claude_code_adapter/runner.py).
ARGS = ["-p", "--input-format", "stream-json", "--replay-user-messages", "--output-format",
        "stream-json", "--verbose", "--setting-sources", "", "--tools", "", "--strict-mcp-config",
        "--mcp-config", '{"mcpServers":{}}', "--model", "claude-sonnet-5"]
MSG = json.dumps({"type": "user", "message": {"role": "user", "content": [
    {"type": "text", "text": "hi"}]}}) + "\n"


# Returns: Claude Code (``inner`` before its arguments) in a jail laid out as an entry's on the
#   plan: only Claude Code's configuration folder of Haskap's, read-write; its way out the
#   stand-in; ``socket`` (the service's) bound where the wrapper asks it.
def _entry_jail(inner: list[str], socket: Path | None = None) -> list[str]:
    from harness.runtime import jail

    s = cc.standin()
    fwd = jail.Forward(socket=Path(s["socket"]), forwarder=cc.FORWARD, port=cc.STANDIN_PORT,
                       python=cc.system_python(), inside="/run/haskap-standin.sock",
                       ca=Path(s["ca"]) if s.get("ca") else None)
    mounts = [jail.ro(cc.installed()["home"]), jail.ro(CLIENT.parent), jail.rw(cc.config_dir()),
              jail.rw(cc.signin_dir())]
    if socket is not None:
        mounts.append(("--bind", str(socket), signin_hold.SOCKET_INSIDE))
    where = Path("/tmp") if sys.platform != "win32" else Path(cc.config_dir())
    return jail.argv(jail.JailSpec(chdir=where, mounts=tuple(mounts), forward=fwd),
                     [*inner, *ARGS], missing=RuntimeError("no bwrap"))


# Starts ``argv`` as the broker would (a StartHold followed when ``start`` is given), gives it
# its task and reads its stream to its result. Returns: "OK <text>" or "ERR <text>".
def _entry(argv: list[str], start=None) -> str:
    from harness.runtime.run_env import subprocess_env

    env = subprocess_env(cc.env(), harness_tools=False)
    if start is not None:
        start.begin()
    p = subprocess.Popen(argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    if start is not None:
        start.follow(p)
    p.stdin.write(MSG)
    p.stdin.flush()
    said = "ERR no result"
    for line in p.stdout:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "result":
            said = ("ERR " if ev.get("is_error") else "OK ") + str(ev.get("result"))[:200]
            break
    p.stdin.close()
    p.kill()
    p.wait()
    return said


# Returns: A POSIX sh's start of a command line: /bin/sh, or on Windows the pinned BusyBox's.
def _sh() -> list[str]:
    if sys.platform != "win32":
        return ["/bin/sh", "-c"]
    from harness.runtime import toolchains

    busybox = toolchains.busybox()
    if busybox is None:
        pytest.skip("BusyBox, the shell of commands on Windows, is not installed")
    return [str(busybox), "sh", "-c"]


def _turn_words():
    out = _turn()[2]
    return out.status, cr.failure_of(out)


# The plan's own client as an entry, started together with a Haskap turn on an expired sign-in,
# its start held by the broker: one renewal, both answered.
@pytest.mark.toolchain
@needs_claude_code()
def test_an_entrys_claude_code_and_a_turn_renew_the_sign_in_once(world):  # noqa: F811
    before = _expire_signin(world)
    cc.prepare()
    binary = str(cc.installed()["binary"])
    turn, entry = _together(_turn_words,
                            lambda: _entry(_entry_jail([binary]), signin_hold.StartHold()))
    assert turn == ("completed", None) and entry.startswith("OK"), (turn, entry)
    assert len(_token_requests(world)) - before == 1


# Claude Code an orchestrator starts in its jail through Haskap's wrapper, which asks the
# service bound into the jail first: one renewal, both answered; its end lets the sign-in go.
@pytest.mark.toolchain
@needs_claude_code()
def test_an_orchestrators_claude_code_asks_for_the_sign_in_first(world, tmp_path):  # noqa: F811
    before = _expire_signin(world)
    cc.prepare()
    binary = str(cc.installed()["binary"])
    service = signin_hold.Service(tmp_path)
    try:
        inner = [JAIL_PYTHON, "-I", str(CLIENT), signin_hold.SOCKET_INSIDE, "--", binary]
        turn, entry = _together(_turn_words, lambda: _entry(_entry_jail(inner, service.path)))
        assert turn == ("completed", None) and entry.startswith("OK"), (turn, entry)
        assert len(_token_requests(world)) - before == 1
        # Nothing holds it once that Claude Code has ended.
        with cc.SignInHold(wait=5) as h:
            assert h.held and h.waited < 5
    finally:
        service.close()


# The service: a start waits while another holds the sign-in, and its connection closing (its
# Claude Code ended) lets it go; without the socket the client starts its program as before.
def test_the_service_holds_the_sign_in_for_each_start(tmp_path, monkeypatch):
    from harness.runtime import winsock_unix

    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    service = signin_hold.Service(tmp_path)
    try:
        c = winsock_unix.unix_connect(str(service.path))
        c.sendall(b'{"op": "hold"}\n')
        assert json.loads(c.makefile("rb").readline()) == {"event": "held"}
        assert not cc.SignInHold(wait=0.3).held
        c.close()
        with cc.SignInHold(wait=5) as h:
            assert h.held
    finally:
        service.close()
    done = subprocess.run([sys.executable, "-I", str(CLIENT), str(tmp_path / "none.sock"),
                           "--", sys.executable, "-c", ECHO, "started"], capture_output=True,
                          text=True, timeout=30, check=False)
    assert done.stdout == "started\nHASKAP_SIGNIN_SOCKET=\n"


# A Claude Code an orchestrator starts that is answered in words alone, and stays open, lets the sign-in
# go: its wrapper names the folder of its own configuration, where that is seen, and one that is not
# the run's own is not looked in.
@pytest.mark.parametrize("own", [True, False])
def test_words_alone_from_an_orchestrators_claude_code_let_the_sign_in_go(tmp_path, monkeypatch, own):
    from adapters._shared import host_agents

    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    cc.prepare()
    config = tmp_path / ("scratch" if own else "elsewhere") / "config"
    (tmp_path / "scratch").mkdir()
    (tmp_path / "sock").mkdir()
    code = ("import json, os, pathlib, sys\n"
            "d = pathlib.Path(os.environ['CLAUDE_CONFIG_DIR'], 'projects', 'p'); d.mkdir(parents=True)\n"
            "(d / 's.jsonl').write_text(json.dumps({'type': 'assistant'}) + chr(10))\n"
            "print('answered', flush=True); sys.stdin.readline()\n")
    wrapper = host_agents.write_wrapper(host_agents.Hosted(
        host="claude-code", command="claude", binary=Path(sys.executable), flags=("-c", code),
        env={"CLAUDE_CONFIG_DIR": str(config)}, bin_dir=tmp_path, ro=(), rw=(), signin=True))
    service = signin_hold.Service(tmp_path / "sock", [tmp_path / "scratch"])
    proc = subprocess.Popen([str(wrapper) + (".exe" if sys.platform == "win32" else ""), "-p", "hi"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                            env={**os.environ, signin_hold.SOCKET_ENV: str(service.path)})
    try:
        assert proc.stdout.readline() == "answered\n"
        with cc.SignInHold(wait=5 if own else 1.5) as h:
            assert h.held is own
        assert proc.poll() is None
    finally:
        proc.communicate("\n", timeout=30)
        service.close()


# The broker holds the start of the plan's own client, serves the orchestrator's jail the
# socket (never the lock file), and neither without the sign-in.
@pytest.mark.parametrize("entry_id,asked,want", [("claude-code", True, "start"),
                                                 ("gascity", True, "service"),
                                                 ("gascity", False, None)])
def test_the_broker_holds_the_sign_in_for_a_jail_that_gets_it(tmp_path, monkeypatch, entry_id,
                                                              asked, want):
    from harness.entries import install

    home = tmp_path / "claude-code"
    signin = home / "signin"
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (signin, inst, ws, ptmp):
        d.mkdir(parents=True)
    (ptmp / "relay.sock").touch()
    # Its program, never started here: /bin/true, or on Windows a program of the run's own
    # (Windows has none of the jail's system programs).
    true = "/bin/true"
    if sys.platform == "win32":
        (ws / "true.exe").write_bytes(b"MZ")
        true = str(ws / "true.exe")
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(home))
    fake = SimpleNamespace(
        id=entry_id, source_dir=None, adapter_dir=tmp_path,
        manifest=SimpleNamespace(name="X", sandbox=SimpleNamespace(signin="claude-code")))
    monkeypatch.setattr(registry, "get", lambda i, base=None: fake)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": entry_id, "signin": asked, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [true], "env": {}, "chdir": str(ws), "ro": [],
                    "rw": [str(ws), *([str(signin)] if asked else [])]}}
    got = b._launch(req)
    try:
        cmd = got.cmd()
        kind = {signin_hold.StartHold: "start", signin_hold.Service: "service"}.get(
            type(got.signin))
        assert kind == want
        if sys.platform == "win32":
            # A Windows jail has no /run: the socket is granted where it really is, and named
            # to the jail by SOCKET_ENV (the wrapper and its hook read it).
            env = got.win.rewrite_env(got.env)
            if want == "service":
                assert env[signin_hold.SOCKET_ENV] == str(got.signin.path)
            else:
                assert signin_hold.SOCKET_ENV not in env
        elif sys.platform == "darwin":
            # A Mac jail has no /run: the socket is granted where it really is, and named to
            # the jail by SOCKET_ENV (the wrapper and its hook read it).
            env = got.program_env(got.env)
            if want == "service":
                real = os.path.realpath(got.signin.path)
                assert env[signin_hold.SOCKET_ENV] == real
                assert json.dumps(real) in cmd[2]
            else:
                assert signin_hold.SOCKET_ENV not in env
        else:
            assert (signin_hold.SOCKET_INSIDE in cmd) is (want == "service")
        assert not any(cc.SIGNIN_LOCK in a for a in cmd)
    finally:
        got.unmake()


# The claude wrapper of an orchestrator on the Claude plan asks for the sign-in before it starts
# Claude Code, and starts it as before when the socket is not there; elsewhere it does not ask.
def test_the_wrapper_asks_for_the_sign_in_on_the_plan(tmp_path):
    from adapters._shared import host_agents

    h = host_agents.Hosted(host="claude-code", command="claude", binary=Path(sys.executable),
                           flags=("-c", ECHO, "--x"), env={"LANG": "C.UTF-8"}, bin_dir=tmp_path,
                           ro=(), rw=(), signin=True)
    text = host_agents.wrapper_text(h)
    ask = [ln for ln in text.splitlines() if "signin_hold.py" in ln]
    assert len(ask) == 1 and host_agents.SIGNIN_SOCKET == signin_hold.SOCKET_INSIDE
    assert text.index("signin_hold.py") < text.rindex("  exec ")
    wrapper = host_agents.write_wrapper(h)
    # (On Windows the wrapper is run by its <command>.exe.)
    run = [str(wrapper) + (".exe" if sys.platform == "win32" else ""), "-p", "hi"]
    assert subprocess.run(run, capture_output=True, text=True, timeout=30,
                          check=False).stdout.splitlines()[0] == "--x -p hi"
    plain = host_agents.wrapper_text(host_agents.Hosted(
        host="claude-code", command="claude", binary=Path("/bin/echo"), flags=("--x",), env={},
        bin_dir=tmp_path, ro=(), rw=()))
    assert "signin_hold.py" not in plain


# Where the jail names the socket elsewhere (a Mac jail, which has no /run: SOCKET_ENV), the
# wrapper asks there; the client names it on to the Claude Code it starts, whose hook tells it
# that Claude Code was answered.
def test_the_wrapper_and_client_find_the_socket_the_jail_names(tmp_path, monkeypatch):
    from adapters._shared import host_agents

    there = tmp_path / "s p" / "signin.sock"
    assert host_agents.SIGNIN_SOCKET_ENV == signin_hold.SOCKET_ENV
    # (Written before the jail's environment is made: the wrapper reads it as it runs.)
    text = host_agents.wrapper_text(host_agents.Hosted(
        host="claude-code", command="claude", binary=Path("/bin/echo"), flags=(), env={},
        bin_dir=tmp_path, ro=(), rw=(), signin=True))
    ask = next(ln for ln in text.splitlines() if "signin_hold.py" in ln)
    sock = f'"${{{signin_hold.SOCKET_ENV}:-{signin_hold.SOCKET_INSIDE}}}"'
    assert ask.count(sock) == 2
    for named, want in ((str(there), str(there)), ("", signin_hold.SOCKET_INSIDE)):
        said = subprocess.run([*_sh(), f"printf %s {sock}"], capture_output=True,
                              text=True, timeout=30, check=True,
                              env={**os.environ, signin_hold.SOCKET_ENV: named}).stdout
        assert said == want
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    there.parent.mkdir()
    service = signin_hold.Service(there.parent)
    try:
        done = subprocess.run([sys.executable, "-I", str(CLIENT), str(service.path), "--",
                               sys.executable, "-c", ECHO], capture_output=True, text=True,
                              timeout=30, check=False)
    finally:
        service.close()
    assert f"{signin_hold.SOCKET_ENV}={service.path}\n" in done.stdout


# On Windows, which has no /run, an agent's wrapper takes the sockets of the jail's /run (Haskap's
# check, its meter) from the environment it is started with, where the jail says they really are
# (host_agents.JAIL_PLACES); elsewhere it names them at /run, whatever it is given.
@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_a_wrapper_takes_the_jails_sockets_where_the_jail_names_them(tmp_path, monkeypatch,
                                                                     platform):
    from adapters._shared import host_agents

    sh = _sh()
    monkeypatch.setattr(sys, "platform", platform)
    text = host_agents.wrapper_text(host_agents.Hosted(
        host="claude-code", command="claude", binary=Path("/bin/echo"), flags=(),
        env={"HASKAP_RISK_SOCKET": "/run/haskap-risk.sock",
             "HASKAP_METER_SOCKET": "/run/haskap-meter.sock", "LANG": "C.UTF-8"},
        bin_dir=tmp_path, ro=(), rw=()))
    monkeypatch.undo()
    export = next(ln for ln in text.splitlines() if ln.startswith("export "))
    there = str(tmp_path / "risk.sock")
    said = subprocess.run([*sh, export + '; printf "%s|%s|%s" "$HASKAP_RISK_SOCKET" '
                           '"$HASKAP_METER_SOCKET" "$LANG"'], capture_output=True, text=True,
                          timeout=30, check=True,
                          env={**os.environ, "HASKAP_RISK_SOCKET": there,
                               "LANG": "elsewhere"}).stdout
    risk = there if platform == "win32" else "/run/haskap-risk.sock"
    assert said == f"{risk}|/run/haskap-meter.sock|C.UTF-8", said


# On Windows, whose jail shares this computer's loopback and so picks its way out's port, an
# agent's wrapper takes the way out's address from the environment it is started with, where the
# jail rewrote it (host_agents.PROXY_ADDR_ENV, set by the broker); elsewhere the jail's own.
@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_a_wrapper_takes_the_way_out_where_the_jail_names_it(tmp_path, monkeypatch, platform):
    from adapters._shared import host_agents
    from harness.entries import broker

    assert host_agents.PROXY_ADDR == f"127.0.0.1:{broker.PROXY_PORT}"
    assert host_agents.PROXY_ADDR_ENV == broker.PROXY_ADDR_ENV
    sh = _sh()
    monkeypatch.setattr(sys, "platform", platform)
    text = host_agents.wrapper_text(host_agents.Hosted(
        host="claude-code", command="claude", binary=Path("/bin/echo"), flags=(),
        env={"ANTHROPIC_BASE_URL": "http://127.0.0.1:18080",
             "HTTPS_PROXY": "http://127.0.0.1:18080/x y", "LANG": "C.UTF-8"},
        bin_dir=tmp_path, ro=(), rw=()))
    # (And a flag naming it, as Codex's -c model_providers.haskap.base_url does.)
    flag = host_agents._word('p.base_url="http://127.0.0.1:18080"')
    monkeypatch.undo()
    export = next(ln for ln in text.splitlines() if ln.startswith("export "))
    said = subprocess.run([*sh, export + '; printf "%s|%s|%s|%s" "$ANTHROPIC_BASE_URL" '
                           f'"$HTTPS_PROXY" "$LANG" {flag}'], capture_output=True, text=True,
                          timeout=30, check=True,
                          env={**os.environ, "HASKAP_PROXY_ADDR": "127.0.0.1:50123"}).stdout
    port = 50123 if platform == "win32" else 18080
    assert said == (f"http://127.0.0.1:{port}|http://127.0.0.1:{port}/x y|C.UTF-8|"
                    f'p.base_url="http://127.0.0.1:{port}"'), said


# A Claude Code that writes no transcript (Bernstein's, --no-session-persistence) is known to be
# answered by the command check its own hook asks for: that hold alone is let go, at the word of
# a process that runs under that Claude Code, never of another.
def test_a_claude_code_that_asks_for_a_command_has_been_answered(tmp_path, monkeypatch):
    import sys
    import time

    made = []

    class Hold:
        def __init__(self):
            self.held = True
            made.append(self)

        def due(self):
            return False

        def release(self):
            self.held = False

    monkeypatch.setattr(cc, "SignInHold", Hold)
    monkeypatch.setattr(cc, "SignInWatch", lambda _config: SimpleNamespace(done=lambda: False))
    service = signin_hold.Service(tmp_path)
    # A stand-in Claude Code: holds, then (told to) has a child of its own say it was answered.
    # (Each connects as the in-jail clients do: injail/unix_client.py, by its folder.)
    code = ("import subprocess, sys; sys.path.insert(0, sys.argv[2]); import unix_client\n"
            "s = unix_client.connect(sys.argv[1])\n"
            "s.sendall(b'{\"op\": \"hold\"}\\n'); s.recv(64)\n"
            "print('held', flush=True); sys.stdin.readline()\n"
            "subprocess.run([sys.executable, '-c', 'import sys; sys.path.insert(0, sys.argv[2])\\n"
            "import unix_client; c = unix_client.connect(sys.argv[1])\\n"
            "c.sendall(chr(123).encode() + b\\'\"op\": \"answered\"}\\' + chr(10).encode())\\n"
            "c.recv(1)', sys.argv[1], sys.argv[2]])\n"
            "print('said', flush=True); sys.stdin.readline()\n")
    # (Each the interpreter itself, which the service knows by its process id: a virtual
    # environment's python.exe on Windows only starts it.)
    python = getattr(sys, "_base_executable", sys.executable) if sys.platform == "win32" \
        else sys.executable
    procs = [subprocess.Popen([python, "-c", code, str(service.path),
                               str(CLIENT.parent)], text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) for _ in range(2)]
    try:
        for p in procs:
            assert p.stdout.readline().strip() == "held"
        first = next(h for h, pid in service._holds.items() if pid == procs[0].pid)
        procs[0].stdin.write("\n")
        procs[0].stdin.flush()
        assert procs[0].stdout.readline().strip() == "said"
        until = time.monotonic() + 5
        while first.held and time.monotonic() < until:
            time.sleep(0.02)
        assert not first.held and sum(h.held for h in made) == 1
    finally:
        for p in procs:
            p.kill()
            p.wait()
        service.close()
