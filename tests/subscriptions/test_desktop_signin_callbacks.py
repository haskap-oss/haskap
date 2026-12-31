# tests/subscriptions/test_desktop_signin_callbacks.py
# Purpose: Checks the provider sign-ins behind the desktop app: ChatGPT's callback through the
#   app's own port in the desktop container, Claude Code's terminal sign-in command for the
#   container and for the Mac's native runtime, and the launcher's container sign-in command.
# Used by: pytest (scripts/run_tests.py collects it).
# In the desktop app's managed container (HASKAP_DESKTOP_CONTAINER=1: the Mac VM and the
# Windows Docker path) only the app's port is forwarded to the person's computer, so a
# callback listener on another port inside the container is out of the browser's reach. The
# ChatGPT sign-in there returns to the UI server's own port, which hands the callback to the
# attempt by its state; everywhere else the attempt's own loopback listener is unchanged.
# The server is harness.ui.server on a loopback port with the owner's session
# (tests/support/signin.py); OpenAI is the local stand-in (tests/support/standin_openai_auth.py).
# Nothing here reaches OpenAI, Anthropic, Docker, Lima or a real terminal.

from __future__ import annotations

import importlib.util
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from harness.subscription import claude_signin, openai_signin, store
from tests.support import signin
from tests.support import team_world as tw
from tests.support.standin_openai_auth import OpenAIAuth

ROOT = Path(__file__).resolve().parents[2]


# The stand-in OpenAI sign-in server with its environment, a scratch subscriptions folder and
# local-only mode; closed afterwards.
@pytest.fixture
def auth(tmp_path, monkeypatch):
    s = OpenAIAuth()
    for k, v in s.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    yield s
    s.close()


# The real UI server on a loopback port, signed in as the owner. Stopped after the test.
@pytest.fixture
def ui(tmp_path, monkeypatch, auth):
    from harness.ui import server

    rts = tw.routes(monkeypatch)
    tw.save_team(rts)
    config = tw.config().model_copy(update={
        "runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive",
        "copy_root": tmp_path / "copies"})
    (tmp_path / "runs").mkdir()
    srv = server.serve(config=config, config_path=tw.CONFIG, tickets_root=tmp_path / "tickets",
                       port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield {"base": base, "port": srv.server_address[1], "session": signin.owner_session(base),
           "state": srv.RequestHandlerClass.state}
    for a in list(srv.RequestHandlerClass.state._attempts.values()):
        a.close()
    srv.shutdown()
    srv.server_close()


# Sends a request as the signed-in page does (or, with session False, as the system browser
# that signed in at OpenAI does). Returns: (status, body text).
def call(ui: dict, method: str, path: str, body=None, *, session: bool = True):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(ui["base"] + path, data=data, method=method)
    if session:
        req.add_header(signin.HEADER, ui["session"])
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


# Opens url as the person's browser would, following the redirect back to the callback.
# Returns: (status, page text).
def follow(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def _redirect(authorize_url: str) -> str:
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(authorize_url).query))
    return q["redirect_uri"]


# ---------------------------------------------------------------- ChatGPT

# In the desktop container the sign-in returns to the UI server's own port and path
# /auth/callback, opens no listener of its own, and completes there: the browser without the
# owner's session gets the "Signed in" page, the attempt is done and the account stored.
def test_in_the_desktop_container_chatgpt_returns_to_the_apps_own_port(ui, monkeypatch):
    monkeypatch.setenv("HASKAP_DESKTOP_CONTAINER", "1")
    status, text = call(ui, "POST", "/api/subscriptions/openai/connect", {})
    assert status == 200, text
    started = json.loads(text)
    assert _redirect(started["authorize_url"]) == f"http://127.0.0.1:{ui['port']}/auth/callback"
    attempt = ui["state"]._attempts[started["attempt"]]
    assert attempt.server is None and attempt.port == ui["port"]
    code, page = follow(started["authorize_url"])
    assert code == 200 and "Signed in" in page, page
    status, text = call(ui, "GET", "/api/subscriptions/openai/attempt/" + started["attempt"])
    assert json.loads(text)["status"] == "done"
    assert (store.load("openai") or {}).get("state") == "connected"


