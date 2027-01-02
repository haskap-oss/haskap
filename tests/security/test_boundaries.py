# tests/security/test_boundaries.py
# Purpose: Checks the boundaries around credentials and the page: `harness sandbox-check`
#   finds the GitHub token, SSH keys, keyring and daemon sockets out of reach of an entry's jail
#   (and says so, exit 7, when something is reachable); a command line bwrap_argv makes starts
#   without the terminal; the page sends what the person says under the name the server reads;
#   every /api request needs an owner session, sent as a header; a GitHub token is never stored
#   where a run's steps read it, nor taken from a dotenv file, a managed clone or the credential
#   store.
# Used by: pytest (scripts/run_tests.py collects it); its helpers (_cli, needs_sandbox, ROOT) are
#   imported by other tests.

from __future__ import annotations

import ast
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.github import auth
from harness.runtime import sandbox
from harness.ui import server
from tests.support.github_world import TOKEN

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once

# Linux's and macOS's sandbox-check (the entry jail probe, the confinement probe): Windows checks
# its AppContainer and job controls instead (harness.cli._windows_sandbox_check).
NOT_WINDOWS = pytest.mark.skipif(sys.platform == "win32",
                                 reason="Linux's and macOS's sandbox-check; Windows' is "
                                        "test_the_windows_sandbox_check_exits_7_on_any_failed_control")

ROOT = Path(__file__).resolve().parents[2]
CAN_SANDBOX, WHY_NOT = sandbox.available()
needs_sandbox = pytest.mark.skipif(not CAN_SANDBOX, reason=f"no sandbox here: {WHY_NOT}")


# --------------------------------------------------------------------------
# 1. Credentials
# --------------------------------------------------------------------------

