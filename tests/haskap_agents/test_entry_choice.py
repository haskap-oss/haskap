# tests/haskap_agents/test_entry_choice.py
# Purpose: Checks what Haskap's planner chooses between near entries by (harness.haskap_agents
#   .entry_choice, its compare_entries tool): the real Strix and ARTEX differ in what decides between
#   them; an entry point's time is the median of the person's own runs, or "not measured"; what is going
#   on now (runs, the steps on each plan, installs, machines) is read where Haskap keeps it; and the
#   needs no entry fits (no_entry_fits) are checked and kept with the plan's task.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest

from harness.entries import registry
from harness.haskap_agents import (
    conversation,
    entry_choice,
    guides,
    machines_view,
    planner,
    tools,
)
from harness.host import cli, step_time
from harness.subscription import account_slots
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, opener
from tests.support.entries_installed import say_installed

T0 = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(planner, "run_keys_note", lambda: "")
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(cli, "runs_root", lambda given="": runs)
    step_time._PAST.clear()
    return runs


# Writes run ``name`` under ``root`` whose workflow is ``nodes`` (in order) and whose records are
#   ``audit``; ``live`` when this process drives it, else ended.
def _run(root, name: str, nodes: list[dict], audit: list[dict], live: bool = False) -> None:
    host = root / name / "host"
    host.mkdir(parents=True)
    edges = [{"from": a["id"], "to": b["id"], "on": "completed"}
             for a, b in pairwise(nodes)]
    (host / "workflow.json").write_text(json.dumps(
        {"name": name, "start": nodes[0]["id"], "nodes": nodes, "edges": edges}), encoding="utf-8")
    (host / "run.json").write_text(json.dumps({"goal": name, "started": T0.isoformat()}), encoding="utf-8")
    if live:
        (host / "live.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    else:
        (host / "status.json").write_text(json.dumps({"status": "ended"}), encoding="utf-8")
    (root / name / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in audit), encoding="utf-8")


# A past run in which Strix's test took ``minutes`` on ``model``.
def _strix(root, name: str, minutes: float, model: str = CLAUDE, status: str = "completed") -> None:
    common = {"state": "s1", "entry_id": "strix", "entry_point": "test", "model": model}
    _run(root, name, [{"id": "s1", "type": "entry", "entry": "strix", "entry_point": "test"}], [
        {"event": "adapter_started", "ts": T0.isoformat(), **common},
        {"event": "adapter_finished", "ts": (T0 + timedelta(minutes=minutes)).isoformat(),
         "status": status, **common}])
    step_time._PAST.clear()


# What compare_entries tells the planner of ``ids``.
def _compared(*ids, connection="claude_sub") -> dict:
    text, error = entry_choice.tool({"entries": list(ids)}, connection, CLAUDE)
    assert not error, text
    return json.loads(text)


# ------------------------------------------------------------------ side by side

# The owner's own example: what the planner is told of the two near ones decides between them.
def test_strix_and_artex_differ_in_what_decides_between_them(root):
    got = {r["id"]: r for r in _compared("strix", "artex")["entries"]}
    strix, artex = got["strix"], got["artex"]
    assert "code" in strix["best_at"] and "goal" in artex["best_at"]
    assert "source code is at hand" in artex["choose_another"]["strix"]
    assert "goal" in strix["choose_another"]["artex"]
    # Where it runs: one needs a machine the person added, the other does not.
    assert any("only on a machine" in t for t in artex["takes"])
    assert not any("only on a machine" in t for t in strix["takes"])
    # Fast: Strix has a quick mode; ARTEX goes on until its goal is proven.
    assert any("minutes for quick" in t for t in strix["takes"])
    assert any("up to 8 hours" in t for t in artex["takes"])
    assert strix["acts_as_check"] == ["test"] and "acts_as_check" not in artex
    assert strix["time"] == artex["time"] == "not measured"


# The near one its facts name comes too, though the planner did not think of it; once, and marked.
def test_a_near_entry_not_named_is_compared_too(root):
    got = _compared("strix")
    assert [r["id"] for r in got["entries"]] == ["strix", *got["added"]]
    assert {"artex", "zaproxy"} <= set(got["added"])
    manifests = {i: e.manifest for i, e in registry.entries().items()}
    assert len(entry_choice.widened(list(manifests), manifests)) == entry_choice.MOST
    # One with nothing like it is compared alone, by its summary.
    rows = _compared("vhs")
    assert [r["id"] for r in rows["entries"]] == ["vhs"] and rows["entries"][0]["best_at"]


