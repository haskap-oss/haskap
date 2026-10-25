# tests/security/test_foreign_record_paths.py
# Purpose: Checks that records copied from another Haskap installation, which
#   name that installation's places by absolute path, are never followed there
#   (harness.runtime.own_data).
# Used by: pytest (scripts/run_tests.py collects it).
#
# run_start.ticket_path and the working_copy records of a copied run name the
# other installation's ticket file and working copy; a reader that followed
# them would read that ticket and run git in that working copy. Here the
# "other installation" is a synthetic checkout's haskap-data under the test's
# own directory, and an audit hook records every file opened, folder listed and
# process started there: none may be.

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import own_data
from harness.runtime.legacy_names import LEGACY

_WATCH: list[str] = []
_SEEN: list[str] = []


# Audit hook: while _WATCH is set, records open, listdir, scandir and process
# events whose arguments mention a watched path into _SEEN.
def _hook(event: str, args) -> None:
    if not _WATCH or event not in ("open", "os.listdir", "os.scandir", "subprocess.Popen", "os.exec"):
        return
    text = repr(args)
    if any(w in text for w in _WATCH):
        _SEEN.append(f"{event} {text[:200]}")


sys.addaudithook(_hook)


# Provides start(root), which begins watching `root` and returns the list of
# events seen there; stops watching afterwards. Function scope.
@pytest.fixture
def watched():
    # Watches `root` from now on and returns the shared list of events seen there.
    def start(root: Path):
        _WATCH[:] = [str(root)]
        _SEEN.clear()
        return _SEEN
    yield start
    _WATCH.clear()
    _SEEN.clear()


# Runs git in `cwd` and returns its stripped stdout; raises CalledProcessError
# on failure.
def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


# Creates another installation's data under tmp_path: a ticket and a working
# copy with a candidate branch and a copy id; returns their paths and the base
# and head commits.
def _other_installation(tmp_path: Path) -> dict:
    data = tmp_path / "livetest" / "checkout" / "haskap-data"
    ticket = data / "tickets" / "0044-T-1.md"
    ticket.parent.mkdir(parents=True)
    ticket.write_text("# T-1: the live task\n")
    copy = data / "copies" / "notes-webapp-0142d85a5a"
    copy.mkdir(parents=True)
    _git(copy, "init", "-q", "-b", "main")
    (copy / "a.txt").write_text("a\n")
    _git(copy, "add", "-A")
    _git(copy, "commit", "-q", "-m", "base")
    base = _git(copy, "rev-parse", "HEAD")
    _git(copy, "checkout", "-q", "-b", "harness/run-x-r4/26064c3a95")
    (copy / "a.txt").write_text("b\n")
    _git(copy, "commit", "-qam", "candidate")
    head = _git(copy, "rev-parse", "HEAD")
    (copy / ".git" / "haskap-copy-id").write_text("0" * 32 + "\n")
    return {"data": data, "ticket": ticket, "copy": copy, "base": base, "head": head}


# Writes a run's records into `where` naming the other installation's ticket,
# working copy and candidate, as a copied run would; returns the run folder.
def _copied_run(where: Path, other: dict) -> Path:
    from harness.record import events
    from tests.support import audit_fixture as af

    run = af.write(where / "run-ffd48107b0fa",
                   af.run_start(ticket_path=str(other["ticket"]), ticket_sha256="x", objective=""),
                   events.WorkingCopy(path=str(other["copy"]), origin=str(other["data"] / "projects" / "p"),
                                      base_sha=other["base"], reused=False))
    (run / "working-state").mkdir(parents=True)
    index = [{"kind": "copy", "path": str(other["copy"]), "origin": str(other["data"] / "projects" / "p"),
              "base": other["base"], "copy_id": "0" * 32, "empty_base": False},
             {"kind": "candidate", "branch": "harness/run-x-r4/26064c3a95", "commit": other["head"],
              "base": other["base"], "candidate_id": "candidate-a-b4", "round": 4}]
    (run / "working-state" / "index.jsonl").write_text("".join(json.dumps(r) + "\n" for r in index))
    return run


# Boundary: the resume preview's ticket. recorded_file rejects the other
# installation's ticket path, the preview returns a refusal naming that data
# root, and nothing there is opened.
def test_the_ticket_of_another_installation_is_not_read(tmp_path, watched):
    from harness.paths import recorded_file
    from harness.record import resume_preview

    other = _other_installation(tmp_path)
    run = _copied_run(tmp_path / "copy" / "runs", other)
    seen = watched(other["data"])
    start = json.loads((run / "audit.jsonl").read_text().splitlines()[0])
    assert recorded_file(start["ticket_path"]) == ""
    got = resume_preview._ticket(start)
    assert got.get("refusal") and "another Haskap installation's data" in got["refusal"], got
    assert str(other["data"]) in got["refusal"]
    assert seen == []


# Boundary: workcopy_state. The other installation's working copy is reported
# missing with the reason, restoring it is refused, and no git, listing or open
# happens there.
def test_the_working_copy_of_another_installation_is_not_verified_there(tmp_path, watched):
    from harness.runtime import workcopy_state

    other = _other_installation(tmp_path)
    run = _copied_run(tmp_path / "copy" / "runs", other)
    seen = watched(other["data"])
    st = workcopy_state.status(run)
    assert st["state"] == "missing", st
    assert "another Haskap installation's data" in st["reason"]
    assert st["recorded_path"] == str(other["copy"])
    assert "another Haskap installation's data" in workcopy_state.restorable(run)
    assert seen == [], seen        # no git, no listing, no open in the live copy


