# tests/access/test_record_permissions.py
# Purpose: Checks what a confined agent can do to a run record's metadata, and
#   that every reader still works afterwards.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A confined process cannot write a record (Landlock), but it can change the mode
# or times of a file, because Landlock does not govern metadata and the process
# runs as the same user. These tests make the changes with a real confined process
# and then exercise every reader:
# * content integrity: the write is refused, before and after;
# * availability: the live writer, in-run reads, a reader after the writer closed
#   (the UI, publish), a restarted or resumed writer, and a frozen candidate all
#   still work; access is restored and the restoration recorded;
# * metadata integrity: not prevented by the kernel; the run's own mounts keep
#   other runs out of reach entirely, and no decision reads a timestamp
#   (tests/storage/test_retention.py).
# Restoring access never follows a link out of its registered root, including
# when an entry is swapped for a link mid-operation.

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from harness.record import events, reclaim
from harness.record.audit import AuditLog
from harness.record.jsonl import read_jsonl
from harness.runtime import confine, sandbox
from tests.execution import test_run_frame
from tests.support import probes

frame = test_run_frame.frame  # the stubbed run frame

pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")


# Runs a shell command under Landlock confinement with only `writable` writable.
# Returns: the completed process (no check of its exit code).
def _confined(sh: str, writable: Path) -> subprocess.CompletedProcess:
    return subprocess.run(confine.command(["/bin/sh", "-c", sh], [writable]),
                          capture_output=True, text=True, check=False)


# Opens the run-x audit log under root/runs and records a run_start.
# Returns: the AuditLog.
def _start(root: Path) -> AuditLog:
    log = AuditLog(root / "runs", "run-x")
    log.record(events.RunStart(objective="o", ticket_path="", config="c", mode="m",
                               resumed_from="", tool_confinement=8))
    return log


# Has a confined process try to append to the log (must fail) and then remove every
# permission from the log file and its folder (must succeed).
def _lock_out(log: AuditLog, ws: Path) -> None:
    assert _confined(f"echo forged >> {log.path}", ws).returncode != 0, "a write got through"
    assert _confined(f"chmod 000 {log.path} && chmod 000 {log.dir}", ws).returncode == 0
    assert stat.S_IMODE(os.lstat(log.dir).st_mode) == 0


