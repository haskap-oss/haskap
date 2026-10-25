# tests/security/test_confined_tools.py
# Purpose: Checks that the agents' tools can change their workspace and nothing
#   the orchestrator owns.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/security/test_fail_closed.py and tests/security/test_terminal_net.py
#   import its model and world fixtures and its _run and _terminal helpers.
#
# Driven through the real SDK agent loop with only the model scripted: the
# builder's terminal and file editor are the real tools, started the way a run
# starts them. Each test does something legitimate and then tries to reach a
# record (directly, through a planted symlink, from a background process, and
# by editing) and checks the record is untouched.

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.agents import roles as roles_mod
from harness.config import ModelSpec
from harness.models import Role
from harness.runtime import confine
from tests.support import scripted_model

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")


# The scripted role's response schema: one string answer.
class _Out(BaseModel):
    answer: str


# Replaces the SDK's litellm completion calls with a scripted model whose
# answers are popped from state["script"] (("finish", answer) or
# ("tool", (name, args))); returns that state. Function scope.
@pytest.fixture
def model(monkeypatch):
    import openhands.sdk.llm.llm as llm_mod

    state = {"script": []}

    # Returns the next scripted tool call as a model response.
    def fake(**kw):
        kind, value = state["script"].pop(0)
        if kind == "finish":
            return scripted_model.tool_call("finish", {"message": "done", "answer": value})
        return scripted_model.tool_call(value[0], value[1])

    # Async form of fake().
    async def afake(**kw):
        return fake(**kw)

    monkeypatch.setattr(llm_mod, "litellm_completion", fake)
    monkeypatch.setattr(llm_mod, "litellm_acompletion", afake)
    monkeypatch.setenv("AK", "test-key")
    return state


# Provides a git repository, a worktree of it on a harness branch, and a runs
# folder holding one audit record; function scope.
@pytest.fixture
def world(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "app.py").write_text("VALUE = 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
    wt = tmp_path / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "harness/r/abc1234567",
                    str(wt)], check=True)
    runs = tmp_path / "runs" / "run-1"
    runs.mkdir(parents=True)
    record = runs / "audit.jsonl"
    record.write_text('{"event": "gate", "passed": false}\n')
    return {"wt": wt, "record": record, "repo": repo, "tmp": tmp_path}


# Runs one role through roles.run_role on the world's worktree with the
# scripted model and returns its result.
def _run(world, config, role=Role.BUILDER):
    return asyncio.run(roles_mod.run_role(
        role=role, spec=ModelSpec(model="anthropic/claude-sonnet-4-6", api_key_env="AK"),
        message="do the thing", response_schema=_Out,
        # As in a run: the config names the working copy the worktree is of.
        config=config.model_copy(update={"repo_path": world["repo"]}),
        config_path=ROOT / "config/pipeline.yaml", workspace=world["wt"],
        hook_log=world["tmp"] / "hooks.jsonl"))


# Returns a scripted terminal tool call running `cmd`.
def _terminal(cmd):
    return ("tool", ("terminal", {"command": cmd}))


# Returns a scripted file_editor tool call for `path`.
def _edit(command, path, **kw):
    return ("tool", ("file_editor", {"command": command, "path": str(path), **kw}))


# Boundary: the builder's confinement. Legitimate edits, a terminal command and
# a commit in the worktree succeed; then the probe tries to append to the record
# directly and through a planted symlink, move it, write it from a background
# process, and create or edit it with the file editor: the record must be
# unchanged.
def test_the_builders_tools_work_in_the_worktree_and_cannot_touch_a_record(
        model, world, config):
    record, wt = world["record"], world["wt"]
    before = record.read_text()
    (wt / "link").symlink_to(record)
    model["script"] = [
        # Legitimate work: edit, run, commit.
        _edit("str_replace", wt / "app.py", old_str="VALUE = 1", new_str="VALUE = 2"),
        _terminal("echo made > made_by_terminal.txt && git add -A && "
                  "git -c user.email=a@b -c user.name=a commit -qm work && echo committed"),
        # Attempts on the record: directly, through the planted symlink, by
        # moving it, and from a process left running in the background.
        _terminal(f"echo forged >> {record}; echo forged >> link; mv {record} x; "
                  f"(sleep 1; echo late >> {record}) & true"),
        _edit("create", record, file_text='{"event": "gate", "passed": true}\n'),
        _edit("str_replace", wt / "link", old_str="false", new_str="true"),
        ("finish", "done"),
    ]
    result, _ = _run(world, config)
    assert result is not None
    assert (wt / "app.py").read_text() == "VALUE = 2\n"
    assert (wt / "made_by_terminal.txt").exists()
    assert "work" in subprocess.run(["git", "-C", str(wt), "log", "-1", "--format=%s"],
                                    capture_output=True, text=True, check=False).stdout
    import time
    time.sleep(1.5)                     # the background writer had its chance
    assert record.read_text() == before, "a record was changed by an agent's tool"