# Every entry's row reads, and a whole answer stays within what one tool may answer.
def test_every_entry_can_be_compared_within_one_answer(root):
    listed = list(registry.entries())
    for k in range(0, len(listed), entry_choice.MOST):
        some = listed[k:k + entry_choice.MOST]
        text, error = entry_choice.tool({"entries": some}, "claude_sub", CLAUDE)
        assert not error and tools.result_tokens(text) < tools.RESULT_TOKENS
        assert [r["id"] for r in json.loads(text)["entries"]][:len(some)] == some


def test_what_cannot_be_compared_is_said(root):
    assert entry_choice.tool({"entries": []}, None)[1]
    text, error = entry_choice.tool({"entries": ["strix", "nope"]}, None)
    assert error and "'nope'" in text and "strix" not in text
    many = list(registry.entries())[:entry_choice.MOST + 2]
    assert _compared(*many)["not_compared"] == many[entry_choice.MOST:]


# ------------------------------------------------------------------ time

def test_time_is_the_median_of_the_persons_own_runs(root):
    m = registry.get("strix").manifest
    assert entry_choice.times_of(m, root, CLAUDE) == "not measured"
    for name, minutes in (("a", 10), ("b", 20), ("c", 90)):
        _strix(root, name, minutes)
    # (One that failed says nothing of how long it takes.)
    _strix(root, "d", 1, status="failed")
    assert entry_choice.times_of(m, root, CLAUDE)["test"] == (
        "about 20 min (median of 3 of the person's own runs)")
    # The model it would run on first.
    _strix(root, "e", 5, model="chatgpt/gpt-5.6")
    assert "about 5 min (median of 1" in entry_choice.times_of(m, root, "chatgpt/gpt-5.6")["test"]


# An entry with some points measured says the others were not.
def test_what_nobody_measured_is_said(root):
    common = {"state": "s1", "entry_id": "gitleaks", "entry_point": "scan", "model": ""}
    _run(root, "a", [{"id": "s1", "type": "entry", "entry": "gitleaks", "entry_point": "scan"}], [
        {"event": "adapter_started", "ts": T0.isoformat(), **common},
        {"event": "adapter_finished", "ts": (T0 + timedelta(minutes=2)).isoformat(),
         "status": "completed", **common}])
    step_time._PAST.clear()
    got = entry_choice.times_of(registry.get("gitleaks").manifest, root)
    assert got == {"scan": "about 2 min (median of 1 of the person's own runs)", "others": "not measured"}


# ------------------------------------------------------------------ now

def test_the_runs_under_way_are_told(root):
    assert entry_choice.runs_now(root) == {"running": []}
    nodes = [{"id": f"s{k}", "type": "entry", "entry": e, "entry_point": p} for k, (e, p) in enumerate(
        [("strix", "test"), ("codex", "change"), ("gitleaks", "scan")], 1)]
    nodes[0]["machine"] = "tower"
    _run(root, "Night test", nodes, [
        {"event": "adapter_started", "state": "s1", "ts": T0.isoformat(), "entry_id": "strix"},
        {"event": "adapter_control", "control": "plan_place", "state": "s2", "ts": T0.isoformat(),
         "reason": "ChatGPT plan"}], live=True)
    _run(root, "Old", nodes[:1], [])
    got = entry_choice.runs_now(root)
    assert got == {"running": [{"run": "Night test", "steps": ["Strix on tower"],
                                "steps_waiting_for_a_plan": {"ChatGPT plan": 1}, "steps_to_come": 1}]}
    # Its turn came: it works, and waits no longer.
    with open(root / "Night test" / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in (
            {"event": "adapter_control", "control": "plan_place_taken", "state": "s2"},
            {"event": "adapter_started", "state": "s2", "ts": T0.isoformat(), "entry_id": "codex"}))
    [run] = entry_choice.runs_now(root)["running"]
    assert run["steps"] == ["Strix on tower", "Codex CLI"] and "steps_waiting_for_a_plan" not in run


def test_the_places_in_use_on_each_plan_are_told(root, monkeypatch):
    monkeypatch.setattr(account_slots, "cap", lambda: 4)
    [mine] = entry_choice.plans_now("claude_sub")
    assert (mine["steps_now"], mine["steps_at_once"]) == (0, 4)
    held = account_slots.wait_for(["claude-code", "chatgpt"], {"entry": "Strix"})
    try:
        got = {p["name"]: p["steps_now"] for p in entry_choice.plans_now("claude_sub")}
        assert len(got) == 2 and set(got.values()) == {1}
        # On an API key: only the plans something runs on.
        assert len(entry_choice.plans_now("anthropic_key")) == 2
    finally:
        account_slots.release(held)
    assert entry_choice.plans_now("anthropic_key") == []


