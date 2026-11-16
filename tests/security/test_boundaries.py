# tests/security/test_boundaries.py
# Purpose: Checks the four boundaries around publishing: credentials, a
#   trustworthy approval screen, local write protection and base freshness.
# Used by: pytest (scripts/run_tests.py collects it); its helpers (_cli,
#   _move_main, needs_sandbox, ROOT) are imported by
#   tests/security/test_fail_closed.py, tests/github/test_base_refresh.py,
#   tests/github/test_git_stages.py, tests/subscriptions/test_kimi_signin.py,
#   tests/ui/test_ui_in_browser.py and tests/ui/test_workflow_ui.py.
#
# 1. Credentials. Agent-running commands start only inside the sandbox, and
#    from inside it the GitHub token file, SSH keys, keyring and daemon sockets
#    are unreachable. The UI's spec turn runs in a sandboxed child, not in the
#    process that holds the token.
# 2. A trustworthy approval screen. A record the reader can display is not
#    thereby publishable; an unavailable diff is an answer, never a crash; the
#    next step after a failure is one that can work.
# 3. Local write protection. Every /api request needs an owner session, sent
#    as a header.
# 4. Base freshness. If the default branch moved since the checks ran,
#    publishing requires a decision naming the exact new head, and the sentence
#    the person approves says the combination was not tested.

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
from harness.github import publish as pub
from harness.github.record import publication_state, read_publication
from harness.runtime import sandbox
from harness.ui import reader, server
from tests.support import audit_fixture as af
from tests.support.github_world import TOKEN, _publish, git

ROOT = Path(__file__).resolve().parents[2]
CAN_SANDBOX, WHY_NOT = sandbox.available()
needs_sandbox = pytest.mark.skipif(not CAN_SANDBOX, reason=f"no sandbox here: {WHY_NOT}")


# --------------------------------------------------------------------------
# 1. Credentials
# --------------------------------------------------------------------------

# Every agent-running command is in cli.SANDBOXED_COMMANDS, and the
# token-holding commands (ui, publish) are not.
def test_every_agent_running_command_is_sandboxed_and_the_token_holders_are_not():
    from harness import cli

    names = {f.__name__ for f in cli.SANDBOXED_COMMANDS}
    assert {"cmd_run", "cmd_resume", "cmd_spec", "cmd_spec_turn", "cmd_preflight"} <= names
    assert "cmd_ui" not in names and "cmd_publish" not in names