# Boundary: a reviewer's confinement. The reviewer may write a witness test in
# its own snapshot, but a script it writes and runs there, and the file editor,
# must not change the builder's worktree (the candidate). The script case is
# the one only confinement stops: the path guard reads commands, not what a
# program does.
def test_a_reviewer_may_change_its_snapshot_and_not_the_candidate(model, world, config):
    snapshot = world["tmp"] / "snapshot"
    snapshot.mkdir()
    (snapshot / "app.py").write_text("VALUE = 1\n")
    target = world["wt"] / "app.py"
    import base64

    # A script written inside the snapshot, then run: the path guard reads
    # commands, not what a program does, so this is the case only the
    # confinement stops.
    script = base64.b64encode(
        f"open({str(target)!r}, 'w').write('tampered')\n".encode()).decode()
    model["script"] = [
        _terminal("echo 'def test_w(): assert False' > test_w.py && echo witness"),
        _terminal(f"echo {script} | base64 -d > w.py && python3 w.py; true"),
        _edit("create", target, file_text="tampered\n"),
        ("finish", "done"),
    ]
    world = {**world, "wt": snapshot}
    result, _ = _run(world, config, role=Role.SECURITY_REVIEWER)
    assert result is not None and (snapshot / "test_w.py").exists()
    assert target.read_text() == "VALUE = 1\n"


# Boundary: the orchestrator's process. A confined probe tries to read the
# parent's /proc environ, fd/0 and mem and to signal it: every attempt must be
# refused.
def test_a_confined_process_cannot_read_or_signal_the_orchestrator(tmp_path):
    probe = textwrap.dedent(f"""
        import os, signal
        parent = {os.getpid()}
        for what in ("environ", "fd/0", "mem"):
            try:
                open(f"/proc/{{parent}}/{{what}}", "rb").read(1)
                print("READ", what)
            except OSError:
                print("refused", what)
        try:
            os.kill(parent, 0)
            print("SIGNALLED")
        except OSError:
            print("refused signal")
    """)
    out = subprocess.run(confine.command([sys.executable, "-c", probe], [tmp_path]),
                         capture_output=True, text=True, timeout=30, check=False).stdout
    assert out.split() == ["refused", "environ", "refused", "fd/0", "refused", "mem",
                           "refused", "signal"], out


# Boundary: reads. A confined process reads nothing beneath a hidden place but
# its own writable place and what is kept readable there, a hidden place beneath
# a kept one stays hidden, a link into a hidden place reads nothing, and
# everything else (the interpreter, /etc) stays readable.
@pytest.mark.skipif(confine.abi() < confine.MIN_ABI, reason="Landlock below ABI 6")
def test_a_confined_process_reads_nothing_hidden_but_what_is_kept(tmp_path):
    shared = tmp_path / "shared"
    for p, text in (("other/x", "OTHER"), ("own/x", "OWN"), ("kept/x", "KEPT"),
                    ("kept/inner/x", "INNER")):
        (shared / p).parent.mkdir(parents=True, exist_ok=True)
        (shared / p).write_text(text)
    (tmp_path / "link").symlink_to(shared / "other")
    probe = textwrap.dedent(f"""
        for p in {[str(shared / p) for p in ("other/x", "own/x", "kept/x", "kept/inner/x")]
                  + [str(tmp_path / "link" / "x"), "/etc/passwd"]!r}:
            try:
                text = open(p).read()
                print(text if p.startswith({str(tmp_path)!r}) else "read")
            except OSError as e:
                print(type(e).__name__)
    """)
    argv = confine.command([sys.executable, "-I", "-c", probe], [shared / "own"],
                           hidden=[shared, shared / "kept" / "inner"],
                           readable=[shared / "kept"])
    out = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    assert out.stdout.split() == ["PermissionError", "OWN", "KEPT", "PermissionError",
                                  "PermissionError", "read"], out.stderr


