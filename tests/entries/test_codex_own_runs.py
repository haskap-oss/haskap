# tests/entries/test_codex_own_runs.py
# Purpose: What Codex's own runs decide before Codex starts (adapters/codex_adapter/own_runs.py):
#   every feature of the pinned Codex that Haskap's own sessions turn off is on for them or has its
#   reason; the task's "codex:" lines; when the second version of its sub-agents, its image tool
#   and its memories are on; its kept home, where only what is kept stays; which runs are driven
#   and which are `codex exec` as before. (The same, seen in the jail: test_codex_turns.py.)
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys

import pytest

from adapters._shared import own_sessions
from adapters.codex_adapter import own_runs, runner
from harness.entries import broker, homes, registry
from harness.entries.contract import RunContext
from harness.subscription import codex_runtime

TRUST = runner.TRUST
V2 = {"slug": "m", "multi_agent_version": "v2", "tool_mode": "code_mode_only"}


def test_every_feature_haskaps_sessions_turn_off_is_on_here_or_has_its_reason():
    decided = {*own_runs.ON, own_runs.MEMORIES, own_runs.IMAGES, own_runs.SECOND_AGENTS,
               own_runs.TOOL_LISTS, *own_runs.KEPT_OFF, *runner.KEPT_ON}
    assert set(codex_runtime.FEATURES_OFF) <= decided
    # Each decided once, and nothing that stays off is without its reason.
    assert not set(own_runs.KEPT_OFF) & (set(own_runs.ON) | set(runner.KEPT_ON))
    assert all(own_runs.KEPT_OFF.values())


def _on(options="", own=None, openai=False, images=False) -> dict[str, str]:
    o, _text = own_runs.read_options(options, TRUST)
    return dict(s.split("=", 1) for s in own_runs.settings(o, own, openai, images, "m"))


def test_what_is_on():
    got = _on()
    for f in ("goals", "default_mode_request_user_input", "tool_call_mcp_elicitation",
              "sleep_tool"):
        assert got[f"features.{f}"] == "true"
    for f in ("memories", "image_generation", "multi_agent_v2", "incremental_tools", "apps"):
        assert got[f"features.{f}"] == "false"
    got = _on("codex: --enable memories --disable goals\n", V2, True, True)
    assert got["features.memories"] == "true" and got["memories.extract_model"] == '"m"'
    assert got["features.goals"] == "false" and got["features.image_generation"] == "true"
    # The second version, its messages readable, only where OpenAI itself answers.
    assert got["features.multi_agent_v2.enabled"] == "true"
    assert got["features.multi_agent_v2.non_code_mode_only"] == "false"
    assert _on("", V2, False)["features.multi_agent_v2"] == "false"
    assert _on("codex: --disable multi_agent_v2", V2, True)["features.multi_agent_v2"] == "false"
    with pytest.raises(ValueError, match="multi_agent_v2 needs an OpenAI model"):
        _on("codex: --enable multi_agent_v2", V2, False)
    with pytest.raises(ValueError, match="OpenAI API key"):
        _on("codex: --enable image_generation")


def test_the_tasks_codex_lines():
    o, text = own_runs.read_options(
        "Fix it.\ncodex: --goal --goal-tokens 5000\ncodex: --trust-project --plugin=tools/p\n"
        "codex: is a program\nThen test.\n", TRUST)
    assert (o.goal, o.goal_tokens, o.trust, o.plugins) == (True, 5000, True, ["tools/p"])
    assert text == "Fix it.\ncodex: is a program\nThen test."
    for wrong, why in (("--nope", "does not know"), ("--resume", "no value"),
                       ("--goal=1", "does not take"), ("--goal-tokens 5", "goes with"),
                       ("--goal --goal-tokens x", "a number"),
                       ("--resume a --fork b", "not both"),
                       ("--enable browser_use", "desktop app"),
                       ("--enable hooks", "does not turn")):
        with pytest.raises(ValueError, match=why):
            own_runs.read_options(f"x\ncodex: {wrong}\n", TRUST)