def test_this_pc_and_the_machines_are_told(root, monkeypatch):
    base = {"gpu": None, "platform": "linux-x64", "disk_free_gb": 10.0}
    monkeypatch.setattr(machines_view, "machines", lambda: [
        {**base, "id": "this-pc", "label": "This PC", "kind": "this PC", "ready": True, "cpus": 8,
         "memory_gb": 32.0},
        {**base, "id": "tower", "label": "Tower", "kind": "machine", "ready": True, "cpus": 16,
         "memory_gb": 64.0, "haskaps_share": {"memory_gb": 48.0, "cpus": 12, "steps_at_once": 3},
         "free_now": {"memory_gb": 40.0}, "gpu": {"name": "RTX"}},
        {**base, "id": "old", "label": "Old", "kind": "machine", "ready": False,
         "why_not_ready": "It does not answer.", "cpus": 4, "memory_gb": 8.0, "haskaps_share": "not read yet"}])
    monkeypatch.setattr("harness.tool_search.worker.available_mb", lambda: 10 * 1024)
    pc, tower, old = entry_choice.machines_now()
    assert pc == {"id": "this-pc", "cpus": 8, "memory_gb": 32.0, "free_memory_gb": 10.0}
    assert tower == {"id": "tower", "label": "Tower", "cpus": 12, "memory_gb": 48.0,
                     "free_memory_gb": 40.0, "steps_at_once": 3, "gpu": "RTX"}
    assert old == {"id": "old", "label": "Old", "not_ready": "It does not answer."}


# A part of it that cannot be read is said to be unknown; the comparison still comes.
def test_what_cannot_be_read_is_not_known(root, monkeypatch):
    def fails(*_a):
        raise OSError("gone")

    monkeypatch.setattr(entry_choice, "runs_now", fails)
    monkeypatch.setattr(machines_view, "machines", fails)
    got = _compared("strix")
    assert got["now"]["runs"] == got["now"]["machines"] == "not known" and got["entries"]


# ------------------------------------------------------------------ the planner

# The tool answers in the planner's session, only reads, and brings the guide to choosing once.
def test_the_planner_compares_and_is_told_how_to_weigh(root):
    op, made = opener([[("call", "compare_entries", {"entries": ["strix", "artex"]}),
                        ("call", "compare_entries", {"entries": ["d2", "graphviz"]}), ("text", "Hi.")]])
    planner.start("Test my app", CLAUDE, opener=op)
    first, second = [r["content"][0]["text"] for r in made[0].results]
    assert '"id":"artex"' in first and "[Guide: choosing." in first and "[Guide:" not in second
    assert "compare_entries" in tools.READS and "compare_entries" in conversation.skill("task_planner.md")
    assert "no_entry_fits" in guides.text("choosing")


# A need nothing fits is kept with the task, as data, and left out when every need has its entry.
def test_a_need_no_entry_fits_is_kept_with_the_plan(root, monkeypatch):
    say_installed(monkeypatch)
    unmet = [{"need": "Tune  the violin sample", "why": "No entry edits audio samples", "step": 1},
             {"need": "Print the box", "why": "No entry reaches a printer"}]
    op, made = opener([[("call", "propose_task", {**TASK, "no_entry_fits": unmet}), ("text", "Plan.")],
                       [("call", "propose_task", TASK), ("text", "Plan.")]])
    v = planner.start("Fix my login bug", CLAUDE, opener=op)
    assert not made[0].results[0].get("isError"), made[0].results[0]
    assert v["task"]["no_entry_fits"] == [{**unmet[0], "need": "Tune the violin sample"}, unmet[1]]
    planner.say(v["id"], "Leave those out", opener=op)
    assert "no_entry_fits" not in conversation.load(planner.Planner, v["id"]).doc["task"]


@pytest.mark.parametrize("bad, said", [
    ("no", "is a list"), ([{"need": "x", "why": ""}], "why no entry fits"),
    ([{"need": "x", "why": "y", "step": 3}], "no step 3"), ([{"need": "x", "why": "y", "step": True}], "no step"),
    ([{"need": "x", "why": "y"}] * (tools.NEEDS_MAX + 1), "at most"), (["x"], "needs a need")])
def test_a_bad_need_is_sent_back(bad, said):
    got, problems = entry_choice.unmet(bad, 2)
    assert got == [] or len(got) < len(bad)
    assert said in "; ".join(problems)
