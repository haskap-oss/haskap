# tests/entries/test_injection.py
# Purpose: Injection points (harness.entries.injection), the same contract for every entry
#   adapters/index.yaml lists: before and after it (always), while it runs (a note into its
#   next model request through Haskap's proxy, on every connection it works on, or by an inside
#   point that carries notes where its requests do not pass the proxy, or a declared exception
#   with its reason; the list is exact, as connections' are in test_contract.py), between its
#   own steps and inside it where its manifest declares points; the schema's checks; the marks
#   its graph draws; and a person's agent put into a workflow after a step, sending the work
#   back at most N times.
# Used by: pytest (scripts/run_tests.py collects it). Nothing runs: manifests and workflows.

from __future__ import annotations

import pytest
import yaml

from harness.entries import entry_graph, injection, manifest, registry
from harness.host import workflow as hw
from harness.paths import harness_root

LISTED = (yaml.safe_load((harness_root() / "adapters" / "index.yaml").read_text(encoding="utf-8"))
          or {}).get("entries") or []


@pytest.mark.parametrize("entry_id", LISTED)
def test_a_note_reaches_it_while_it_runs_or_its_exception_says_why(entry_id):
    m = registry.load_one(entry_id).manifest
    gaps = [c for c in manifest.CONNECTIONS if injection.running_gap(m, c)
            and not any(x.connection == c for x in injection.of(m).exceptions)]
    assert not gaps, (f"{m.name}: a note cannot reach it on {gaps}; deliver it, or declare "
                      "an injection exception with its reason")
    for x in injection.of(m).exceptions:
        assert injection.running_gap(m, x.connection), (
            f"{m.name}'s injection exception for {x.connection} is stale: a note reaches it")
        assert injection.running_delivery(m, x.connection) == ("", " ".join(x.reason.split()))
    pts = {p["id"]: p for p in injection.points(m)}
    assert {"before", "after", "running"} <= set(pts)


def test_the_known_running_exceptions_are_the_deliberate_ones():
    found = {(e, x.connection) for e in LISTED
             for x in injection.of(registry.load_one(e).manifest).exceptions}
    # None: a note reaches every entry while it runs, on every connection.
    assert found == set()


# The orchestrators' Claude Code agents on the Claude plan (their own sign-in, no proxy) take a
# note with the answer of their next command's check: their PreToolUse hook gives it to the
# model, which Haskap's wrapper switches on for every Claude Code it hosts.
def test_an_orchestrators_claude_code_takes_a_note_through_its_hook():
    for e in ("bernstein", "ralph-orchestrator", "gascity", "ai-scientist-v3"):
        how, why = injection.running_delivery(registry.load_one(e).manifest, "claude_sub")
        assert how.startswith("hook:") and not why, (e, how, why)
    hook = (registry.root() / "adapters" / "_shared" / "injail" / "pretooluse_hook.py").read_text(encoding="utf-8")
    assert "HASKAP_HOOK_NOTES" in hook and '"additionalContext": note' in hook


def test_how_a_note_is_delivered_by_kind_of_connection():
    cc = registry.load_one("claude-code").manifest
    assert injection.running_delivery(cc, "claude_sub") == ("session:user-turn", "")
    for c in ("api_key", "openrouter", "chatgpt_sub", "local"):
        assert injection.running_delivery(cc, c) == ("proxy", "")
    how, why = injection.running_delivery(registry.load_one("gitleaks").manifest, "api_key")
    assert how == "" and "calls no model" in why
    assert not injection.running_gap(registry.load_one("gitleaks").manifest, "api_key")


def _data(entry_id: str) -> dict:
    return registry.load_one(entry_id).manifest.model_dump(by_alias=True, exclude_none=True)


@pytest.mark.parametrize("injection_data,words", [
    ({"between": [{"after": "nowhere"}]}, "not a step"),
    ({"inside": [{"id": "x", "at": "hook", "label": "X"}]}, "names its event"),
    ({"inside": [{"id": "x", "at": "tool", "label": "X", "step": "nowhere"}]}, "not a step"),
    ({"inside": [{"id": "Bad id", "at": "tool", "label": "X"}]}, "lower-case"),
    ({"exceptions": [{"connection": "claude_sub", "reason": "no"}]}, "plain words"),
    ({"exceptions": [{"connection": "carrier-pigeon", "reason": "it has no wings at all"}]},
     "names connection"),
    ({"between": [{"after": "agent"}, {"after": "agent"}]}, "twice"),
])
def test_its_schema_is_checked_when_the_manifest_loads(injection_data, words):
    data = _data("claude-code")
    data["injection"] = injection_data
    with pytest.raises(ValueError, match=words):
        manifest.EntryManifest.model_validate(data)


