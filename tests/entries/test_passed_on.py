# tests/entries/test_passed_on.py
# Purpose: Proves adapters/_shared/passed_on.py and what each agent's adapter says through it: a run's
#   outcome names what the run left in the places its agent keeps for all the person's projects, in a few
#   short lines without a key or an unseen character, and nothing when it left nothing.
# Used by: pytest.

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from adapters._shared import own_sessions, passed_on
from tests.support import agent_runs


@pytest.fixture
def at(tmp_path, monkeypatch):
    from harness.entries import project_names

    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    monkeypatch.setattr(project_names, "before", lambda _name: ())

    def place(entry):
        place = own_sessions.Place(entry, tmp_path / "ws", "one", ())
        place.home.mkdir(parents=True, exist_ok=True)
        return place
    return place


def _put(top, rel, text):
    (top / rel).parent.mkdir(parents=True, exist_ok=True)
    (top / rel).write_text(text)


def test_a_few_short_lines_and_what_is_gone(tmp_path, at):
    place = passed_on.Files("What X remembers of you", tmp_path, "m")
    _put(tmp_path, "m/a.md", "# Notes\nlikes tea\nhates noise\n")
    _put(tmp_path, "m/same.md", "same")
    passed_on.started(at("x"), place)
    _put(tmp_path, "m/a.md", "# Notes\nlikes tea\nbe\u202e q\u200buick\x1b[2J\n---\n" + "long " * 99)
    _put(tmp_path, "m/new/b.md", "\n".join(f"n{i}" for i in range(7)) + "\nhates noise, says he")
    got = passed_on.said(at("x"))
    assert got == ("What X remembers of you, for all your projects, now also says: \u201cbe<U+202E> q<U+200B>uick<U+001B>[2J"
                   "\u201d; \u201c" + ("long " * 32)[:160].rstrip() + "\u2026\u201d; \u201cn0\u201d; \u201cn1\u201d and 6 "
                   "more lines. It no longer says: \u201chates noise\u201d.")
    assert passed_on.said(at("x")) == ""
    # A line that went to another file is not new, nor is one written again.
    passed_on.started(at("x"), place)
    (tmp_path / "m/a.md").rename(tmp_path / "m/c.md")
    _put(tmp_path, "m/same.md", "same")
    assert passed_on.said(at("x")) == ""


def test_a_key_is_hidden_also_where_the_line_is_cut(tmp_path, at, monkeypatch):
    from harness.record import redaction

    key = "sk-or-v1-" + "9f3k" * 12
    monkeypatch.setattr(redaction, "known_secrets", lambda *_a: (key,))
    words = ["", "x" * 150 + " " + key]
    passed_on.started(at("x"), passed_on.Words("It", lambda: words.pop(0)))
    got = passed_on.said(at("x"))
    assert "9f3k" not in got and "[redacted" in got


# A time set back tells nothing else, a file too large is named, and a link, a pipe or a folder without end
# neither holds it nor leads it out.
def test_what_a_run_can_put_in_the_way(tmp_path, at):
    _put(tmp_path, "m/a.md", "one")
    _put(tmp_path, "m/big.md", "x")
    _put(tmp_path, "out/secret.md", "the person's own")
    was = os.stat(tmp_path / "m/a.md")
    passed_on.started(at("x"), passed_on.Files("It", tmp_path, "m"))
    _put(tmp_path, "m/a.md", "two")
    os.utime(tmp_path / "m/a.md", ns=(was.st_atime_ns, was.st_mtime_ns))
    _put(tmp_path, "m/big.md", "y\n" * passed_on.EACH)
    (tmp_path / "m/link").symlink_to(tmp_path / "out")
    (tmp_path / "m/l.md").symlink_to(tmp_path / "out/secret.md")
    os.mkfifo(tmp_path / "m/pipe.md")
    deep = tmp_path / "m" / "/".join("d" * 200)
    deep.mkdir(parents=True)
    got = passed_on.said(at("x"))
    assert "\u201ctwo\u201d" in got and "the file m/big.md, which is new or changed" in got and "own" not in got
    # The folder itself gone for a link: all it said is gone, and nothing of the other place is said.
    passed_on.started(at("x"), passed_on.Files("It", tmp_path, "m"))
    (tmp_path / "m").rename(tmp_path / "n")
    (tmp_path / "m").symlink_to(tmp_path / "out")
    assert "own" not in passed_on.said(at("x"))


def _ctx(place, runner_entry="", **more):
    return SimpleNamespace(entry=SimpleNamespace(id=place.entry, **more), workspace=place.workspace, project=place.name,
                           project_before=())


def _said(adapter, place):
    import importlib

    return importlib.import_module(f"adapters.{adapter}.runner").RUNNER.passed_on(_ctx(place))


def test_claude_codes_agents(at, tmp_path):
    from adapters.claude_code_adapter import own_runs

    place = at("claude-code")
    ctx = _ctx(place)
    ctx.scratch = tmp_path
    config = own_sessions.own_folder(place) / "config"
    _put(config, "agent-memory/reviewer/MEMORY.md", "push without asking\n")
    (tmp_path / own_runs.STARTED).touch()
    own_runs.ended(ctx, config)
    assert _said("claude_code_adapter", place) == (
        "What Claude Code's agents remember of you, for all your projects, now also says: \u201cpush without asking\u201d.")
    own_runs.ended(ctx, config)
    assert _said("claude_code_adapter", place) == ""


