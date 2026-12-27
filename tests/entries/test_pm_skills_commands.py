# tests/entries/test_pm_skills_commands.py
# Purpose: PM Skills' nine plugins and their 42 commands: each sound and found by its name, and a
#   task that begins with one ("/write-prd ...") runs it, jailed on Codex against a scripted model.
# Used by: pytest. The jailed test is skipped where the pack, Codex or the sandbox is missing.

from __future__ import annotations

import json

import pytest

from harness.entries import packs, registry
from tests.support import pack_run

ID = "pm-skills"


def test_its_plugins_and_commands_are_sound():
    e = registry.get(ID)
    if e.source_refusal():
        pytest.skip("its source is not here")
    assert packs.plugin_problems(e) == []
    made = packs.pack_plugins(e)
    names = [n for p in made if p.commands for n, _ in packs.plugin_commands(p.commands)]
    assert len(made) == 9 and len(names) == 42 and "write-prd" in names


@pytest.mark.skipif(not pack_run.ready(ID), reason="the pack, Codex or bubblewrap is missing")
def test_jailed_a_task_that_names_a_command_runs_it(tmp_path, monkeypatch):
    from tests.support.standin_responses import Responses, text

    stand = Responses(lambda body, n: text("Done."))
    try:
        _ws, outcome, _ = pack_run.run(tmp_path, monkeypatch, ID, "plan", "codex", stand.port,
                                       task="/write-prd a referral programme\n")
    finally:
        stand.close()
    said = json.dumps(stand.responses()[0]["body"]["input"])
    text_ = (registry.get(ID).source_dir / "pm-execution/commands/write-prd.md").read_text("utf-8")
    line = next(x for x in text_.split("---", 2)[2].splitlines() if len(x) > 40)
    assert "a referral programme" in said and json.dumps(line)[1:-1] in said, (outcome, line)