# The UI server never calls spec.advance or spec.metered_run itself (it holds
# the GitHub token, and the spec agent's file tool runs in whichever process
# drives it). Since M13 S5 it starts no spec turn at all, not even in a child.
def test_the_ui_never_drives_an_agent_in_its_own_process():
    src = (ROOT / "harness" / "ui" / "server.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    calls = {ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert "spec.advance" not in calls and "spec.metered_run" not in calls
    assert '"spec-turn"' not in src


# Runs `python -m harness.cli` with `args` and extra environment; returns the
# CompletedProcess without checking it.
def _cli(args, *, env_extra=None, cwd=ROOT, timeout=120):
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", **(env_extra or {})}
    return subprocess.run([sys.executable, "-m", "harness.cli", *args], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=timeout, check=False)


# Boundary: the GitHub token file. With settings inside the checkout (as
# <checkout>/haskap-data/config is by default) and a token exported, `harness
# sandbox-check` must report the token file hidden from an entry's jail, nothing
# reachable, and the sandbox contained.
@needs_sandbox
def test_a_real_token_file_is_unreachable_from_inside_the_sandbox(tmp_path):
    import re
    import uuid

    from tests.support import testroot

    probe = ROOT / ".pytest_cache" / f"haskap-boundary-test-{uuid.uuid4().hex[:12]}"
    probe.mkdir(parents=True)
    testroot.own_external(probe)
    token_file = probe / "config" / "haskap" / "github-token"
    token_file.parent.mkdir(parents=True)
    token_file.write_text("ghp_" + "Q" * 36 + "\n", encoding="utf-8")
    try:
        assert token_file.read_text(encoding="utf-8").startswith("ghp_")
        out = _cli(["sandbox-check"], env_extra={"HASKAP_LAYOUT": "xdg", "XDG_CONFIG_HOME": str(probe / "config"),
                                                 "GITHUB_TOKEN": "ghp_" + "E" * 36})
        assert out.returncode == 0, out.stdout + out.stderr
        assert re.search(rf"^\s*hidden\s+{re.escape(str(token_file))}\s*$", out.stdout, re.MULTILINE), out.stdout
        assert "REACHABLE" not in out.stdout
        assert out.stdout.rstrip().endswith("contained") and "NOT CONTAINED" not in out.stdout
        assert "entry jail (harness/runtime/jail.py): probed" in out.stdout
    finally:
        import shutil
        shutil.rmtree(probe, ignore_errors=True)


# sandbox-check is not contained (exit 7) when an entry's jail reaches a secret path or
# cannot be made, or a confinement probe fails, and says which; 0 and "contained" when
# nothing is reachable and every probe passed.
# (Linux's and macOS's: Windows' sandbox-check reports its own controls instead, checked by
# test_the_windows_sandbox_check_exits_7_on_any_failed_control.)
@NOT_WINDOWS
@pytest.mark.parametrize("jail_problem,probe_problem,code", [
    ("", "", 0),
    ("/home/x/.ssh is reachable in an entry's jail", "", 7),
    ("", "none: no seccomp filter", 7),
])
def test_the_sandbox_check_exits_7_on_anything_reachable_or_any_failed_probe(
        monkeypatch, capsys, jail_problem, probe_problem, code):
    from harness import cli
    from harness.runtime import confine_check

    found = confine_check.JailFindings(
        paths={"/home/x/.ssh": "reachable" if jail_problem else "hidden"}, processes=2,
        problems=[jail_problem] if jail_problem else [])
    monkeypatch.setattr(confine_check, "jail_probe", lambda: found)
    monkeypatch.setattr(confine_check, "probe", lambda: (
        ("", [probe_problem]) if probe_problem else ("Landlock ABI 8; confined", [])))
    monkeypatch.setattr(confine_check, "platform_report", lambda: ["this machine: x"])
    assert cli.cmd_sandbox_check(cli.argparse.Namespace()) == code
    out = capsys.readouterr().out
    last = out.rstrip().splitlines()[-1]
    assert last == "contained" if not code else last.startswith("NOT CONTAINED: ")
    if jail_problem:
        assert "REACHABLE  /home/x/.ssh" in out and jail_problem in out
    if probe_problem:
        assert f"REFUSED    {probe_problem}" in out


# Where no jail can be made, sandbox-check says why and is not contained.
@NOT_WINDOWS
def test_the_sandbox_check_without_a_jail_is_not_contained(monkeypatch, capsys):
    from harness import cli
    from harness.runtime import confine_check

    monkeypatch.setattr(confine_check, "jail_probe", lambda: confine_check.JailFindings(
        problems=["no jail can be made here (on Linux: bubblewrap, bwrap, is not installed)"]))
    monkeypatch.setattr(confine_check, "probe", lambda: ("Landlock ABI 8; confined", []))
    monkeypatch.setattr(confine_check, "platform_report", list)
    assert cli.cmd_sandbox_check(cli.argparse.Namespace()) == 7
    out = capsys.readouterr().out
    assert "entry jail (harness/runtime/jail.py): NOT AVAILABLE" in out
    assert "REFUSED    no jail can be made here" in out


# Windows' sandbox-check reports each control of the AppContainer and job probe
# (windows_sandbox.control_results): any that failed, or a probe that could not run, makes it
# not contained (exit 7) and names them; every control passed is contained (0). Run everywhere:
# only the report is checked, the probe's results are given.
@pytest.mark.parametrize("failed", [(), ("secret",), ("internet", "host_loopback"), ("probe",)])
def test_the_windows_sandbox_check_exits_7_on_any_failed_control(monkeypatch, capsys, failed):
    from harness import cli
    from harness.platform.windows import windows_sandbox

    keys = ["probe"] if failed == ("probe",) else [k for k, _ in windows_sandbox.CONTROLS]
    monkeypatch.setattr(windows_sandbox, "control_results", lambda: [
        (k, k not in failed, "it could" if k in failed else "") for k in keys])
    code = cli._windows_sandbox_check()
    out = capsys.readouterr().out
    last = out.rstrip().splitlines()[-1]
    if not failed:
        assert code == 0 and last == "contained", out
    else:
        assert code == 7 and last == "NOT CONTAINED: " + ", ".join(failed), out
        for k in failed:
            assert f"  FAILED  {k}: it could" in out, out


# The jail probe runs in a jail built as an entry's is: a system place it is shown is
# reported reachable (and a problem), a secret under the home and the checkout are hidden,
# and a folder made empty there reads as masked.
@needs_sandbox
def test_the_jail_probe_reports_what_an_entrys_jail_reaches(tmp_path):
    from harness.runtime import confine_check

    secret = Path.home() / ".ssh"
    found = confine_check.jail_probe(paths=["/usr/bin", str(secret), str(ROOT / "harness"),
                                            "/etc/ssl/private", str(tmp_path / "none")],
                                     sockets=[str(tmp_path / "no.sock")])
    assert found.paths["/usr/bin"] == "reachable"
    assert found.paths[str(secret)] == "hidden"
    assert found.paths[str(ROOT / "harness")] == "hidden"
    assert found.paths[str(tmp_path / "none")] == "hidden"
    if Path("/etc/ssl/private").is_dir():
        assert found.paths["/etc/ssl/private"] in ("masked", "hidden")
    assert found.sockets == {str(tmp_path / "no.sock"): "hidden"}
    assert found.problems == ["/usr/bin is reachable in an entry's jail"]
    assert found.processes >= 1


# bwrap_argv itself asks for a new session: run straight from a terminal's
# foreground, the command inside still cannot open that terminal.
@needs_sandbox
def test_any_command_line_the_sandbox_makes_starts_without_the_terminal(tmp_path):
    import pty

    report = tmp_path / "report"
    child = tmp_path / "child.py"
    child.write_text(textwrap.dedent(f"""
        import os, pathlib
        try:
            os.close(os.open("/dev/tty", os.O_RDWR))
            tty = "opened"
        except OSError as e:
            tty = type(e).__name__
        pathlib.Path({str(report)!r}).write_text(tty)
    """), encoding="utf-8")
    starter = tmp_path / "starter.py"
    (tmp_path / "ptmp").mkdir()
    starter.write_text(textwrap.dedent(f"""
        import os, shutil, subprocess, sys
        from pathlib import Path
        sys.path.insert(0, {str(ROOT)!r})
        from harness.runtime import sandbox
        python = os.path.realpath(sys.executable)   # the interpreter itself, not the venv's link
        b = sandbox.Binds()
        b.writable.append(Path({str(tmp_path)!r}))
        b.add_ro(Path(python).parent.parent)
        argv = sandbox.bwrap_argv([python, "-I", {str(child)!r}], b,
                                  private_tmp=Path({str(tmp_path / "ptmp")!r}),
                                  cwd=Path({str(tmp_path)!r}))
        # (As Haskap starts one: a child of who made the command line, in the same session and terminal.)
        sys.exit(subprocess.run(argv, executable=shutil.which("bwrap"), check=False).returncode)
    """), encoding="utf-8")
    pid, fd = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, str(starter)])
    try:
        for _ in range(400):
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            time.sleep(0.05)
        else:
            os.kill(pid, SIGKILL)
            os.waitpid(pid, 0)
            pytest.fail("the sandboxed command did not end")
    finally:
        os.close(fd)
    assert os.waitstatus_to_exitcode(status) == 0
    assert report.read_text(encoding="utf-8") != "opened", "the command inside holds the terminal"


