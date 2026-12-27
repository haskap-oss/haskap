# tests/entries/test_spec_kit_terminal.py
# Purpose: spec-kit's own commands in a terminal, on the real, pinned specify in its jail with
#   Haskap's Claude Code against a scripted model: its setup with its own questions, a workflow run
#   there whose gate the person answers at spec-kit's own prompt, its agent the hosted one and the
#   grant kept from its shell steps; and the task lines that name its scripts, its workflows'
#   commands and its catalogs' addresses.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where spec-kit or
#   Claude Code is not installed, or no sandbox can start.

from __future__ import annotations

import json

import pytest

from harness.entries import install
from tests.entries import test_spec_kit_adapter as sk


# Returns: An installation folder with a specify program that is never run, under ``tmp_path``.
def _pretend(tmp_path):
    installed = tmp_path / "install"
    bin_dir = install.venv_bin(installed / "venv")
    bin_dir.mkdir(parents=True)
    (bin_dir / ("specify.exe" if sk.WINDOWS else "specify")).write_text("", encoding="utf-8")
    return installed


# The task names the kind of scripts, commands about its workflows, and the addresses its catalogs
# are at; an address is a plain one, and a workflow is not run by a "specify:" line.
def test_the_task_names_its_scripts_workflows_commands_and_catalogs(tmp_path):
    installed = _pretend(tmp_path)
    ctx = sk._ctx(tmp_path, (
        "script: py\nallow-symlinks: yes\ncatalog-hosts: specs.example.com, Files.example.org\n"
        "specify: workflow catalog add https://specs.example.com/w.json --name ours\n"), installed)
    plan = sk._runner().prepare(ctx)
    init, added = json.loads((ctx.scratch / "specify-commands.json").read_text(encoding="utf-8"))
    assert init[init.index("--script") + 1] == "py" and init.count("--script") == 1
    assert "--allow-symlinks" in init
    assert added[:3] == ["workflow", "catalog", "add"]
    assert plan.hosts == ("specs.example.com", "files.example.org")
    for line, words in (("catalog-hosts: 10.0.0.1", "names addresses"),
                        ("catalog-hosts: https://a.example.com/x", "names addresses"),
                        ("specify: workflow resume x", "a workflow is run by the workflow entry")):
        with pytest.raises(ValueError, match=words):
            sk._runner().prepare(sk._ctx(tmp_path, line, installed))


@sk.needs_workflow
@pytest.mark.skipif(not install.platform_key().startswith("linux"),
                    reason="its terminal is Linux only")
def test_its_terminal_sets_up_and_runs_a_workflow_whose_gate_you_answer(tmp_path):
    from adapters._shared import terminal
    from tests.entries.test_ralph_orchestrator_adapter import Messages
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "haskap-check.yml").write_text(sk.FLOW, encoding="utf-8")
    (tmp_path / "record").mkdir()
    stand, checker = Messages(sk._model), sk.Checker(tmp_path / "record")
    try:
        with preview_run.serving("spec-kit", "terminal", tmp_path, "integration: claude\n",
                                 terminal.PORT, model=stand.server.RequestHandlerClass,
                                 checker=checker, provider="anthropic",
                                 named="anthropic/claude-sonnet-4-6") as page:
            talk(page, terminal.PORT, (
                (b"Do you want to continue?", b"y\r"), (b"Choose script type", b"\r"),
                (b"specify> ", b"self upgrade\r"), (b"not upgraded here", b""),
                (b"specify> ", b"workflow run haskap-check.yml -i wish='A tidy one.'\r"),
                (b"Choose [1-2]", b"1\r"), (b"specify> ", b"workflow list\r"),
                (b"specify> ", b"exit\r")), wait=240)
            page.run.join(90)
            assert not page.run.is_alive()
    finally:
        stand.close()
    assert page.outcome.status == "completed", page.outcome
    assert "3 of spec-kit's commands" in page.outcome.detail
    assert (ws / ".specify").is_dir() and (ws / "built.txt").read_text(encoding="utf-8") == "built\n"
    assert any("HASKAP-PROMPT-STEP A tidy one." in json.dumps(r["body"]) for r in stand.requests)
    assert (ws / "after.txt").read_text(encoding="utf-8") == "approved\n"
    # Its shell step was given no grant token, and its agent's command was checked by Haskap.
    assert (ws / "grant.txt").read_text(encoding="utf-8") == "0\n"
    assert any(sk.BUILD in c for c in checker.asked), checker.asked
    ran = json.loads((tmp_path / "out" / "commands.json").read_text(encoding="utf-8"))["commands"]
    assert [c["command"].split()[0] for c in ran] == ["init", "workflow", "workflow"], ran
    assert {c["status"] for c in ran} == {0}, ran