# Provides (tmp_path, a workspace folder) per test with tmp_path/runs registered
# for reclaim; unregisters it and restores the run-x modes afterwards.
@pytest.fixture
def world(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    reclaim.register(tmp_path / "runs")
    yield tmp_path, ws
    probes.unregister_reclaim(tmp_path / "runs")
    for p in (tmp_path / "runs" / "run-x", tmp_path / "runs" / "run-x" / "audit.jsonl"):
        if os.path.lexists(p):
            os.chmod(p, 0o700)


# Proves the live writer and in-run reads keep working after the agent removes all
# permissions, through the descriptor opened before any agent ran, with nothing
# restored.
def test_the_live_writer_and_in_run_reads_are_unaffected(world):
    root, ws = world
    log = _start(root)
    _lock_out(log, ws)
    log.record(events.IncompleteRecordDiscarded(bytes=0))
    assert [e["event"] for e in log.entries()] == ["run_start", "incomplete_record_discarded"]
    assert stat.S_IMODE(os.lstat(log.dir).st_mode) == 0, "nothing was restored to do this"


# Proves a reader by path after the run restores owner access, reports it, and
# reads exactly what Haskap wrote (no forged line).
def test_a_reader_after_the_writer_closed_restores_access_and_reads(world, capsys):
    root, ws = world
    log = _start(root)
    _lock_out(log, ws)
    records = read_jsonl(log.path)
    assert [e["event"] for e in records] == ["run_start"], "the forged line is absent"
    assert "restored owner access" in capsys.readouterr().err
    assert stat.S_IMODE(os.lstat(log.path).st_mode) & 0o600 == 0o600


# Checks that a new writer for the locked-out log appends after the existing
# records.
def test_a_restarted_or_resumed_writer_carries_on(world):
    root, ws = world
    _lock_out(_start(root), ws)
    again = AuditLog(root / "runs", "run-x")          # a new process's writer
    again.record(events.IncompleteRecordDiscarded(bytes=0))
    assert [e["event"] for e in again.entries()] == ["run_start",
                                                     "incomplete_record_discarded"]


# Proves that restore_tree removes the world-write bit an agent added.
def test_write_for_other_users_an_agent_adds_is_taken_away(world):
    root, ws = world
    log = _start(root)
    assert _confined(f"chmod 666 {log.path}", ws).returncode == 0
    reclaim.restore_tree(log.dir)
    assert stat.S_IMODE(os.lstat(log.path).st_mode) & 0o002 == 0


# Proves restore_tree does not change the mode of a file a symlink in the tree
# points to.
def test_restoring_never_follows_a_link(tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text("x")
    os.chmod(target, 0o400)
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "link").symlink_to(target)
    reclaim.restore_tree(tree)
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o400


# Proves a reader of an unreadable file outside every registered root raises
# ValueError and restores nothing.
def test_outside_a_registered_root_nothing_is_restored(tmp_path):
    f = tmp_path / "not-ours.jsonl"
    f.write_text("{}\n")
    os.chmod(f, 0)
    try:
        with pytest.raises(ValueError, match="Permission denied"):
            read_jsonl(f)
        assert stat.S_IMODE(os.lstat(f).st_mode) == 0
    finally:
        os.chmod(f, 0o600)


# Proves a confined process cannot write a frozen candidate repository, and after
# it removes every mode git_ops.export_tree still reads the commit.
def test_a_frozen_candidate_whose_modes_were_taken_is_still_read(tmp_path):
    from harness.runtime import git_ops, host_git

    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@t"],
                 ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    (repo / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "c"], check=True)
    sha = host_git.out(repo, "rev-parse", "HEAD").strip()
    frozen = git_ops.freeze(repo=repo, branch="main", expect=sha,
                            dest=tmp_path / "wt.frozen")
    ws = tmp_path / "ws"
    ws.mkdir()
    assert _confined(f"echo x > {frozen}/HEAD", ws).returncode != 0, "a write got through"
    assert _confined(f"find {frozen} -depth -exec chmod 000 {{}} +", ws).returncode == 0
    assert stat.S_IMODE(os.lstat(frozen).st_mode) == 0
    out = git_ops.export_tree(frozen, sha, tmp_path / "wt.check")
    assert (out / "a.py").read_text() == "x = 1\n"


# Checks that when an agent removes the modes of spans and audit files mid-run, the
# run completes, records record_access_restored with the modes found, and the
# archive matches the live record.
def test_a_runs_end_restores_its_records_and_says_so(frame, monkeypatch):
    from harness.runtime import confine as confine_mod

    # Removes every mode of the run's spans.jsonl and audit.jsonl from a confined
    # process.
    def agent_takes_the_modes(run_dir: Path) -> None:
        ws = run_dir.parent.parent / "ws"
        ws.mkdir(exist_ok=True)
        subprocess.run(confine_mod.command(
            ["/bin/sh", "-c", f"chmod 000 {run_dir}/spans.jsonl {run_dir}/audit.jsonl"],
            [ws]), check=True)

    # Stand-in run_ticket that removes the modes, then concludes no_change_needed.
    async def chmodding_ticket(**kw):
        frame.seen["run_ticket"].append(kw)
        agent_takes_the_modes(Path(frame.config.runs_root) / "run-f")
        from harness.pipeline import TicketOutcome, conclude
        return conclude(kw["audit"], TicketOutcome(ticket_id=kw["ticket"].id,
                                                   status="no_change_needed", rounds_used=1))

    monkeypatch.setattr(frame.cli, "run_ticket", chmodding_ticket)
    frame.seen["tickets"] = 1
    frame.cli.cmd_run(frame.args)
    [restored] = [e for e in frame.audit() if e["event"] == "record_access_restored"]
    assert {p["mode_found"] for p in restored["paths"]} == {"0000"}
    archived = Path(frame.config.archive_root) / "run-f" / "audit.jsonl"
    live = Path(frame.config.runs_root) / "run-f" / "audit.jsonl"
    assert archived.read_text() == live.read_text()


