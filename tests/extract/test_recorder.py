# tests/extract/test_recorder.py
# Purpose: The in-clone recorder writes nothing unless told where, never raises, and writes
#   one JSON line per event; the Haskap side maps recorded sites to a spec's branch points,
#   classifies template branches from messages, and measures coverage: reachable arms never
#   taken, unreachable arms taken, and arms the spec does not declare.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import json
from collections import Counter

from harness.extract import recorder
from harness.extract.clone import OBSERVE_DIR


def _hx():
    s = importlib.util.spec_from_file_location("hx_observe_t", OBSERVE_DIR / "hx_observe.py")
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


def test_the_recorder_is_silent_without_a_file_and_never_raises(tmp_path, monkeypatch):
    hx = _hx()
    monkeypatch.delenv("HX_OBSERVE_FILE", raising=False)
    assert hx.arm("s", "a") is None
    monkeypatch.setenv("HX_OBSERVE_FILE", str(tmp_path / "missing-dir" / "x.jsonl"))
    assert hx.arm("s", "a") is None  # an unwritable file is swallowed
    out = tmp_path / "o.jsonl"
    monkeypatch.setenv("HX_OBSERVE_FILE", str(out))
    hx.arm("agent.limits", "within")
    hx.prompt("system", "hello")
    hx.offered([{"type": "function"}], {"drop_params": True}, "m")
    hx.subagent("helper", {"task": "t"})
    hx.arm("odd", object())  # not JSON: written by its repr
    events = recorder.read(out)
    assert [e["ev"] for e in events] == ["arm", "prompt", "offered", "subagent", "arm"]
    assert all("pid" in e for e in events)
    decl = recorder.observed_declarations(events)
    assert decl["prompts"] == [("system", "hello")]
    assert decl["offered"] == [{"tools": [{"type": "function"}],
                                "settings": {"drop_params": True}, "model": "m"}]
    assert decl["subagents"] == [{"name": "helper", "inputs": {"task": "t"}}]


SPEC = {"metadata": {"haskap": {"branch_points": [
    {"id": "limits", "nodes": ["g"], "observe": {"site": "agent.limits"},
     "arms": [{"id": "within"}, {"id": "step"}]},
    {"id": "mode", "nodes": [], "observe": {"site": "interactive.mode"},
     "arms": [{"id": "lm"}, {"id": "human", "reachable": False, "why": "headless"}]},
    {"id": "tmpl", "nodes": ["r"], "observe": {"classify": {
        "message": {"role": "tool"}, "arms": [["long", "too long"], ["short", ""]]}},
     "arms": [{"id": "long"}, {"id": "short"}]},
]}}}


def test_sites_map_to_branch_points_and_templates_are_classified():
    events = [{"ev": "arm", "site": "agent.limits", "arm": "within"},
              {"ev": "arm", "site": "agent.limits", "arm": "within"},
              {"ev": "arm", "site": "interactive.mode", "arm": "lm"},
              {"ev": "arm", "site": "unknown.site", "arm": "x"},
              {"ev": "prompt", "role": "system", "content": "s"}]
    messages = [{"role": "tool", "content": "output too long"},
                {"role": "tool", "content": [{"type": "text", "text": "fine"}]},
                {"role": "user", "content": "too long"}]
    arms = recorder.arms_from_clone(SPEC, events, messages)
    assert arms == Counter({("limits", "within"): 2, ("mode", "lm"): 1, ("?unknown.site", "x"): 1,
                            ("tmpl", "long"): 1, ("tmpl", "short"): 1})


def test_coverage_names_what_is_missing_forbidden_and_undeclared():
    cov = recorder.coverage(SPEC, Counter({("limits", "within"): 1, ("mode", "human"): 1,
                                           ("tmpl", "long"): 1, ("?x", "y"): 1}))
    assert cov.missing == ["limits:step", "mode:lm", "tmpl:short"]
    assert cov.forbidden == ["mode:human"]
    assert cov.undeclared == ["?x:y"]
    assert not cov.complete
    assert cov.ratio(SPEC) == (2, 5)
    full = recorder.coverage(SPEC, Counter({k: 1 for k in [
        ("limits", "within"), ("limits", "step"), ("mode", "lm"), ("tmpl", "long"),
        ("tmpl", "short")]}))
    assert full.complete and full.ratio(SPEC) == (5, 5)


def test_a_broken_line_is_skipped(tmp_path):
    f = tmp_path / "e.jsonl"
    f.write_text(json.dumps({"ev": "arm"}) + "\nnot json\n[1]\n", encoding="utf-8")
    assert recorder.read(f) == [{"ev": "arm"}]
    assert recorder.read(tmp_path / "absent") == []