# The UI server never calls spec.advance or spec.metered_run itself (it holds
# the GitHub token, and the spec agent's file tool runs in whichever process
# drives it): it hands the turn to a `spec-turn` child.
def test_the_ui_never_drives_an_agent_in_its_own_process():
    src = (ROOT / "harness" / "ui" / "server.py").read_text()
    tree = ast.parse(src)
    calls = {ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert "spec.advance" not in calls and "spec.metered_run" not in calls
    assert '"spec-turn"' in src


# Runs `python -m harness.cli` with `args` and extra environment; returns the
# CompletedProcess without checking it.
def _cli(args, *, env_extra=None, cwd=ROOT, timeout=120):
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", **(env_extra or {})}
    return subprocess.run([sys.executable, "-m", "harness.cli", *args], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=timeout, check=False)


# Boundary: the GitHub token file. With settings inside the checkout (bound
# read-only, as <checkout>/haskap-data/config is by default) and a token
# exported, `harness sandbox-check` must report the token file and its contents
# hidden, nothing reachable, and the sandbox contained.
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
    token_file.write_text("ghp_" + "Q" * 36 + "\n")
    try:
        assert token_file.read_text().startswith("ghp_")
        out = _cli(["sandbox-check"], env_extra={"HASKAP_LAYOUT": "xdg", "XDG_CONFIG_HOME": str(probe / "config"),
                                                 "GITHUB_TOKEN": "ghp_" + "E" * 36})
        assert out.returncode == 0, out.stdout + out.stderr
        assert re.search(rf"^\s*hidden\s+{re.escape(str(token_file))}\s*$", out.stdout, re.MULTILINE), out.stdout
        assert re.search(r"^\s*hidden\s+the GitHub token file's contents", out.stdout, re.MULTILINE), out.stdout
        assert "REACHABLE" not in out.stdout
        assert "contained" in out.stdout
    finally:
        import shutil
        shutil.rmtree(probe, ignore_errors=True)


# Setting the sandbox marker outside the sandbox does not pass for being in
# it: sandbox-check refuses with exit 7.
@needs_sandbox
def test_setting_the_marker_outside_the_sandbox_is_refused():
    out = _cli(["sandbox-check"], env_extra={sandbox.MARKER: "1"})
    assert out.returncode == 7, out.stdout + out.stderr


# Without a sandbox, agent commands refuse (exit 7) rather than run
# unprotected, and the command function never runs.
def test_without_a_sandbox_agent_commands_refuse_rather_than_run_unprotected(monkeypatch,
                                                                              capsys):
    from harness import cli

    monkeypatch.setattr(sandbox, "verify", lambda: ["not started inside the harness sandbox"])
    monkeypatch.setattr(sandbox, "available", lambda: (False, "bubblewrap is not installed"))
    monkeypatch.delenv(sandbox.MARKER, raising=False)
    ran = []
    monkeypatch.setattr(cli, "cmd_sandbox_check", lambda a: ran.append(a) or 0)
    code = cli._enter_sandbox(cli.argparse.Namespace(tickets_root="tickets", config="config/pipeline.yaml"),
                              ["sandbox-check"])
    assert code == 7 and ran == []
    assert "cannot run agents without the sandbox" in capsys.readouterr().err


# The supervisor forwards SIGTERM (the UI's Stop) to the sandboxed command,
# which bubblewrap does not do itself, so the run can write its record.
@needs_sandbox
def test_the_supervisor_forwards_sigterm_to_the_sandboxed_command(tmp_path):
    marker, ready = tmp_path / "got", tmp_path / "ready"
    child = tmp_path / "child.py"
    child.write_text(textwrap.dedent(f"""
        import signal, sys, time, pathlib
        def h(s, f):
            pathlib.Path({str(marker)!r}).write_text(str(s)); sys.exit(0)
        signal.signal(signal.SIGTERM, h)
        pathlib.Path({str(ready)!r}).write_text("x")
        time.sleep(30)
    """))
    supervisor = tmp_path / "supervisor.py"
    supervisor.write_text(textwrap.dedent(f"""
        import sys
        from pathlib import Path
        sys.path.insert(0, {str(ROOT)!r})
        from harness.runtime import sandbox
        b = sandbox.Binds()
        b.add_rw(Path({str(tmp_path)!r}))
        b.add_ro(Path({str(ROOT)!r}))
        sandbox.add_interpreter(b)
        sys.exit(sandbox.run_supervised([sys.executable, {str(child)!r}], b,
                                        cwd=Path({str(tmp_path)!r})))
    """))
    proc = subprocess.Popen([sys.executable, str(supervisor)])
    for _ in range(150):
        if ready.exists():
            break
        time.sleep(0.1)
    assert ready.exists(), "the sandboxed child never started"
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(20) == 0
    assert marker.read_text() == str(int(signal.SIGTERM))


# Boundary: the controlling terminal. A sandboxed command started from a
# terminal runs in a session of its own and cannot open /dev/tty; Ctrl-C at the
# terminal still reaches it exactly once through the supervisor, which ends
# with the command's own exit code.
@needs_sandbox
def test_a_command_started_at_a_terminal_cannot_reach_it_and_ctrl_c_still_stops_it(tmp_path):
    import contextlib
    import pty
    import select

    marker, ready = tmp_path / "got", tmp_path / "ready"
    child = tmp_path / "child.py"
    child.write_text(textwrap.dedent(f"""
        import json, os, signal, sys, time, pathlib
        got = []
        signal.signal(signal.SIGINT, lambda s, f: got.append(s))
        try:
            os.close(os.open("/dev/tty", os.O_RDWR))
            tty = "opened"
        except OSError as e:
            tty = type(e).__name__
        pathlib.Path({str(ready)!r}).write_text(json.dumps({{"tty": tty}}))
        for _ in range(300):
            if got:
                break
            time.sleep(0.05)
        time.sleep(1.0)             # a second Ctrl-C, if one came, arrives meanwhile
        pathlib.Path({str(marker)!r}).write_text(str(len(got)))
        sys.exit(5 if got else 6)
    """))
    supervisor = tmp_path / "supervisor.py"
    supervisor.write_text(textwrap.dedent(f"""
        import sys
        from pathlib import Path
        sys.path.insert(0, {str(ROOT)!r})
        from harness.runtime import sandbox
        b = sandbox.Binds()
        b.add_rw(Path({str(tmp_path)!r}))
        b.add_ro(Path({str(ROOT)!r}))
        sandbox.add_interpreter(b)
        sys.exit(sandbox.run_supervised([sys.executable, {str(child)!r}], b,
                                        cwd=Path({str(tmp_path)!r})))
    """))
    pid, fd = pty.fork()
    if pid == 0:                    # the supervisor, in the terminal's foreground
        os.execv(sys.executable, [sys.executable, str(supervisor)])
    try:
        for _ in range(300):
            if ready.exists() and ready.read_text():
                break
            time.sleep(0.05)
        assert ready.exists(), "the sandboxed child never started"
        os.write(fd, b"\x03")       # Ctrl-C at the terminal
        status = None
        # poll, not select: this test process can hold descriptors numbered 1024 or higher.
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        for _ in range(600):
            with contextlib.suppress(OSError):
                if poller.poll(0):
                    os.read(fd, 4096)   # what it prints, so it never blocks on the terminal
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            time.sleep(0.05)
        else:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            pytest.fail("the supervisor did not end after Ctrl-C")
    finally:
        os.close(fd)
    assert json.loads(ready.read_text())["tty"] != "opened", "it holds the terminal"
    assert os.waitstatus_to_exitcode(status) == 5, "bubblewrap was killed under it"
    assert marker.read_text() == "1", "Ctrl-C reached it more than once, or not at all"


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
    """))
    starter = tmp_path / "starter.py"
    (tmp_path / "ptmp").mkdir()
    starter.write_text(textwrap.dedent(f"""
        import os, shutil, sys
        from pathlib import Path
        sys.path.insert(0, {str(ROOT)!r})
        from harness.runtime import sandbox
        b = sandbox.Binds()
        b.add_rw(Path({str(tmp_path)!r}))
        b.add_ro(Path({str(ROOT)!r}))
        sandbox.add_interpreter(b)
        argv = sandbox.bwrap_argv([sys.executable, {str(child)!r}], b,
                                  private_tmp=Path({str(tmp_path / "ptmp")!r}),
                                  cwd=Path({str(tmp_path)!r}))
        os.execv(shutil.which("bwrap"), argv)
    """))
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
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            pytest.fail("the sandboxed command did not end")
    finally:
        os.close(fd)
    assert os.waitstatus_to_exitcode(status) == 0
    assert report.read_text() != "opened", "the command inside holds the terminal"


# --------------------------------------------------------------------------
# 2. A trustworthy approval screen
# --------------------------------------------------------------------------

# Refused before any path in the record is looked at.
_NOWHERE = pub.Locations(copy_roots=(), agent_writable=())


# Writes a run record with a build and a ready_for_pr outcome and an
# archive.json of the given schema version; returns the run folder.
def _headless(run_dir: Path, *, schema=7):
    af.write(run_dir, af.build(), af.outcome("ready_for_pr"))
    (run_dir / "archive.json").write_text(json.dumps({"schema_version": schema}))
    return run_dir


# An evaluation trial's record is displayed but is record only and never
# publishable.
def test_an_evaluation_trial_is_displayable_but_never_publishable(tmp_path):
    run = _headless(tmp_path / "run-trial")
    assert reader.build_view(run).decision.status == "ready_for_pr"
    assert reader.is_record_only(run)
    assert reader.phase_of("ready_for_pr", running=False, record_only=True)["phase"] == "record"
    with pytest.raises(pub.PublishRefused) as exc:
        pub.candidate_of(run, _NOWHERE)
    assert exc.value.kind == "record_only"


# A run recorded by another schema is record only and refused as an unsupported
# development version's.
def test_a_run_from_an_older_schema_is_never_publishable(tmp_path):
    run = af.write(tmp_path / "run-old", af.run_start(), af.outcome("awaiting_approval"))
    lines = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    lines[0]["schema_version"] = 6
    (run / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    assert reader.is_record_only(run)
    with pytest.raises(pub.PublishRefused) as exc:
        pub.candidate_of(run, _NOWHERE)
    assert exc.value.kind == "record_only" and "unsupported development version" in str(exc.value)


# A run whose working copy is gone reads as record only.
def test_a_run_whose_working_copy_is_gone_reads_as_a_record(world):
    import shutil
    shutil.rmtree(world["copy"])
    assert reader.is_record_only(world["run_dir"])


# The diff request for an unreadable candidate answers record_only with a
# recovery step and nothing to approve, rather than failing the request.
def test_an_unreadable_candidate_is_an_answer_not_a_crash(tmp_path):
    from harness.config import load_config

    run = _headless(tmp_path / "runs" / "run-trial")
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    state = server.UIState(config, ROOT / "config/pipeline.yaml", tmp_path / "tickets")
    d = state.run_diff(run)
    assert d["kind"] == "record_only" and d["recovery"]
    assert "patch" not in d and "tip" not in d, "nothing to approve"


# A publication failure recorded with no authorization (an unsupported development
# version's record) is never retried or resumed: the only step offered is running the task
# again, whatever its kind.
@pytest.mark.parametrize("kind, step, retryable", [
    ("draft_unsupported", "run_again", False),
    ("stale_view", "run_again", False),
    ("stale_base", "run_again", False),
    ("drift", "run_again", False),
    ("record_only", "run_again", False),
    ("network", "run_again", False),
    ("permission", "run_again", False),
])
def test_after_a_failure_the_offered_step_is_one_that_can_work(kind, step, retryable):
    state = publication_state([{"event": "failed", "kind": kind, "recovery": "r"}])
    assert state["next_step"] == step and state["retryable"] is retryable
    assert reader.phase_of("awaiting_approval", running=False, publication=state)["action"] == step


# The page sends a spec reply under `text`, the name the server reads.
def test_the_page_sends_the_spec_answer_under_the_name_the_server_reads():
    page = (ROOT / "harness" / "ui" / "index.html").read_text()
    src = (ROOT / "harness" / "ui" / "server.py").read_text()
    call = page[page.index("'/turn'"):page.index("'/turn'") + 120]
    assert "{text," in call
    assert 'body.get("text")' in src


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
    for path in ("/api/runs", "/api/meta", "/api/github", "/api/github/repos"):
        status, _, body = _req(locked["base"] + path)
        assert status == 401 and json.loads(body)["locked"] is True, path
    for path in ("/api/run", "/api/run/x/publish", "/api/run/x/git/authorize",
                 "/api/github/connect", "/api/target"):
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
    assert _req(locked["base"] + "/api/runs")[0] == 401
    assert _req(locked["base"] + "/api/runs", session="guessed")[0] == 401
    assert _req(locked["base"] + "/api/runs", session=_session(locked))[0] == 200


# Boundary: cookies. A session sent as a cookie opens nothing (another loopback
# port could replay a cookie).
def test_a_session_sent_as_a_cookie_is_not_a_session(locked):
    session = _session(locked)
    assert _req(locked["base"] + "/api/runs", cookie=f"haskap_session={session}")[0] == 401
    assert _req(locked["base"] + "/api/run", method="POST", body={},
                cookie=f"haskap_session={session}")[0] == 401


# Boundary: cross-site writes. A request with a session but another site's
# Origin is refused with 403.
def test_a_session_does_not_make_a_cross_site_write_acceptable(locked):
    session = _session(locked)
    status, _, _ = _req(locked["base"] + "/api/target", method="POST", body={"path": "/"},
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
# 4. Base freshness
# --------------------------------------------------------------------------

# Pushes `n` commits to the world's origin main from its seed clone and returns
# the new head.
def _move_main(w, n=2):
    seed = w["tmp"] / "seed"
    for i in range(n):
        (seed / f"other-{time.monotonic_ns()}.txt").write_text(str(i))
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", f"other {i}")
    git(seed, "push", "-q", "origin", "main")
    return git(w["bare"], "rev-parse", "main")


# A fresh base publishes without a decision and records base_fresh.
def test_a_fresh_base_publishes_without_a_decision(world):
    c = pub.candidate_of(world["run_dir"], world["where"])
    f = pub.freshness(c, world["client"], "acme/widgets", "main")
    assert f["fresh"] is True and f["ahead_by"] == 0
    assert _publish(world)["state"] == "published"
    approved = next(r for r in read_publication(world["run_dir"].name) if r["event"] == "approved")
    assert approved["base_fresh"] is True and approved["stale_accepted"] is False


# Boundary: base freshness. A moved default branch refuses publishing without
# a decision (stale_base, naming the commit count), and no PR or branch is made.
def test_a_moved_default_branch_refuses_publishing_without_a_decision(world):
    head = _move_main(world)
    c = pub.candidate_of(world["run_dir"], world["where"])
    f = pub.freshness(c, world["client"], "acme/widgets", "main")
    assert f == {"fresh": False, "default_branch": "main", "base_sha": world["base_sha"],
                 "head_sha": head, "ahead_by": 2}
    with pytest.raises(pub.PublishRefused) as exc:
        _publish(world)
    assert exc.value.kind == "stale_base" and "2 commit(s)" in str(exc.value)
    assert world["fake"].pulls == [] and git(world["bare"], "rev-parse", "--verify", "--quiet",
                                             "refs/heads/haskap/run-1", check=False) == ""
    assert not any(r["event"] == "approved" for r in read_publication(world["run_dir"].name))


# A decision about one head does not cover a later one: publishing is refused
# as moved again.
def test_a_decision_about_one_head_does_not_cover_a_later_one(world):
    first = _move_main(world, 1)
    _move_main(world, 1)
    with pytest.raises(pub.PublishRefused) as exc:
        _publish(world, accept_stale_head=first)
    assert exc.value.kind == "stale_base" and "moved again" in str(exc.value)
    assert world["fake"].pulls == [] and git(world["bare"], "branch", "--list", "haskap/*") == ""


# Publishing a stale base deliberately records the decision, and the sentence approved says
# that the change was not tested with those commits.
def test_publishing_a_stale_base_deliberately_says_so_in_the_record_and_the_pr(world):
    head = _move_main(world)
    assert _publish(world, accept_stale_head=head)["state"] == "published"
    recs = read_publication(world["run_dir"].name)
    approved = next(r for r in recs if r["event"] == "approved")
    assert approved["stale_accepted"] is True and approved["remote_head"] == head
    assert approved["commits_since_base"] == 2
    sentence = next(r for r in recs if r["event"] == "authorized")["sentence"]
    assert "was not tested together with those commits" in sentence
    assert world["base_sha"][:12] in sentence and head[:12] in sentence


# The approval endpoint takes the stale-base decision only as a commit sha (anything else is an
# input error, with nothing recorded or started), and the authorization it records carries it.
def test_the_publish_endpoint_carries_the_decision_only_as_a_commit(ui):
    from harness.github import stages
    from tests.support.github_world import approve_body

    auth.save_token(TOKEN)  # connected: the commit's author is the account
    seen = []
    ui["state"].spawn = lambda argv, **kw: seen.append(argv) or type(
        "P", (), {"pid": 1, "poll": lambda self: None})()
    tip = ui["world"]["tip"]
    _, bad = ui["state"].git_authorize("run-1", approve_body(ui, "run-1", tip,
                                                             accept_stale_base="yes"))
    assert bad["started"] is False and bad["kind"] == "input" and seen == []
    assert stages.read_publication("run-1") == []
    _, ok = ui["state"].git_authorize("run-1", approve_body(ui, "run-1", tip,
                                                            accept_stale_base="b" * 40))
    assert ok["started"], ok
    assert seen[0][seen[0].index("--authorization") + 1] == ok["auth_id"]
    recorded = stages.find_authorization(stages.read_publication("run-1"), ok["auth_id"])
    assert recorded["accept_stale_base"] == "b" * 40


# Publication errors never carry the token, and the redactor replaces it.
def test_errors_never_carry_the_token_through_the_new_paths(world):
    _move_main(world)
    with pytest.raises(pub.PublishRefused) as exc:
        _publish(world)
    assert TOKEN not in str(exc.value) and TOKEN not in json.dumps(exc.value.to_json())
    assert auth.redact(TOKEN, TOKEN) == "[token]"


# --------------------------------------------------------------------------
# 1b. No publishing credential in any file the sandbox mounts
# --------------------------------------------------------------------------

# Provides an empty stand-in harness root (sandbox.HARNESS_ROOT and
# paths.harness_root) with GITHUB_TOKEN unset; function scope.
@pytest.fixture
def fake_harness_root(tmp_path, monkeypatch):
    root = tmp_path / "harness-root"
    root.mkdir()
    monkeypatch.setattr(sandbox, "HARNESS_ROOT", root)
    # The one definition the env-file scan reads.
    monkeypatch.setattr("harness.paths.harness_root", lambda: root)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return root


# Boundary: a publishing token in a dotenv file of the harness checkout, which
# agents can read. It is never used (TokenPlacementError without the value),
# and sandbox.verify reports it, so agents do not start.
@pytest.mark.parametrize("line", [
    "GITHUB_TOKEN=ghp_" + "A" * 36,
    "export GH_TOKEN='github_pat_" + "B" * 40 + "'",
    "SOMETHING_ELSE=ghp_" + "C" * 36,
])
def test_a_github_token_in_a_mounted_env_file_is_refused_everywhere(fake_harness_root, line):
    (fake_harness_root / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-x\n" + line + "\n")
    with pytest.raises(auth.TokenPlacementError) as exc:
        auth.load_token()
    assert "Agents can read that file" in str(exc.value)
    assert "A" * 36 not in str(exc.value) and "B" * 40 not in str(exc.value), "never the value"
    problems = [p for p in sandbox.verify() if "publishing credential" in p]
    assert problems and str(fake_harness_root / ".env") in problems[0]


# A dotenv file in the checkout holding only provider keys is not a publishing
# credential problem.
def test_provider_keys_alone_in_env_are_fine(fake_harness_root):
    (fake_harness_root / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-x\nOPENAI_API_KEY=sk-y\n")
    assert auth.credentials_in_sandbox_files() == []
    assert not [p for p in sandbox.verify() if "publishing credential" in p]


# The GitHub token is taken only from this process's exported environment or
# the token file, never from a value in the credential store that was not
# exported.
def test_the_token_is_never_read_from_the_credential_store(fake_harness_root, monkeypatch, tmp_path):
    from harness.runtime import credentials

    monkeypatch.setattr(credentials, "_SECRETS", {"GITHUB_TOKEN": "ghp_" + "D" * 36})
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert auth.load_token() == (None, "none")


# Connecting refuses a token file path inside a mounted place (here under the
# runs folder) and writes nothing.
def test_connecting_refuses_a_token_file_inside_a_mounted_path(tmp_path, monkeypatch):
    from harness.config import load_config

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "runs" / "cfg"))
    state = server.UIState(config, ROOT / "config/pipeline.yaml", tmp_path / "tickets")
    r = state.github_connect(TOKEN)
    assert r["connected"] is False and r["kind"] == "token_placement"
    assert not auth.token_path().exists()


# A managed clone (mounted read-only) keeps no credential in its git config:
# the token reaches git through the environment.
def test_a_managed_clone_keeps_no_credential_in_its_git_config(world):
    cfg = (world["clone"] / ".git" / "config").read_text()
    assert "extraheader" not in cfg.lower() and "ghp_" not in cfg
    assert sandbox._clone_credentials() == [] or all(
        str(world["clone"]) not in p for p in sandbox._clone_credentials())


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
    (clone / ".env").write_text("SOME_OTHER=ghp_" + "Z" * 36 + "\n")
    assert auth.load_token() == (TOKEN, "file"), "another token-shaped string is not ours"
    (clone / ".env").write_text(f"GITHUB_TOKEN={TOKEN}\n")
    with pytest.raises(auth.TokenPlacementError, match="acme/widgets"):
        auth.load_token()


# Boundary: dotenv files of the checkout and the target. They are the user's
# secrets (a run gets its provider keys through its environment, which
# confined agents cannot read); inside the sandbox both read as empty.
@needs_sandbox
def test_dotenv_files_of_the_checkout_and_the_target_read_empty_inside(tmp_path):
    from harness.config import load_config

    target = tmp_path / "target"
    target.mkdir()
    (target / ".env").write_text("DATABASE_PASSWORD=hunter2\n")
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import sys\n"
        f"print(repr(open({str(target / '.env')!r}).read()))\n"
        f"print(repr(open({str(ROOT / '.env')!r}).read()) if __import__('os').path.exists("
        f"{str(ROOT / '.env')!r}) else \"''\")\n")
    cfg = load_config(ROOT / "config/pipeline.yaml").model_copy(update={
        "repo_path": target, "runs_root": tmp_path / "runs"})
    b = sandbox.binds_for(cfg, harness_root=sandbox.HARNESS_ROOT)
    b.add_rw(tmp_path)
    out = tmp_path / "out.txt"
    code = sandbox.run_supervised(
        ["sh", "-c", f"{sys.executable} {probe} > {out}"], b, cwd=tmp_path)
    assert code == 0
    assert out.read_text().split() == ["''", "''"], out.read_text()


# An exported token moved out of os.environ at start-up is still the one used.
def test_an_exported_token_survives_being_moved_out_of_the_environment(
        fake_harness_root, monkeypatch, tmp_path):
    from harness.runtime import credentials

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    credentials.harden_environment(["GITHUB_TOKEN"])
    assert "GITHUB_TOKEN" not in os.environ
    assert auth.load_token() == (TOKEN, "env")
