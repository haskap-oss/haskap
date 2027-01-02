# tests/entries/test_kept_later.py
# Purpose: What a run of an agent left when Haskap itself was killed is kept as the entry's next run begins
#   (harness.entries.kept_later): that one goes on with its chat, and the person is told; once, and for the entry's own
#   runs alone.
# Used by: pytest (scripts/run_tests.py collects it). pi's own program answers from a stand-in model.

from __future__ import annotations

import dataclasses
import json
import os
import signal
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import install, kept_later, key_files, left_over, registry
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from tests.entries import test_kept_at_stop as agents
from tests.support import agent_runs

# A run of an agent in a process of its own, which is killed as the model is asked the second time.
KILLED = """
import os, shutil, signal, sys, tempfile
from pathlib import Path
import pytest
from harness.entries import homes
from tests.entries import test_kept_at_stop as t
from tests.support import agent_runs
made, real = [], tempfile.mkdtemp
tempfile.mkdtemp = lambda *a, **k: (made.append(real(*a, **k)), made[-1])[1]
agent_runs.homes_in(Path(sys.argv[1]), pytest.MonkeyPatch())
class Stand(t._Stand):
    def step(self, body):
        if self.n == 1:
            for d in made:
                shutil.rmtree(d, ignore_errors=True)
            os.kill(os.getpid(), signal.SIGKILL)
        return super().step(body)
entry = sys.argv[3]
via, _last, _named, plain, step = t.AGENTS[entry]
t._run(entry, Path(sys.argv[2]), "WORDS-B\\n", Stand([step("B")], plain=plain), via)
"""


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    for one in left_over.gone(kept_later.KIND):
        one.done()


def _notes() -> list[dict]:
    return [n.what for n in left_over.gone(kept_later.KIND)]


@pytest.mark.skipif(sys.platform == "win32", reason="it is killed by a signal")
@pytest.mark.parametrize("entry", [*agents.AGENTS])
def test_the_next_run_goes_on_with_one_whose_haskap_was_killed(tmp_path, entry):
    if install.installed(registry.get(entry)) is None:
        pytest.skip(f"{entry} is not installed here")
    via, last, named, plain, step = agents.AGENTS[entry]
    agents._run(entry, tmp_path / "a", "WORDS-A\n", agents._Stand([step("A")], plain=plain), via)
    assert _notes() == []
    top = Path(__file__).parents[2]
    p = subprocess.run([sys.executable, "-c", KILLED, str(tmp_path / "homes"), str(tmp_path / "b"), entry], cwd=top, check=False,
                       env={**os.environ, "PYTHONPATH": str(top)}, capture_output=True, text=True, timeout=100)
    assert p.returncode == -signal.SIGKILL, p
    (what,) = _notes()
    assert what["entry"] == entry and "token" not in json.dumps(what)
    third = agents._Stand(plain=plain)
    out = agents._run(entry, tmp_path / "c", f"{last}\nWORDS-C\n", third, via)
    said = json.dumps(third.seen)
    assert "WORDS-B" in said and "ANSWER-B" in said and "WORDS-A" not in said, out
    assert "was cut off when Haskap ended" in out.detail and out.detail.count(f"`{named}") == 2, out.detail
    assert _notes() == []


# Returns: (a run of ``entry``, as its adapter is told of it, in ``tmp``).
def _ctx(entry, tmp: Path, **more) -> RunContext:
    for name in ("scratch", "ws", "out"):
        (tmp / name).mkdir(parents=True, exist_ok=True)
    return RunContext(entry=entry, entry_point=entry.manifest.entry_points[0], install_dir=tmp, workspace=tmp / "ws",
                      outputs_dir=tmp / "out", scratch=tmp / "scratch", inputs={"task": tmp / "task.md"}, connection="api_key",
                      model="openai/x", proxy_port=1, proxy_token="SECRET-GRANT", project="one", project_before=("zero",),
                      capabilities=frozenset({"read"}), **more)


def test_each_is_kept_once_with_what_its_adapter_was_told(tmp_path):
    from dataclasses import fields

    entry, seen = registry.get("pi"), []
    runner = SimpleNamespace(keep=lambda _ctx: "")
    ctx = _ctx(entry, tmp_path / "a")
    kept_later.begins(ctx, runner)

    def keep(_runner, got):
        seen.append(got)
        return "It is KEPT.", False

    def over(_runner, got, wait):
        seen.append((got.scratch, wait))

    # (Its own process goes on: nothing is done about it.)
    assert kept_later.before(entry, runner, keep, over) == [] == seen
    kept_later._HELD.pop(os.path.realpath(ctx.scratch)).kept()
    assert "SECRET-GRANT" not in "".join(p.read_text() for p in left_over.folder(kept_later.KIND).iterdir())
    assert kept_later.before(registry.get("aider"), runner, keep, over) == []
    assert kept_later.before(entry, SimpleNamespace(), keep, over) == []
    (told,) = kept_later.before(entry, runner, keep, over)
    assert told.startswith("A run of ") and told.endswith("was cut off when Haskap ended. It is KEPT.")
    assert seen[1] == (ctx.scratch, True)
    for f in fields(RunContext):
        want = {"proxy_port": 0, "proxy_token": ""}.get(f.name, getattr(ctx, f.name))
        assert getattr(seen[0], f.name) == want, f.name
    assert kept_later.before(entry, runner, keep, over) == [] and _notes() == []