# --------------------------------------------------------------------------
# 2. What the page sends
# --------------------------------------------------------------------------

# The page sends what the person says under `request`, the name Haskap's route reads
# (a spec reply went to `/turn` as `text` until M13 S5).
def test_the_page_sends_the_spec_answer_under_the_name_the_server_reads():
    page = (ROOT / "harness" / "ui" / "index.html").read_text(encoding="utf-8")
    src = (ROOT / "harness" / "ui" / "agents_routes.py").read_text(encoding="utf-8")
    at = page.index("post('/api/agents/planner', {")
    assert "{request: text," in page[at:at + 80]
    assert "'/turn'" not in page
    route = src[src.index('if path == "/api/agents/planner":'):]
    assert 'text("request")' in route[:400]


# --------------------------------------------------------------------------
# 3. Local write protection
# --------------------------------------------------------------------------

# Provides the real UI server on config/pipeline.yaml with runs under tmp_path,
# with no session made; yields its base URL and state. Function scope.
@pytest.fixture
def locked(tmp_path):
    from harness.config import load_config

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield {"base": f"http://127.0.0.1:{srv.server_address[1]}",
           "state": srv.RequestHandlerClass.state}
    srv.shutdown()
    srv.server_close()


# Redirect handler that follows no redirect.
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Returns None, so redirects are not followed.
    def redirect_request(self, *a, **k):
        return None


# Sends a request with an optional JSON body, session header, cookie and
# origin, following no redirect; returns (status, headers, body).
def _req(url, *, method="GET", body=None, session=None, cookie=None, origin=None):
    req = urllib.request.Request(url, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if session:
        req.add_header("X-Haskap-Session", session)
    if cookie:
        req.add_header("Cookie", cookie)
    if origin:
        req.add_header("Origin", origin)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=20) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


# Boundary: the API lock. The page loads, but every API read and write without
# a session is refused with 401 and "locked".
def test_the_page_itself_loads_but_every_api_call_needs_a_session(locked):
    assert _req(locked["base"] + "/")[0] == 200
    for path in ("/api/conversations", "/api/meta", "/api/github", "/api/github/repos",
                 "/api/entry-runs", "/api/catalog"):
        status, _, body = _req(locked["base"] + path)
        assert status == 401 and json.loads(body)["locked"] is True, path
    for path in ("/api/agents/planner", "/api/entry-runs/x/publish", "/api/catalog/x/install",
                 "/api/github/connect", "/api/github/select"):
        assert _req(locked["base"] + path, method="POST", body={})[0] == 401, path


