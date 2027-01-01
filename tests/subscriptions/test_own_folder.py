# tests/subscriptions/test_own_folder.py
# Purpose: Checks that what Haskap makes in the folder a plan's own program keeps, before each start of it, never goes
#   through a link that the program left there: nothing of the person's in another place is written, emptied, deleted or
#   given other permissions, the folder is made right again, and a second start changes nothing.
# Used by: pytest.

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

import pytest

from harness.subscription import (
    antigravity_cli,
    codex_runtime,
    copilot_cli,
    kimi_server,
    own_folder,
)


# The person's folder, with what they have there.
@pytest.fixture
def theirs(tmp_path):
    at = tmp_path / "theirs"
    for rel in ("settings.json", "config.toml", "mcp.json", "note.txt", "skills/mine.md", "agents/mine.md"):
        (at / rel).parent.mkdir(parents=True, exist_ok=True)
        (at / rel).write_text("x = 1\n")
    at.chmod(0o755)
    return at


def _all(at: Path) -> dict:
    return {p.relative_to(at).as_posix(): (os.lstat(p).st_mode, p.read_text() if p.is_file() else "")
            for p in [at, *at.rglob("*")]}


def _codex(home: Path) -> None:
    server = codex_runtime.AppServer(token="", base_url="http://127.0.0.1:9", home=home,
                                     workdir=codex_runtime.fresh_workdir(home), tools_socket=home / "t.sock")
    with pytest.MonkeyPatch.context() as m, contextlib.suppress(codex_runtime.RuntimeUnavailable):
        m.setattr(codex_runtime, "model_catalog", lambda *_a, **_k: home / "none")
        m.setattr(codex_runtime, "binary", lambda: (_ for _ in ()).throw(codex_runtime.RuntimeUnavailable("none here")))
        server.start()


# {program: (how Haskap makes its folder ready, the folder in it with its settings, its folders, its files)}
MADE = {
    "copilot": (copilot_cli, "copilot_home", lambda home: copilot_cli.prepare_home(),
                ("config", "work", "config/agents", "home", "cache"), ("config/settings.json", "config/.settings.json.tmp")),
    "antigravity": (antigravity_cli, "antigravity_home", lambda home: antigravity_cli.prepare_home(),
                    ("home", "home/.gemini", "home/.gemini/antigravity-cli", "work", "home/.gemini/config", "home/.agents"),
                    ("home/.gemini/antigravity-cli/settings.json", "home/.gemini/antigravity-cli/.settings.json.tmp")),
    "kimi": (kimi_server, "kimi_code_home", lambda home: kimi_server.prepare_home(),
             ("cli", "home", "work", "cli/skills", "search-gate"),
             ("cli/config.toml", "cli/config.tmp", kimi_server.GATE_HOOK.name)),
    "codex": (codex_runtime, "", _codex, ("work", "skills"), ("config.toml", "mcp_bridge.py")),
}


@pytest.mark.parametrize("program", MADE)
def test_nothing_goes_through_a_link_the_program_left(program, theirs, tmp_path, monkeypatch):
    module, where, make, folders, files = MADE[program]
    home = tmp_path / "its"
    if where:
        monkeypatch.setattr(module, where, lambda: home)
    make(home)
    fresh, mine = _all(home), _all(theirs)
    for rel in (*folders, *files):
        at = home / rel
        if not at.parent.is_dir():
            continue
        if at.is_dir():
            own_folder.without(home, [rel])
        at.unlink(missing_ok=True)
        at.symlink_to(theirs if rel in folders else theirs / "note.txt")
        make(home)
        assert _all(theirs) == mine, rel
        left = {p for p in home.rglob("*") if p.is_symlink()}
        assert left <= {home / f for f in files if f.endswith("tmp")} | {home / "home/.gemini/config"}, (rel, left)
        if at in left:
            at.unlink()
        now = _all(home)
        assert {k: v for k, v in now.items() if not k.startswith("work/")} == {
            k: v for k, v in fresh.items() if not k.startswith("work/")}, rel


def test_what_is_there_already_stays_as_it_is_and_a_log_goes_on(tmp_path):
    at = own_folder.put(tmp_path, "a/b.json", json.dumps({"a": 1}), mode=0o600)
    was = at.stat()
    assert own_folder.put(tmp_path, "a/b.json", json.dumps({"a": 1})) == at and at.stat().st_ino == was.st_ino
    other = tmp_path / "other"
    other.write_text("theirs")
    (tmp_path / "x.log").symlink_to(other)
    for line in (b"one", b"two"):
        with own_folder.log(tmp_path, "x.log") as fh:
            fh.write(line)
    assert (tmp_path / "x.log").read_bytes() == b"onetwo" and other.read_text() == "theirs"
    assert own_folder.text(tmp_path, "x.log") == "onetwo" and own_folder.text(tmp_path, "none") == ""


# A file or a pipe where a folder of Haskap's belongs: it goes, and the program starts again.
def test_a_log_that_is_another_name_of_a_file_is_not_written(tmp_path):
    root, theirs = tmp_path / "own", tmp_path / "theirs"
    root.mkdir()
    theirs.write_text("mine\n", encoding="utf-8")
    os.link(theirs, root / "run.log")
    with own_folder.log(root, "run.log") as fh:
        fh.write(b"Haskap's\n")
    assert theirs.read_text(encoding="utf-8") == "mine\n"
    assert (root / "run.log").read_bytes() == b"Haskap's\n"


def test_a_file_in_the_place_of_a_folder_does_not_keep_the_program_from_starting(tmp_path):
    root = tmp_path / "program"
    root.mkdir()
    (root / "work").write_text("x")
    (os.mkfifo if hasattr(os, "mkfifo") else Path.touch)(root / "home")
    own_folder.made(root, ["work/one", "home"])
    assert (root / "work" / "one").is_dir() and (root / "home").is_dir()