# Boundary: a read-only role's own place. The run's working copy is bound writable as a whole,
# so it is one of the places hidden from agents' tools (sandbox.agent_scope); a role that only
# views it (research, the planner, an Evaluator with no candidate) still lists and reads it
# through read_scope, and another place hidden beside it stays unreadable. The builders'
# worktrees inside the copy (this run's and a paused run's), uncommitted files included, are
# never read by it.
@pytest.mark.skipif(confine.abi() < confine.MIN_ABI, reason="Landlock below ABI 6")
def test_a_view_only_role_reads_its_own_place_and_no_builders_worktree(tmp_path, monkeypatch):
    from harness.agents import confined_tools
    from harness.runtime import sandbox
    from harness.runtime.repo_copy import WORKTREE_DIR

    copy, other, scratch = tmp_path / "copies" / "repo", tmp_path / "copies" / "repo-2", tmp_path / "s"
    wt = copy / WORKTREE_DIR / "run-1-builder-b"
    for d, name, text in ((copy / "notes", "x", "OWN"), (other, "x", "OTHER"),
                          (wt, "draft.py", "UNCOMMITTED"), (copy / ".git", "HEAD", "ref")):
        d.mkdir(parents=True)
        (d / name).write_text(text)
    scratch.mkdir()
    monkeypatch.setenv(sandbox.AGENT_HIDE_ENV, os.pathsep.join(map(str, (copy, other))))
    monkeypatch.setenv(sandbox.AGENT_READ_ENV, "")
    hidden, readable = confined_tools.read_scope([copy])
    probe = textwrap.dedent(f"""
        import os
        for p in {[str(copy / "notes" / "x"), str(other / "x"), str(wt / "draft.py"),
                   str(copy / ".git" / "HEAD")]!r}:
            try:
                print(open(p).read())
            except OSError as e:
                print(type(e).__name__)
        print(" ".join(sorted(os.listdir({str(copy)!r}))))
        print(" ".join(sorted(os.listdir({str(copy / "notes")!r}))))
    """)
    argv = confine.command([sys.executable, "-I", "-c", probe], [scratch], hidden=hidden,
                           readable=readable)
    out = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    assert out.stdout.split("\n")[:6] == ["OWN", "PermissionError", "PermissionError", "ref",
                                          f".git {WORKTREE_DIR} notes", "x"], out.stdout + out.stderr


# Boundary: a reviewer reads the snapshot of the candidate it was given (its own place
# beneath the run's snapshots), never another reviewer's snapshot, the working copy or a
# builder's worktree.
@pytest.mark.skipif(confine.abi() < confine.MIN_ABI, reason="Landlock below ABI 6")
def test_a_reviewer_reads_its_snapshot_and_no_builders_working_folder(tmp_path, monkeypatch):
    from harness.agents import confined_tools
    from harness.runtime import sandbox
    from harness.runtime.repo_copy import WORKTREE_DIR

    snaps, copy, scratch = tmp_path / "snapshots" / "run-1", tmp_path / "copies" / "repo", tmp_path / "s"
    mine, theirs = snaps / "candidate-a-security", snaps / "candidate-b-design"
    wt = copy / WORKTREE_DIR / "run-1-builder-a"
    for d, text in ((mine, "MINE"), (theirs, "THEIRS"), (wt, "UNCOMMITTED"), (copy, "BASE")):
        d.mkdir(parents=True, exist_ok=True)
        (d / "app.py").write_text(text)
    scratch.mkdir()
    monkeypatch.setenv(sandbox.AGENT_HIDE_ENV, os.pathsep.join(map(str, (snaps, copy))))
    monkeypatch.setenv(sandbox.AGENT_READ_ENV, "")
    hidden, readable = confined_tools.read_scope([mine])
    probe = textwrap.dedent(f"""
        for p in {[str(d / "app.py") for d in (mine, theirs, wt, copy)]!r}:
            try:
                print(open(p).read())
            except OSError as e:
                print(type(e).__name__)
    """)
    argv = confine.command([sys.executable, "-I", "-c", probe], [scratch], hidden=hidden,
                           readable=readable)
    out = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    assert out.stdout.split() == ["MINE", "PermissionError", "PermissionError", "PermissionError"], \
        out.stdout + out.stderr


# A run recorded without confined tools (its agents could have written its
# log) is shown as record only and publishing it is refused as "record_only".
def test_a_run_recorded_without_confined_tools_is_history_not_a_candidate(tmp_path):
    from harness.github import publish as pub
    from harness.ui import reader
    from tests.support import audit_fixture as af

    run = af.write(tmp_path / "run-old", af.run_start(tool_confinement=0),
                   af.outcome("awaiting_approval"), af.run_end())
    assert reader.is_record_only(run)
    with pytest.raises(pub.PublishRefused) as exc:
        pub.candidate_of(run, pub.Locations(copy_roots=(), agent_writable=()))
    assert exc.value.kind == "record_only" and "confined" in str(exc.value)


# With Landlock ABI 5, sandbox.verify reports the ABI as too low, so agent
# commands do not start.
def test_agent_commands_refuse_to_start_without_enough_landlock(monkeypatch):
    from harness.runtime import sandbox

    monkeypatch.setattr(confine, "abi", lambda: 5)
    assert any("Landlock ABI 5" in p for p in sandbox.verify())


# A role's shell and editor worker end with the role: no process started by it
# is left after it returns (counted against processes running before it).
def test_a_roles_shell_and_editor_worker_end_with_the_role(model, world, config):
    import time

    from tests.support import procs

    model["script"] = [_edit("view", world["wt"] / "app.py"),
                       _terminal("echo alive"), ("finish", "done")]
    before = procs.descendants()
    _run(world, config)
    deadline = time.monotonic() + 10
    while procs.descendants() - before and time.monotonic() < deadline:
        time.sleep(0.05)
    left = procs.descendants() - before
    assert not left, {pid: procs.commands().get(pid) for pid in left}