# Returns a signed-in owner session for the locked server (tests.support.signin).
def _session(locked):
    from tests.support import signin

    return signin.owner_session(locked["base"])


# An old `/?key=` startup link is just the page: no session, redirect or
# cookie, and the API stays refused without a real session.
def test_an_old_startup_link_opens_nothing_and_sets_no_cookie(locked):
    _session(locked)                 # sign-in set up and an owner enrolled
    for key in ("k" * 32, "%C3%A9"):
        status, headers, body = _req(locked["base"] + f"/?key={key}")
        assert status == 200 and "Location" not in headers and "Set-Cookie" not in headers
        assert b"#s=" not in body
    assert _req(locked["base"] + "/api/conversations")[0] == 401
    assert _req(locked["base"] + "/api/conversations", session="guessed")[0] == 401
    assert _req(locked["base"] + "/api/conversations", session=_session(locked))[0] == 200


# Boundary: cookies. A session sent as a cookie opens nothing (another loopback
# port could replay a cookie).
def test_a_session_sent_as_a_cookie_is_not_a_session(locked):
    session = _session(locked)
    assert _req(locked["base"] + "/api/conversations", cookie=f"haskap_session={session}")[0] == 401
    assert _req(locked["base"] + "/api/agents/planner", method="POST", body={},
                cookie=f"haskap_session={session}")[0] == 401


# Boundary: cross-site writes. A request with a session but another site's
# Origin is refused with 403.
def test_a_session_does_not_make_a_cross_site_write_acceptable(locked):
    session = _session(locked)
    status, _, _ = _req(locked["base"] + "/api/github/select", method="POST", body={"full_name": "a/b"},
                        session=session, origin="https://evil.example")
    assert status == 403


# The owner session never reaches a run the UI starts (a host run, `harness host run`), in its
# argv or environment.
def test_the_session_never_reaches_a_child(locked, monkeypatch, tmp_path):
    from harness.ui import host_runs

    session = _session(locked)
    seen = {}

    # Stand-in started process that never ends.
    class P:
        pid = 1
        # Returns None (still running).
        def poll(self):
            return None

    monkeypatch.setattr(locked["state"], "host_runs_root", tmp_path / "host-runs", raising=False)
    locked["state"].host_spawn = lambda argv, **kw: seen.update(argv=argv, env=kw.get("env")) or P()
    status, _ = host_runs.launch(locked["state"], "host-1", {}, model="claude-code/m", usd=1.0,
                                 goal="x", repo="")
    assert status == 202 and seen["argv"]
    assert not any(session in a for a in seen["argv"])
    assert session not in json.dumps(seen["env"] or {})




# --------------------------------------------------------------------------
# 1b. No publishing credential in any file the sandbox mounts
# --------------------------------------------------------------------------

# Provides an empty stand-in harness root (paths.harness_root) with GITHUB_TOKEN unset;
# function scope.
@pytest.fixture
def fake_harness_root(tmp_path, monkeypatch):
    root = tmp_path / "harness-root"
    root.mkdir()
    # The one definition the env-file scan reads.
    monkeypatch.setattr("harness.paths.harness_root", lambda: root)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return root