# A callback whose state is not a pending attempt's changes nothing: 400 with the "does not
# match" page, the attempt still pending, nothing stored. Once an attempt has ended, its own
# state is refused the same way.
def test_a_callback_at_the_apps_port_needs_the_attempts_state(ui, monkeypatch):
    monkeypatch.setenv("HASKAP_DESKTOP_CONTAINER", "1")
    started = json.loads(call(ui, "POST", "/api/subscriptions/openai/connect", {})[1])
    code, page = call(ui, "GET", "/auth/callback?code=x&state=forged&client_id=oaiapp_x",
                      session=False)
    assert code == 400 and "does not match" in page
    attempt = ui["state"]._attempts[started["attempt"]]
    assert attempt.status == "pending" and store.load("openai") is None
    code, page = call(ui, "GET", "/auth/callback?error=access_denied&state="
                      + urllib.parse.quote(attempt.state), session=False)
    assert code == 400 and attempt.status == "failed"
    code, page = call(ui, "GET", "/auth/callback?code=x&state="
                      + urllib.parse.quote(attempt.state), session=False)
    assert code == 400 and "does not match" in page


# Outside the desktop container nothing changes: the attempt has its own loopback listener on
# another port, and /auth/callback on the UI server is like any other path (locked).
def test_outside_the_desktop_container_the_attempt_keeps_its_own_listener(ui, monkeypatch):
    monkeypatch.delenv("HASKAP_DESKTOP_CONTAINER", raising=False)
    started = json.loads(call(ui, "POST", "/api/subscriptions/openai/connect", {})[1])
    attempt = ui["state"]._attempts[started["attempt"]]
    assert attempt.server is not None and attempt.port != ui["port"]
    assert _redirect(started["authorize_url"]) == f"http://127.0.0.1:{attempt.port}/auth/callback"
    code, _ = call(ui, "GET", "/auth/callback?code=x&state="
                   + urllib.parse.quote(attempt.state), session=False)
    assert code == 401 and attempt.status == "pending"


# An attempt with its own listener is never completed through the app's port, even with its
# state: openai_signin.callback only hands a callback to attempts that return there.
def test_the_app_port_callback_ignores_attempts_with_their_own_listener(auth):
    a = openai_signin.Attempt()
    try:
        code, page = openai_signin.callback([a], {"state": a.state, "code": "x"})
        assert code == 400 and b"does not match" in page and a.status == "pending"
    finally:
        a.close()


# The app's port must be a port.
def test_the_app_port_is_checked(auth):
    with pytest.raises(ValueError):
        openai_signin.Attempt(app_port=0)


# ---------------------------------------------------------------- Claude

# In the desktop container the command is one for the person's own computer: Docker by
# default, or the managed Windows VM by the engine the launcher recorded; each runs
# the container's claude-signin command with an attached terminal, and the page says where.
@pytest.mark.parametrize("engine, starts", [
    ("", "docker exec -it haskap-desktop "),
    ("docker", "docker exec -it haskap-desktop "),
    ("windows-vm", ('ssh -t -F "$env:LOCALAPPDATA\\Haskap\\vm\\ssh_config" haskap-desktop '
                    "sudo docker exec -it haskap-desktop ")),
])
def test_claude_terminal_command_in_the_desktop_container(monkeypatch, engine, starts):
    monkeypatch.setenv("HASKAP_DESKTOP_CONTAINER", "1")
    monkeypatch.setenv("HASKAP_DESKTOP_ENGINE", engine)
    cmd = claude_signin.terminal_command()
    assert cmd.startswith(starts), cmd
    assert cmd.endswith("/opt/haskap/.venv/bin/python /opt/haskap/desktop/entrypoint.py "
                        "claude-signin")
    assert claude_signin.terminal_where() == "On this computer, outside the Haskap app"


# On a Linux install the command is the pinned Claude Code with the CLAUDE_CONFIG_DIR only this sign-in
# uses, started in it, at the execution computer the page names.
def test_claude_terminal_command_on_linux(monkeypatch, tmp_path):
    from harness.subscription import claude_code as cc
    from harness.subscription import native_claude

    # (Linux's form on any computer: its paths as Linux has them; Windows' PowerShell form is
    # tests/subscriptions/test_claude_signin.py's.)
    home = PurePosixPath("/home/someone/.local/share/haskap")
    monkeypatch.delenv("HASKAP_DESKTOP_CONTAINER", raising=False)
    monkeypatch.setattr(claude_signin.sys, "platform", "linux")
    monkeypatch.setattr(native_claude, "enabled", lambda: False)
    monkeypatch.setattr(cc, "installed", lambda: {"binary": home / "claude"})
    monkeypatch.setattr(cc, "terminal_dir", lambda: home / "config")
    assert claude_signin.terminal_command() == (
        f"env -C {home / 'config'} CLAUDE_CONFIG_DIR={home / 'config'} {home / 'claude'} "
        "auth login --claudeai")
    assert claude_signin.terminal_where() == ""