def test_the_graph_marks_each_point_on_its_step_or_move():
    m = registry.load_one("claude-code").manifest
    g = entry_graph.graph_object(m)
    marks = {(n["id"], x["id"]) for n in g["nodes"] for x in n["inject"]}
    assert ("own:shell", "before-command") in marks and ("own:agent", "user-turn") in marks
    assert ("own:agent", "running") in marks and ("own:subagent", "running") in marks
    before = [e for e in g["edges"] if any(x["id"] == "before" for x in e["inject"])]
    after = [e for e in g["edges"] if any(x["id"] == "after" for x in e["inject"])]
    assert before and all(e["from"] == "haskap:uses" for e in before)
    assert after and all(e["to"].startswith("haskap:check") for e in after)
    ids = [p["id"] for p in g["injection"]]
    assert ids[:2] == ["before", "after"] and "running" in ids and "after-shell" in ids
    # A between point, where one is declared, is marked on its step.
    data = _data("mini-swe-agent")
    data["injection"] = {"between": [{"after": "agent", "label": "After its turn"}]}
    g2 = entry_graph.graph_object(manifest.EntryManifest.model_validate(data))
    assert any(x["id"] == "after-agent" for n in g2["nodes"] if n["id"] == "own:agent"
               for x in n["inject"])
    assert next(r for r in g2["rows"] if r["id"] == "row:produces")["label"] == "Deliverables"


def _workflow() -> dict:
    return {"format": hw.FORMAT, "name": "art", "start": "make",
            "nodes": [{"id": "make", "type": "entry", "entry": "blender-mcp",
                       "entry_point": "model"},
                      {"id": "build", "type": "agent", "agent": "claude-code"},
                      {"id": "stop", "type": "end", "outcome": "external_blocker"}],
            "edges": [{"from": "make", "to": "stop", "when": ["failed", "stopped"]},
                      {"from": "make", "to": "build"},
                      {"from": "build", "to": "end"}]}


def test_a_persons_agent_put_after_a_step_sends_it_back_at_most_n_times():
    art = {"id": "art-director", "type": "agent", "agent": "claude-code",
           "verdict_file": hw.VERDICT_FILE, "task": "Pass the art or send it back."}
    got = injection.insert(_workflow(), art, after="make", send_back=2)
    edges = [(e["from"], e["to"], tuple(e.get("when") or ()), e.get("max")) for e in got["edges"]]
    assert ("make", "art-director", (), None) in edges
    assert ("make", "stop", ("failed", "stopped"), None) in edges
    assert ("art-director", "make", ("revise",), 2) in edges
    assert ("art-director", "build", (), None) in edges
    make = next(n for n in got["nodes"] if n["id"] == "make")
    assert make["inputs"] == ["art-director"]
    assert next(n for n in got["nodes"] if n["id"] == "art-director")["inputs"] == ["make"]
    # Before a step: what led to it leads to the node, which hands on to it.
    first = injection.insert(_workflow(), {"id": "research", "type": "agent",
                                           "agent": "claude-code"}, before="make")
    assert first["start"] == "research"
    assert {"from": "research", "to": "make", "when": []} in first["edges"]


# After an entry step whose completion goes on to the next step and whose failure goes
# otherwise (as harness.ui.host_runs.workflow_of makes it): the node goes on the completion, and
# the failure still goes where it went.
def test_insert_after_a_step_with_a_way_out_on_failure():
    wf = {"format": hw.FORMAT, "name": "leaks", "start": "run",
          "nodes": [{"id": "run", "type": "entry", "entry": "gitleaks", "entry_point": "scan"},
                    {"id": "approve", "type": "person", "question": "Keep it?"},
                    {"id": "blocked", "type": "end", "outcome": "external_blocker"}],
          "edges": [{"from": "run", "to": "approve", "when": ["completed"]},
                    {"from": "run", "to": "blocked"}, {"from": "approve", "to": "end"}]}
    node = {"id": "critic", "type": "agent", "agent": "claude-code", "verdict_file": hw.VERDICT_FILE}
    got = injection.insert(wf, node, after="run", send_back=2)
    edges = [(e["from"], e["to"], tuple(e.get("when") or ())) for e in got["edges"]]
    assert ("run", "critic", ("completed",)) in edges and ("run", "blocked", ()) in edges
    assert ("critic", "approve", ()) in edges and ("critic", "run", ("revise",)) in edges


@pytest.mark.parametrize("kw,words", [
    ({"after": "nowhere"}, "not an entry"),
    ({"after": "make", "send_back": 2, "node": {"id": "x", "type": "agent",
                                                "agent": "claude-code"}}, "can send work back"),
    ({"after": "make", "node": {"id": "build", "type": "agent", "agent": "claude-code"}},
     "already has"),
    ({"before": "make", "send_back": 1}, "sends nothing back"),
])
def test_insert_refuses_what_is_not_clear(kw, words):
    node = kw.pop("node", {"id": "x", "type": "agent", "agent": "claude-code",
                           "verdict_file": hw.VERDICT_FILE})
    with pytest.raises(ValueError, match=words):
        injection.insert(_workflow(), node, **kw)