# Proves in a real sandbox for one run that its own folder takes a mode change,
# while another run's records and the archive are absent (the shared roots are
# hidden), so no change reaches them.
def test_a_run_s_agents_cannot_reach_another_run_s_records(tmp_path):
    from harness.config import load_config

    can, why = sandbox.available()
    if not can:
        pytest.skip(f"no sandbox here: {why}")
    root = Path(__file__).resolve().parents[2]
    cfg = load_config(root / "config/pipeline.yaml").model_copy(update={
        "runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive"})
    other = tmp_path / "runs" / "run-other"
    other.mkdir(parents=True)
    (other / "audit.jsonl").write_text("{}\n")
    old = tmp_path / "archive" / "run-old"
    old.mkdir(parents=True)
    b = sandbox.binds_for(cfg, harness_root=sandbox.HARNESS_ROOT, run_id="run-me")
    own = tmp_path / "runs" / "run-me"
    probe = (f"chmod 700 {own} && echo own-ok; "
             f"chmod 000 {other}/audit.jsonl 2>&1 || echo other-refused; "
             f"chmod 000 {old} 2>&1 || echo archive-refused")
    code = sandbox.run_supervised(
        ["sh", "-c", f"({probe}) > {own}/out.txt 2>&1"], b, cwd=own)
    out = (own / "out.txt").read_text()
    assert code == 0, out
    assert "own-ok" in out and "other-refused" in out and "archive-refused" in out, out
    assert "No such file or directory" in out, out
    assert stat.S_IMODE(os.lstat(other / "audit.jsonl").st_mode) != 0
    assert stat.S_IMODE(os.lstat(old).st_mode) != 0


# Checks the run's binds: its own run, claims and archive folders are writable, the
# shared runs and archive roots are not, and those roots are hidden, not read-only.
def test_the_mount_layout_for_a_run(tmp_path):
    from harness.config import load_config

    root = Path(__file__).resolve().parents[2]
    cfg = load_config(root / "config/pipeline.yaml").model_copy(update={
        "runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive"})
    b = sandbox.binds_for(cfg, harness_root=sandbox.HARNESS_ROOT, run_id="run-me")
    rw = {str(p) for p in b.writable}
    assert str(tmp_path / "runs") not in rw and str(tmp_path / "archive") not in rw
    for p in ("runs/run-me", "runs/claims", "archive/run-me"):
        assert str(tmp_path / p) in rw
    # The shared roots are hidden (an empty directory), not mounted read-only.
    assert str(tmp_path / "runs") not in {str(p) for p in b.read_only}
    assert {tmp_path / "runs", tmp_path / "archive"} <= set(b.hidden)



# Checks that a working copy whose .git modes a builder removed is still reused by
# the next run.
def test_a_working_copy_whose_modes_were_taken_is_reused(tmp_path):
    from harness.runtime import repo_copy

    origin = tmp_path / "origin"
    origin.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@t"],
                 ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(origin), *args], check=True)
    (origin / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(origin), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(origin), "commit", "-qm", "c"], check=True)
    first = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-1")
    repo_copy.release(first.path)
    ws = tmp_path / "ws"
    ws.mkdir()
    assert _confined(f"find {first.path}/.git -depth -exec chmod 000 {{}} +", ws).returncode == 0
    again = repo_copy.prepare(origin=origin, copy_root=tmp_path / "copies", run_id="run-2")
    assert again.reused and (again.path / "a.py").read_text() == "x = 1\n"
    repo_copy.release(again.path)


# --- Restoring never leaves its anchor ---

# Provides, per test, a registered root R, a separate folder O holding a 0400
# file, and R/link pointing to O; unregisters R and resets the file afterwards.
# Returns: (R, O, the file in O).
@pytest.fixture
def anchored_world(tmp_path):
    r, o = tmp_path / "R", tmp_path / "O"
    r.mkdir()
    o.mkdir()
    victim = o / "file"
    victim.write_text("dummy\n")
    victim.chmod(0o400)
    (r / "link").symlink_to(o)
    reclaim.register(r)
    yield r, o, victim
    probes.unregister_reclaim(r)
    victim.chmod(0o600)


# Returns the permission bits of `p` without following a final symlink.
def _mode(p: Path) -> int:
    return stat.S_IMODE(os.lstat(p).st_mode)


# Proves restore() of R/link/file (a symlinked parent) restores nothing and leaves
# the file in O at 0400.
def test_the_reviewers_reproduction_restore_through_a_symlinked_parent(anchored_world):
    r, _o, victim = anchored_world
    assert reclaim.restore(r / "link" / "file") == []
    assert _mode(victim) == 0o400