# On the Mac's native runtime the command is the official CLI's own sign-in with no
# CLAUDE_CONFIG_DIR: that runtime reads the CLI's default sign-in, and a sign-in made under
# another configuration directory is kept apart from it.
def test_claude_terminal_command_on_the_native_mac_runtime_uses_the_default_sign_in(
        monkeypatch, tmp_path):
    from harness.subscription import claude_code as cc
    from harness.subscription import native_claude

    monkeypatch.delenv("HASKAP_DESKTOP_CONTAINER", raising=False)
    monkeypatch.setattr(native_claude, "enabled", lambda: True)
    monkeypatch.setattr(cc, "installed", lambda: {"binary": PurePosixPath("/opt/homebrew/bin/claude"),
                                                  "native_macos": True})
    cmd = claude_signin.terminal_command()
    assert cmd == "/opt/homebrew/bin/claude auth login --claudeai"
    assert "CLAUDE_CONFIG_DIR" not in cmd


# ---------------------------------------------------------------- the desktop launcher

def _runtime():
    spec = importlib.util.spec_from_file_location(
        "haskap_desktop_runtime_signin", ROOT / "desktop/windows/backend/desktop.py")
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    return runtime


def _entrypoint():
    spec = importlib.util.spec_from_file_location(
        "haskap_desktop_entrypoint_signin", ROOT / "desktop/windows/backend/entrypoint.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The container records which engine reaches it, so the backend can show a command that
# works from the person's computer; nothing else about the container changes.
@pytest.mark.parametrize("kind", ["docker", "windows-vm"])
def test_the_container_records_its_engine(kind):
    runtime = _runtime()
    args = runtime.DockerBackend(kind).run_arguments(8765)
    assert f"HASKAP_DESKTOP_ENGINE={kind}" in args
    assert args[-2:] == [runtime.IMAGE, "run"]
    assert "--publish" in args and args[args.index("--publish") + 1] == "127.0.0.1:8765:8765"
    assert args.count("--publish") == 1, "no port besides the app's is published"


# The launcher's claude-signin attaches the person's terminal (-it) to the container's
# claude-signin command; through the Windows VM's ssh it asks for a terminal (-t, not -T).
# Without a terminal it refuses and starts nothing.
@pytest.mark.parametrize("kind, head", [
    ("docker", ["docker"]),
    ("windows-vm", ["ssh", "-t"]),
])
def test_the_launchers_claude_signin_attaches_a_terminal(monkeypatch, kind, head):
    runtime = _runtime()
    ran = []
    monkeypatch.setattr(runtime.subprocess, "run",
                        lambda command, **kw: ran.append(command) or SimpleNamespace(returncode=0))
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: True, raising=False)
    assert runtime.DockerBackend(kind).claude_signin() == 0
    command = ran[0]
    assert command[:len(head)] == head
    joined = " ".join(command)
    assert "exec -it haskap-desktop" in joined and joined.endswith("entrypoint.py claude-signin")
    assert "-T" not in command
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False, raising=False)
    ran.clear()
    with pytest.raises(runtime.DesktopError, match="needs a terminal"):
        runtime.DockerBackend(kind).claude_signin()
    assert ran == []


# Inside the container, claude-signin replaces itself with the pinned, verified Claude Code's
# own sign-in, with Haskap's CLAUDE_CONFIG_DIR and no API key in its environment; an
# unverified binary or a missing terminal is refused before anything starts.
def test_the_containers_claude_signin_execs_claude_codes_own_sign_in(monkeypatch, tmp_path):
    from harness.subscription import claude_code as cc

    entry = _entrypoint()
    binary = tmp_path / "claude"
    monkeypatch.setattr(cc, "installed", lambda: {"binary": binary})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-not-for-the-sign-in")
    monkeypatch.setattr(entry.sys.stdin, "isatty", lambda: True, raising=False)
    execs = []

    def fake_exec(path, argv, env):
        execs.append((path, argv, env))
        raise SystemExit(0)

    monkeypatch.setattr(entry.os, "execve", fake_exec)
    with pytest.raises(SystemExit):
        entry.main(["claude-signin"])
    path, argv, env = execs[0]
    assert path == str(binary) and argv == [str(binary), "auth", "login", "--claudeai"]
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "terminal")
    assert "ANTHROPIC_API_KEY" not in env
    assert Path.cwd() == tmp_path / "terminal"
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "not the published build")
    execs.clear()
    assert entry.main(["claude-signin"]) == 1 and execs == []
    monkeypatch.setattr(entry.sys.stdin, "isatty", lambda: False, raising=False)
    assert entry.main(["claude-signin"]) == 1 and execs == []
