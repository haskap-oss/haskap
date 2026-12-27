# tests/entries/test_claude_bughunter_commands.py
# Purpose: Claude-BugHunter's 15 slash commands, given on every host: each sound and found by its
#   name, and a task that begins with one ("/report ...") runs it, jailed on Codex.
# Used by: pytest. The jailed test is skipped where the pack, Codex or the sandbox is missing.

from __future__ import annotations

import json

import pytest

from harness.entries import packs, registry
from tests.support import pack_run

ID = "claude-bughunter"


def test_its_commands_are_sound_and_given_everywhere():
    e = registry.get(ID)
    if e.source_refusal():
        pytest.skip("its source is not here")
    assert packs.plugin_problems(e) == [] and e.manifest.pack.plugin.everywhere
    names = [n for p in packs.role_sets(e) if p.commands for n, _ in packs.plugin_commands(p.commands)]
    assert len(names) == 15 and {"hunt", "report", "autopilot"} <= set(names)


@pytest.mark.skipif(not pack_run.ready(ID), reason="the pack, Codex or bubblewrap is missing")
def test_jailed_a_task_that_names_a_command_runs_it(tmp_path, monkeypatch):
    from tests.support.standin_responses import Responses, text

    stand = Responses(lambda body, n: text("Done."))
    try:
        _ws, outcome, _ = pack_run.run(tmp_path, monkeypatch, ID, "hunt", "codex", stand.port,
                                       task="/report\n")
    finally:
        stand.close()
    said = json.dumps(stand.responses()[0]["body"]["input"])
    body = (registry.get(ID).source_dir / "commands/report.md").read_text("utf-8")
    line = next(x for x in body.split("---", 2)[2].splitlines() if len(x) > 40)
    assert "/claude-bughunter:report" in said and json.dumps(line)[1:-1] in said, (outcome, line)