# Boundary: a publishing token in a dotenv file of the harness checkout. It is never used
# (TokenPlacementError without the value), and the scan names the file.
@pytest.mark.parametrize("line", [
    "GITHUB_TOKEN=ghp_" + "A" * 36,
    "export GH_TOKEN='github_pat_" + "B" * 40 + "'",
    "SOMETHING_ELSE=ghp_" + "C" * 36,
])
def test_a_github_token_in_a_mounted_env_file_is_refused_everywhere(fake_harness_root, line):
    (fake_harness_root / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-x\n" + line + "\n", encoding="utf-8")
    with pytest.raises(auth.TokenPlacementError) as exc:
        auth.load_token()
    assert "Agents can read that file" in str(exc.value)
    assert "A" * 36 not in str(exc.value) and "B" * 40 not in str(exc.value), "never the value"
    problems = auth.credentials_in_sandbox_files()
    assert problems and str(fake_harness_root / ".env") in problems[0]


# A dotenv file in the checkout holding only provider keys is not a publishing
# credential problem.
def test_provider_keys_alone_in_env_are_fine(fake_harness_root):
    (fake_harness_root / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-x\nOPENAI_API_KEY=sk-y\n", encoding="utf-8")
    assert auth.credentials_in_sandbox_files() == []


# The GitHub token is taken only from this process's exported environment or
# the token file, never from a value in the credential store that was not
# exported.
def test_the_token_is_never_read_from_the_credential_store(fake_harness_root, monkeypatch, tmp_path):
    from harness.runtime import credentials

    monkeypatch.setattr(credentials, "_SECRETS", {"GITHUB_TOKEN": "ghp_" + "D" * 36})
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert auth.load_token() == (None, "none")


# Connecting refuses a token file inside Haskap's host runs (each step's jail is given its
# run's folder) or inside the project runs work on (a run copies it into its workspace),
# says so, and writes nothing; elsewhere it is not refused for its place.
@pytest.mark.parametrize("place", ["runs", "target"])
def test_connecting_refuses_a_token_file_where_a_runs_steps_read_it(tmp_path, monkeypatch,
                                                                     place):
    from harness.config import load_config
    from harness.host import cli as host_cli

    runs, project = tmp_path / "host-runs", tmp_path / "project"
    runs.mkdir()
    project.mkdir()
    monkeypatch.setattr(host_cli, "runs_root", lambda given="": runs)
    monkeypatch.setenv("XDG_CONFIG_HOME", str((runs if place == "runs" else project) / "cfg"))
    config = load_config(ROOT / "config/pipeline.yaml")
    state = server.UIState(config, ROOT / "config/pipeline.yaml", tmp_path / "tickets")
    state.target_override = project
    r = state.github_connect(TOKEN)
    assert r["connected"] is False and r["kind"] == "token_placement"
    assert str(runs if place == "runs" else project) in r["error"]
    assert "outside Haskap's runs" in r["recovery"]
    assert not auth.token_path().exists()


# A token file outside both is not refused for its place: it goes on to GitHub (here
# unreachable, so nothing is stored).
def test_connecting_does_not_refuse_a_token_file_elsewhere(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.host import cli as host_cli

    monkeypatch.setattr(host_cli, "runs_root", lambda given="": tmp_path / "host-runs")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    config = load_config(ROOT / "config/pipeline.yaml")
    state = server.UIState(config, ROOT / "config/pipeline.yaml", tmp_path / "tickets")
    state.target_override = tmp_path / "project"
    from harness.github.client import GitHubClient, GitHubError

    def offline(self):
        raise GitHubError("offline", kind="network")

    monkeypatch.setattr(GitHubClient, "viewer", offline)
    r = state.github_connect(TOKEN)
    assert r["connected"] is False and r["kind"] == "network"
    assert not auth.token_path().exists()


# A managed clone keeps no credential in its git config: the token reaches git through the
# environment.
def test_a_managed_clone_keeps_no_credential_in_its_git_config(world):
    cfg = (world["clone"] / ".git" / "config").read_text(encoding="utf-8")
    assert "extraheader" not in cfg.lower() and "ghp_" not in cfg


# Boundary: the token in a managed clone. A dotenv file in a clone holding the
# token in use is refused (agents could have copied it), while another
# token-shaped string there is not.
def test_the_token_in_use_found_in_a_managed_clone_is_refused(tmp_path, monkeypatch):
    from harness.github import auth

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    clone = tmp_path / "data" / "haskap" / "clones" / "acme" / "widgets"
    clone.mkdir(parents=True)
    auth.save_token(TOKEN)
    (clone / ".env").write_text("SOME_OTHER=ghp_" + "Z" * 36 + "\n", encoding="utf-8")
    assert auth.load_token() == (TOKEN, "file"), "another token-shaped string is not ours"
    (clone / ".env").write_text(f"GITHUB_TOKEN={TOKEN}\n", encoding="utf-8")
    with pytest.raises(auth.TokenPlacementError, match=r"acme[\\/]widgets"):   # the file's path
        auth.load_token()


# An exported token moved out of os.environ at start-up is still the one used.
def test_an_exported_token_survives_being_moved_out_of_the_environment(
        fake_harness_root, monkeypatch, tmp_path):
    from harness.runtime import credentials

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    credentials.harden_environment(["GITHUB_TOKEN"])
    assert "GITHUB_TOKEN" not in os.environ
    assert auth.load_token() == (TOKEN, "env")