# Proves restore_tree of R/link and of R itself changes nothing in O.
def test_restore_tree_of_a_symlinked_root_changes_nothing_outside(anchored_world):
    r, _o, victim = anchored_world
    reclaim.restore_tree(r / "link")
    reclaim.restore_tree(r)                  # the whole registered tree, link inside
    assert _mode(victim) == 0o400


# Proves restore_tree of a folder outside every registered root does nothing.
def test_restore_tree_outside_every_registered_root_does_nothing(anchored_world):
    _r, o, victim = anchored_world
    assert reclaim.restore_tree(o) == []
    assert _mode(victim) == 0o400


# Proves a symlink deeper in the path (R/a/b to O) is not followed by restore or
# restore_tree.
def test_a_symlink_deeper_in_the_chain_is_not_followed(anchored_world):
    r, o, victim = anchored_world
    (r / "a").mkdir()
    (r / "a" / "b").symlink_to(o)
    assert reclaim.restore(r / "a" / "b" / "file") == []
    reclaim.restore_tree(r / "a")
    assert _mode(victim) == 0o400


# Proves an explicit root= anchor is held to the same rule, and a path outside the
# anchor is not restored.
def test_an_explicit_anchor_is_held_to_the_same_rule(anchored_world, tmp_path):
    r, _o, victim = anchored_world
    reclaim.restore_tree(r / "link", root=r)
    assert reclaim.restore(r / "link" / "file", root=r) == []
    assert reclaim.restore(victim, root=r) == [], "outside the anchor"
    assert _mode(victim) == 0o400


# Proves the check-then-change race is closed: an entry swapped for a link to O
# just before its mode change does not change O.
def test_an_entry_swapped_for_a_link_between_check_and_change_is_refused(
        anchored_world, monkeypatch):
    r, _o, victim = anchored_world
    target = r / "rec"
    target.write_text("x")
    target.chmod(0o000)
    real_chmod = os.chmod

    # Wraps os.chmod to swap "rec" for a link to the file in O, then calls the real
    # chmod.
    def swap_then_chmod(path, mode, *, dir_fd=None, follow_symlinks=True):
        if path == "rec" and dir_fd is not None:
            os.unlink("rec", dir_fd=dir_fd)
            os.symlink(str(victim), "rec", dir_fd=dir_fd)
        return real_chmod(path, mode, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(reclaim.os, "chmod", swap_then_chmod)
    reclaim.restore(target)
    assert _mode(victim) == 0o400


# Proves a folder swapped for a link to O just before it is entered is not entered.
def test_a_directory_swapped_for_a_link_before_it_is_entered_is_not_entered(
        anchored_world, monkeypatch):
    r, o, victim = anchored_world
    (r / "d").mkdir()
    (r / "d" / "file").write_text("x")
    real_descend = reclaim.descend

    # Wraps reclaim.descend to replace "d" with a link to O before descending.
    def swap_then_descend(fd, name, **kw):
        if name == "d":
            os.rename("d", "d.moved", src_dir_fd=fd, dst_dir_fd=fd)
            os.symlink(str(o), "d", dir_fd=fd)
        return real_descend(fd, name, **kw)

    monkeypatch.setattr(reclaim, "descend", swap_then_descend)
    reclaim.restore_tree(r / "d")
    reclaim.restore(r / "d" / "file")
    assert _mode(victim) == 0o400


# Proves that once a folder is entered, restoring works on the folder it opened
# even after it is renamed and its name points to O.
def test_a_directory_held_is_the_one_restored_even_if_renamed(anchored_world, monkeypatch):
    r, o, victim = anchored_world
    d = r / "d"
    d.mkdir()
    inner = d / "inner"
    inner.write_text("x")
    inner.chmod(0o000)
    real_descend = reclaim.descend

    # Wraps reclaim.descend to rename "d" and point its name at O after descending.
    def descend_then_swap(fd, name, **kw):
        got = real_descend(fd, name, **kw)
        if name == "d":
            os.rename("d", "d.moved", src_dir_fd=fd, dst_dir_fd=fd)
            os.symlink(str(o), "d", dir_fd=fd)
        return got

    monkeypatch.setattr(reclaim, "descend", descend_then_swap)
    reclaim.restore_tree(d)
    assert _mode(victim) == 0o400
    assert _mode(r / "d.moved" / "inner") & 0o600 == 0o600
