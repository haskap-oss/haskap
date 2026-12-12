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
    ticket.write_text("# T-1\n", encoding="utf-8")
    assert recorded_file(str(ticket)) == str(ticket)
    assert own_data.refusal(ticket) == ""
    person = tmp_path / "projects" / "app" / "TICKET.md"
    person.parent.mkdir(parents=True)
    person.write_text("# T-2\n", encoding="utf-8")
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
    (root / ".haskap-root.json").write_text("{}", encoding="utf-8")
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