# Boundary: the run page and the checks. The run has no origin and is record
# only, the execution evidence lists no git repositories, starting again is
# refused, and nothing there is touched.
def test_the_run_page_and_the_checks_do_not_follow_it_either(tmp_path, watched):
    from harness.decide import execution_evidence
    from harness.runtime import newer_base
    from harness.ui import reader

    other = _other_installation(tmp_path)
    run = _copied_run(tmp_path / "copy" / "runs", other)
    seen = watched(other["data"])
    assert reader.origin_of(run) == ""
    assert reader.is_record_only(run) is True
    audit = [json.loads(line) for line in (run / "audit.jsonl").read_text().splitlines()]
    assert execution_evidence._git_repos(audit, None) == []
    assert "another Haskap installation's data" in newer_base.start_again_refusal(run, audit)
    assert seen == [], seen


# A ticket in this installation's own root (even one named haskap-data), a
# ticket the person named outside any Haskap folder, and a copy in the active
# XDG data root are all accepted as this installation's.
def test_this_installations_own_places_and_the_persons_files_are_followed(tmp_path, monkeypatch):
    from harness.paths import recorded_file

    own = tmp_path / "mine" / "haskap-data"
    monkeypatch.setenv("HASKAP_HOME", str(own))
    monkeypatch.delenv("HASKAP_LAYOUT", raising=False)
    ticket = own / "tickets" / "0001-T-1.md"
    ticket.parent.mkdir(parents=True)
    ticket.write_text("# T-1\n")
    assert recorded_file(str(ticket)) == str(ticket)
    assert own_data.refusal(ticket) == ""
    person = tmp_path / "projects" / "app" / "TICKET.md"
    person.parent.mkdir(parents=True)
    person.write_text("# T-2\n")
    assert recorded_file(str(person)) == str(person)
    # And a copy in the active XDG layout's data root is its own too.
    monkeypatch.setenv("HASKAP_LAYOUT", "xdg")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    copy = tmp_path / "xdg" / "haskap" / "copies" / "x"
    copy.mkdir(parents=True)
    assert own_data.refusal(copy) == ""


# Paths under another checkout's haskap-data, another XDG data root and the
# legacy configuration folder are recognised as other installations.
@pytest.mark.parametrize("make", [
    lambda t: t / "elsewhere" / "haskap-data" / "tickets" / "a.md",
    lambda t: t / "home" / ".local" / "share" / "haskap" / "tickets" / "a.md",
    lambda t: t / "home" / ".config" / LEGACY / "x.json",
])
def test_other_installations_are_recognised(tmp_path, make):
    path = make(tmp_path)
    assert own_data.other_installation(path), path


# A custom root is recognised as another installation by its .haskap-root.json
# marker, and a folder without one is not.
def test_a_custom_root_is_recognised_by_its_marker(tmp_path):
    root = tmp_path / "their-haskap"
    root.mkdir()
    (root / ".haskap-root.json").write_text("{}")
    assert own_data.other_installation(root / "runs" / "run-1" / "x") == str(root)
    assert own_data.other_installation(tmp_path / "no-marker" / "x") == ""


# A symlink from this installation's folder into another installation's data
# is judged by where it resolves, so it belongs to the other installation.
def test_a_link_from_our_folder_into_theirs_is_theirs(tmp_path, monkeypatch):
    own = tmp_path / "mine"
    monkeypatch.setenv("HASKAP_LAYOUT", "xdg")
    monkeypatch.setenv("XDG_DATA_HOME", str(own))
    theirs = tmp_path / "real" / "haskap-data" / "config"
    theirs.mkdir(parents=True)
    (own / "haskap").mkdir(parents=True)
    (own / "haskap" / "subscriptions").symlink_to(theirs)
    assert own_data.other_installation(own / "haskap" / "subscriptions" / "openai.json") \
        == str(tmp_path / "real" / "haskap-data")


# Boundary: `harness resume`. A copied run naming another installation's
# ticket is refused with exit 2 and "is not resumed here", cmd_run is never
# started, and nothing there is touched.
def test_harness_resume_refuses_a_copied_run_naming_another_installations_ticket(
        tmp_path, monkeypatch, capsys, watched):
    from harness import cli
    from harness.config import load_config
    from tests.support import audit_fixture as af

    other = _other_installation(tmp_path)
    run = af.write(tmp_path / "runs" / "run-copied", af.run_start(ticket_path=str(other["ticket"]),
                                                                   ticket_sha256="x"),
                   af.outcome("interrupted"))
    (run / "conversations").mkdir()
    root = Path(__file__).resolve().parents[2]
    config = load_config(root / "config/pipeline.yaml").model_copy(update={"runs_root": tmp_path / "runs"})
    started = []
    monkeypatch.setattr(cli, "_config_for", lambda _args: config)
    monkeypatch.setattr(cli, "cmd_run", lambda args: started.append(args) or 0)
    monkeypatch.setattr(cli, "SANDBOXED_COMMANDS", frozenset())
    seen = watched(other["data"])
    assert cli.main(["resume", "run-copied"]) == 2
    assert started == []
    err = capsys.readouterr().err
    assert "is not resumed here" in err and "another Haskap installation's data" in err
    assert seen == []


# Boundary: the run page view. It names no working copy or origin in another
# installation, and nothing there is touched.
def test_the_run_page_names_no_working_copy_in_another_installation(tmp_path, watched):
    from harness.ui import reader

    other = _other_installation(tmp_path)
    run = _copied_run(tmp_path / "copy" / "runs", other)
    seen = watched(other["data"])
    view = reader.build_view(run)
    assert view.working_copy["path"] == "" and view.working_copy["origin"] == ""
    assert seen == []