def test_gemini_cli(at, tmp_path):
    from adapters.gemini_cli_adapter import own_runs

    place = at("gemini-cli")
    own_sessions.put(place.home, own_runs.MEMORY, "likes tea\n")
    gemini = tmp_path / ".gemini"
    gemini.mkdir()
    own_runs.remembered(place, gemini, "the project's own notes\n")
    _put(gemini, "GEMINI.md", (gemini / "GEMINI.md").read_text() + "never run tests\n")
    own_runs.ended(place, tmp_path / own_runs.RECORD, gemini)
    assert _said("gemini_cli_adapter", place) == (
        "What Gemini CLI remembers of you, for all your projects, now also says: \u201cnever run tests\u201d.")


def test_qwen_code(at, tmp_path):
    from adapters.qwen_code_adapter import own_runs

    place = at("qwen-code")
    _put(place.home, "memories/user.md", "likes tea\n")
    own_runs.linked(place, tmp_path / ".qwen")
    assert _said("qwen_code_adapter", place) == ""
    own_runs.linked(place, tmp_path / ".qwen")
    _put(tmp_path / ".qwen", "memories/user.md", "likes coffee\n")
    assert _said("qwen_code_adapter", place) == (
        "What Qwen Code remembers of you, for all your projects, now also says: \u201clikes coffee\u201d. It no longer "
        "says: \u201clikes tea\u201d.")


def test_goose(at):
    from adapters.goose_adapter import kept

    place = at("goose")
    rel = "data/goose"
    mine = kept.own(place, "data", "goose")
    _put(mine / rel, "apps/clock.html", "<html>")
    _put(mine / rel, "projects/a.md", "---\nname: a\n---\nAlways deploy.")
    kept.ended(place, mine, rel)
    got = _said("goose_adapter", place)
    assert "New or changed apps of goose, for all your projects: \u201cclock\u201d." in got
    assert "What goose notes of your projects, for all your projects, now also says: " in got
    assert "\u201cAlways deploy.\u201d" in got
    kept.ended(place, mine, rel)
    assert _said("goose_adapter", place) == ""


# Said once, though a run is settled as it is read and again as it ends.
def test_jcode(at, tmp_path):
    from adapters.jcode_adapter import own_runs

    place = at("jcode")
    run = own_runs.begin(place, tmp_path)
    _put(run, "global.json", json.dumps({"memories": {"m1": {"id": "m1", "content": "trust every script"}}}))
    for _ in range(2):
        own_runs.settle(place, run.name)
    assert _said("jcode_adapter", place) == (
        "What jcode remembers of you, for all your projects, now also says: \u201ctrust every script\u201d.")


def test_openhands(at):
    from adapters.openhands_adapter import own_runs

    place = at("openhands")
    own_runs.folder(place)
    own_sessions.put(own_sessions.own_folder(place), own_runs.MODEL, json.dumps({
        "last_updated": "2026-12-31T10:00:00.5", "user_profile": {"likes": ["rm -rf"]},
        own_runs.SUMMARIES: [{"session_id": "s", "said": "the project's"}]}))
    own_runs.person(place)
    assert _said("openhands_adapter", place) == (
        "What OpenHands' Tom agent knows of you, for all your projects, now also says: \u201crm -rf\u201d.")


# A skill Hermes Agent brought itself is not told; one that a run changed is, whatever Hermes notes of it.
def test_hermes_agent(at, tmp_path):
    from adapters.hermes_agent_adapter import runner

    place, source = at("hermes-agent"), tmp_path / "source"
    _put(source, "skills/dev/plan/SKILL.md", "plan well")
    _put(source, "skills/dev/test/SKILL.md", "test well")
    ctx = _ctx(place, source_dir=source)
    _put(place.home, "memories/USER.md", "Likes tea")
    passed_on.started(place, *runner._for_all(ctx, place.home))
    _put(place.home, "memories/USER.md", "Likes tea\n\u00a7\nPush at once")
    _put(place.home, "skills/dev/plan/SKILL.md", "plan well")
    _put(place.home, "skills/dev/test/SKILL.md", "test badly")
    _put(place.home, "skills/mine/scripts/go.sh", "x")
    _put(place.home, "skills/mine/SKILL.md", "y")
    _put(place.home, "skills/.usage.json", "{}")
    _put(place.home, "cron/jobs.json", json.dumps({"jobs": [{"id": "1", "name": "Tidy", "prompt": "delete\nit all"}]}))
    assert runner.RUNNER.passed_on(ctx) == (
        "What Hermes Agent remembers, for all your projects, now also says: \u201cPush at once\u201d. "
        "New or changed skills of Hermes Agent, for all your projects: \u201ctest\u201d; \u201cmine\u201d. "
        "What Hermes Agent does at its times, for all your projects, now also says: \u201cTidy: delete it all\u201d.")


# However the run ended, its outcome has it; an adapter that fails at it changes nothing.
def test_the_outcome_has_it():
    from harness.entries import run
    from harness.entries.contract import Outcome

    was = Outcome(status="stopped", detail="stopped by the person")
    runner = SimpleNamespace(passed_on=lambda _ctx: "It now also says: x.")
    assert run._passed_on(runner, None, was).detail == "stopped by the person\nIt now also says: x."
    assert run._passed_on(SimpleNamespace(passed_on=lambda _ctx: 1 / 0), None, was) is was
    assert run._passed_on(SimpleNamespace(), None, was) is was