# Nobody looked at what its program left: no link of it leads what is kept to a file outside of the run, and a pipe holds
#   nothing up.
@pytest.mark.skipif(sys.platform == "win32", reason="it makes links and pipes")
def test_what_its_program_left_leads_nowhere(tmp_path):
    entry = registry.get("pi")
    (tmp_path / "theirs").write_text("THE PERSON'S", encoding="utf-8")

    def keep(ctx) -> str:
        return ", ".join((ctx.scratch / n).read_text(encoding="utf-8") if (ctx.scratch / n).exists() else "none"
                         for n in ("link", "pipe", "chat"))

    runner, ctx = SimpleNamespace(keep=keep), _ctx(entry, tmp_path / "a")
    kept_later.begins(ctx, runner)
    (ctx.scratch / "link").symlink_to(tmp_path / "theirs")
    os.mkfifo(ctx.scratch / "pipe")
    (ctx.scratch / "chat").write_text("its chat", encoding="utf-8")
    kept_later._HELD.pop(os.path.realpath(ctx.scratch)).kept()
    (told,) = kept_later.before(entry, runner, entry_run._kept_for_next, entry_run._runner_ended)
    assert told.endswith("none, none, its chat")


# The person deleted all that an agent keeps after Haskap was killed in a run of it: the chat of that run does not come back.
#   One of a run that began later is kept as ever.
def test_what_was_deleted_since_stays_deleted(tmp_path, monkeypatch):
    from adapters.aider_adapter import own_runs, runner
    from harness.entries import homes, setup

    entry, home = registry.get("aider"), homes.home("aider")
    monkeypatch.setattr(setup, "home_path", lambda _e: home)
    for name, kept in (("before", []), ("after", ["after's chat"])):
        ctx = dataclasses.replace(_ctx(entry, tmp_path / name), capabilities=None)
        (ctx.outputs_dir / runner.HISTORY).write_text(f"{name}'s chat", encoding="utf-8")
        (ctx.scratch / own_runs.RECORD).write_text(json.dumps({"session": str(uuid.uuid4()), "was": ""}), encoding="utf-8")
        kept_later.begins(ctx, runner.RUNNER)
        kept_later._HELD.pop(os.path.realpath(ctx.scratch)).kept()                  # (Killed.)
        if name == "before":
            home.mkdir(parents=True, exist_ok=True)
            assert setup.delete_home(entry)
        told = kept_later.before(entry, runner.RUNNER, entry_run._kept_for_next, entry_run._runner_ended)
        assert [p.read_text(encoding="utf-8") for p in home.rglob("*.md")] == kept and len(told) == len(kept) and _notes() == []


# A step that goes on has the folders it had: what clears up after the run that was cut off leaves the new one's key files
#   noted, for whoever comes after it if Haskap is killed again.
def test_one_that_goes_on_in_its_folders_still_has_its_key_files_noted(tmp_path, monkeypatch):
    entry, real, noted = registry.get("pi"), entry_run.run_entry, []
    runner = entry_run.load_runner(entry)
    monkeypatch.setattr(runner, "key_files", ("key",), raising=False)
    monkeypatch.setattr(runner, "keep", lambda _ctx: "KEPT", raising=False)

    def prepare(ctx):
        noted.extend(key_files._HELD)
        raise ValueError("no more")

    def again(*a, **k):
        k["scratch"].mkdir(parents=True)
        ctx = _ctx(entry, tmp_path / "x")
        kept_later.begins(dataclasses.replace(ctx, scratch=k["scratch"]), runner)
        kept_later._HELD.pop(os.path.realpath(k["scratch"])).kept()
        return real(*a, **k)

    monkeypatch.setattr(runner, "prepare", prepare)
    monkeypatch.setattr(entry_run, "load_runner", lambda _e: runner)
    monkeypatch.setattr(entry_run, "run_entry", again)
    with pytest.raises(entry_run.EntryRefused):
        agents._run("pi", tmp_path / "a", "Go\n", agents._Stand(), agent_runs.ANTHROPIC)
    assert noted == [os.path.realpath(agent_runs.scratch_in(tmp_path / "a"))] and _notes() == [] and not key_files._HELD


# One whose folder is gone, or of an entry point that is no more, or that cannot be kept, is not asked about again.
def test_what_cannot_be_kept_is_told_or_dropped(tmp_path):
    entry, runner = registry.get("pi"), SimpleNamespace(keep=lambda _ctx: "")
    ctx = _ctx(entry, tmp_path / "a")
    for change in ({"scratch": str(tmp_path / "gone")}, {"point": "none"}, {"inputs": 3}):
        kept_later.begins(ctx, runner)
        one = kept_later._HELD.pop(os.path.realpath(ctx.scratch))
        one.done()
        left_over.note(kept_later.KIND, {**one.what, **change}).kept()
        assert kept_later.before(entry, runner, None, None) == [] and _notes() == []

    def no_room(_runner, _ctx):
        raise OSError("no room")

    kept_later.begins(ctx, runner)
    kept_later._HELD.pop(os.path.realpath(ctx.scratch)).kept()
    (told,) = kept_later.before(entry, runner, no_room, lambda *_a, **_k: None)
    assert "may not be kept: no room" in told and _notes() == []


# A run on a machine has nothing of its own here to keep, and an adapter that keeps nothing notes nothing.
def test_which_runs_are_noted(tmp_path):
    entry = registry.get("pi")
    kept_later.begins(_ctx(entry, tmp_path / "a", compute="machine"), SimpleNamespace(keep=lambda _ctx: ""))
    kept_later.begins(_ctx(entry, tmp_path / "b"), SimpleNamespace())
    assert not kept_later._HELD and _notes() == []
