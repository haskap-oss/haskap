# tests/haskap_agents/test_merge_workflow.py
# Purpose: Checks what Haskap knows of the saved workflow a project's changes go through before they
#   are merged (harness.haskap_agents.merge_workflow): a conversation of that project is told once
#   which it is and what a plan leaves to it, again when it changed, and once that there is none any
#   more; one of another project is told nothing; set_before_merge sets and ends it only on the
#   person's own words, naming what it still asks for.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess

import pytest

from harness.haskap_agents import (
    conversation,
    merge_workflow,
    planner,
    workflow_recipes,
)
from harness.record import before_merge as store
from harness.record import saved_workflows
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener

FULL = "acme/widgets"
ASK = "Before anything is merged, translate it to Rust and audit it"
STEP = {"n": 1, "entry": "gitleaks", "entry_point": "scan", "does": "audits what changed",
        "uses": []}


# A saved workflow that asks for one input.
def _saved(name="Rust and audit", inputs=()):
    return saved_workflows.save(
        workflow_recipes.workflow_of_steps(name, "Translates it.", [STEP]), name=name,
        description="Translates it.", steps=workflow_recipes.plan_steps([STEP]),
        inputs=list(inputs))


# A clone whose origin is FULL on GitHub.
@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "widgets"
    repo.mkdir()
    for args in (["init", "-q"], ["remote", "add", "origin", f"https://github.com/{FULL}.git"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    return repo


# A conversation of the project at ``path`` in which the person said ``ASK``. Returns: it.
def _conversation(path):
    op, _made = opener([[("text", "Hello.")]])
    cid = planner.start(ASK, CLAUDE, opener=op)["id"]
    conv = conversation.load(planner.Planner, cid)
    conv.doc["project"] = {"path": str(path)}
    return conv


def test_a_conversation_is_told_once_and_again_when_it_changes(project, tmp_path):
    conv = _conversation(project)
    assert merge_workflow.note(conv) == ""
    rec = _saved()
    store.choose(FULL, rec["id"], {}, path=str(project))
    told = merge_workflow.note(conv)
    assert told.startswith("[Before merge]") and "Rust and audit" in told and FULL in told
    assert "gitleaks: audits what changed" in told and "Leave its work to it" in told
    assert merge_workflow.note(conv) == "", "once, while it stays the same"
    store.choose(FULL, _saved("Audit only")["id"], {}, path=str(project))
    assert "Audit only" in merge_workflow.note(conv)
    store.clear(FULL)
    assert "any more" in merge_workflow.note(conv)
    assert merge_workflow.note(conv) == ""
    # A conversation of another project, or of none, is told nothing.
    store.choose(FULL, rec["id"], {}, path=str(project))
    assert merge_workflow.note(_conversation(tmp_path / "gone")) == ""


def test_only_the_persons_own_words_set_and_end_it(project):
    conv = _conversation(project)
    (spec,) = merge_workflow.specs(conv)
    rec = _saved(inputs=[{"name": "Level", "hint": "How strict"}])
    text, failed = spec.handler({"asked": "Please run it before each merge", "workflow": rec["id"]})
    assert failed and "exact words" in text and store.of(FULL) is None
    # What it asks for is named, and nothing is set until it is given.
    text, failed = spec.handler({"asked": ASK, "workflow": "Rust and audit"})
    assert failed and "Level" in text and store.of(FULL) is None
    text, failed = spec.handler({"asked": ASK, "workflow": "Rust and audit",
                            "inputs": {"Level": "high"}, "pushes": False})
    assert not failed and FULL in text
    got = store.of(FULL)
    assert got["workflow"] == rec["id"] and got["inputs"] == {"Level": "high"}
    assert got["pushes"] is False and got["path"] == str(project)
    assert spec.handler({"asked": ASK, "workflow": "Nothing like it", "off": False})[1]
    text, failed = spec.handler({"asked": "stop that", "off": True})
    assert failed and store.of(FULL) is not None
    assert not spec.handler({"asked": ASK, "off": True})[1] and store.of(FULL) is None


def test_a_project_not_on_github_has_none(tmp_path):
    (tmp_path / "plain").mkdir()
    (spec,) = merge_workflow.specs(_conversation(tmp_path / "plain"))
    text, failed = spec.handler({"asked": ASK, "workflow": "x"})
    assert failed and "not on GitHub" in text