@pytest.mark.skipif(sys.platform == "win32", reason="kept on Linux only")
def test_only_what_is_kept_stays_in_its_home(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path)
    at = own_sessions.Place("codex", tmp_path, "one")
    home = tmp_path / "by-project" / "one" / "codex"
    for d in ("sessions", "memories_v2", "rules", "plugins", "agents", "hooks", "prompts"):
        (home / d).mkdir(parents=True)
        (home / d / "x").write_text("x")
    for f in ("state_5.sqlite", "state_5.sqlite-wal", "session_index.jsonl", "installation_id",
              "AGENTS.override.md", "requirements.toml", "work.config.toml", "auth.json"):
        (home / f).write_text("x")
    (home / "config.toml").symlink_to(tmp_path / "elsewhere")
    assert own_runs.kept_home(at) == home
    left = {p.name for p in home.iterdir()}
    assert left == {"sessions", "memories_v2", "rules", "plugins", "agents", "state_5.sqlite",
                    "state_5.sqlite-wal", "session_index.jsonl"}
    assert (home / "sessions" / "x").is_file()
    for d in own_runs.EMPTY:
        assert not any((home / d).iterdir())
    assert not (home / "config.toml").is_symlink()
    given = own_runs.given_files(home, tmp_path / "own", "# c\n", "notes")
    # An empty file for each, in whose place it is shown Haskap's own.
    assert all((home / n).is_file() and not (home / n).read_text() for n in own_runs.GIVEN)
    assert {d.name: c.read_text() for c, d in given}["AGENTS.md"] == "notes"


def _plan(tmp_path, monkeypatch, point="change", task="Do it.\n", hosted=False, **ctx):
    from harness.runtime import toolchains

    monkeypatch.setattr(homes, "home", lambda entry_id: _made(tmp_path / "home"))
    e = registry.entries()["codex"]
    for d in ("ws", "out", "scratch"):
        _made(tmp_path / d)
    (tmp_path / "task.md").write_text(task)
    (tmp_path / "codex").touch()
    monkeypatch.setattr(toolchains, "codex", lambda: {"binary": tmp_path / "codex",
                                                      "home": tmp_path})
    c = RunContext(entry=e, entry_point=next(p for p in e.manifest.entry_points if p.id == point),
                   install_dir=tmp_path, workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                   scratch=tmp_path / "scratch",
                   inputs={"task": tmp_path / "task.md", **({"hosted": "x"} if hosted else {})},
                   connection="api_key", model="openai/gpt-6-sol", proxy_port=broker.PROXY_PORT,
                   proxy_token="hx-" + "a" * 32, project="one", **ctx)
    return c


def _made(p):
    p.mkdir(parents=True, exist_ok=True)
    return p


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="driven on Linux only")
def test_which_runs_are_driven(tmp_path, monkeypatch):
    c = _plan(tmp_path, monkeypatch)
    plan = runner.RUNNER.prepare(c)
    assert str(own_runs.TURNS) in plan.argv and "app-server" in plan.argv
    assert plan.env["CODEX_HOME"] == str(tmp_path / "home" / "by-project" / "one" / "codex")
    assert {d.name for _c, d in plan.swapped} == set(own_runs.GIVEN)
    # An orchestrator's, another entry's Codex, the extraction's original and a review: as before,
    # with the features Haskap's own sessions have.
    hosted = runner.RUNNER.prepare(_plan(tmp_path, monkeypatch, hosted=True))
    other = runner.RUNNER.prepare(c, tmp_path / "codex")
    plain = runner.RUNNER.without_subagents().prepare(c)
    review = runner.RUNNER.prepare(_plan(tmp_path, monkeypatch, "review"))
    for p in (hosted, other, plain, review):
        assert p.argv[1] == "exec" and "--ephemeral" in p.argv and not p.swapped
        assert "features.goals=false" in p.argv and "features.memories=false" in p.argv
        assert p.env["CODEX_HOME"] == str(tmp_path / "scratch" / "codex-home")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="driven on Linux only")
def test_a_run_with_skills_keeps_no_session(tmp_path, monkeypatch):
    skill = _made(tmp_path / "skill")
    c = _plan(tmp_path, monkeypatch, skills=(("s", skill),))
    plan = runner.RUNNER.prepare(c)
    assert plan.env["CODEX_HOME"] == str(tmp_path / "scratch" / "codex-home")
    c = _plan(tmp_path, monkeypatch, task="x\ncodex: --resume last\n", skills=(("s", skill),))
    with pytest.raises(ValueError, match="keeps no session"):
        runner.RUNNER.prepare(c)


# A project whose last session it is to go on with has none: Haskap says so, before Codex starts.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="driven on Linux only")
def test_no_session_to_go_on_with_is_said(tmp_path, monkeypatch):
    from adapters._shared import own_sessions

    for flag in ("--resume last", "--fork Last"):
        with pytest.raises(own_sessions.NoSession):
            runner.RUNNER.prepare(_plan(tmp_path, monkeypatch, task=f"x\ncodex: {flag}\n"))
