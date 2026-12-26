# tests/entries/test_told_steps.py
# Purpose: How a running entry's own steps are followed where nothing it runs shows them: a skill pack's
#   host agent says which step begins (its adapter's ``told`` rules, the tool starting_step), and a
#   project's own agent is known by the instructions of its model request (``asks``, noted by the
#   proxy). The tool is offered, listed and answered only for a run whose adapter asks for it; what
#   is told moves the live graph, steps at the same time work side by side, a hold after one of them
#   holds the run there, and a step nothing could show ends as Not seen, never Not reached. Every
#   adapter that has said how its steps are seen says it of each one.
# Used by: pytest (scripts/run_tests.py collects it). Offline: records only, no jail.

from __future__ import annotations

import json
import re
import subprocess
from types import SimpleNamespace

import pytest

from adapters._shared import ask_tool
from harness.entries import ask_person, registry, signals, steering
from harness.paths import harness_root
from tests.entries.test_ask_person import MCP, PYTHON, WINDOWS_ENV, _rpc

PACK = "academic-research-skills"


def _map(point: str, entry: str = PACK) -> signals.StepMap:
    m = registry.load_one(entry).manifest
    return signals.StepMap(m.graph.flow(point), m.signals.for_point(point))


# Every adapter in the catalog says, of each of its own steps, how it is seen (or why nothing shows it),
# and holds a run only after a step of its own that something shows.
@pytest.mark.parametrize("entry", registry.listed())
def test_every_adapter_says_how_each_of_its_steps_is_seen(entry):
    m = registry.load_one(entry).manifest
    where = f"adapters/{entry.replace('-', '_')}_adapter/manifest.yaml"
    assert m.graph is not None, f"{where} has no graph: of its own steps"
    left = signals.gaps(m)
    assert not left, (f"{where} does not say under signals: how these steps are seen, by entry point "
                      f"(docs/guides/entries.md, Live signals): {left}")
    assert signals.problems(m) == []
    steps = {s for p in m.entry_points for s in m.graph.flow(p.id).step_ids()}
    dark = {r.step for p in m.entry_points for r in m.signals.for_point(p.id) if r.unseen}
    after = {b.after for b in m.injection.between} if m.injection else set()
    assert after <= steps - dark, f"{where} holds after steps nothing shows: {sorted(after - (steps - dark))}"


# The hosts named are those whose runners offer the tools.
def test_the_hosts_are_the_runners_that_offer_it():
    found = {p.parent.name.removesuffix("_adapter").replace("_", "-")
             for p in (harness_root() / "adapters").glob("*_adapter/runner.py")
             if "ask_tool.servers(ctx)" in p.read_text(encoding="utf-8")}
    assert found == set(ask_tool.HOSTS)


def test_the_tool_is_offered_only_where_the_adapter_asks_for_it():
    m = registry.load_one(PACK).manifest
    steps = signals.told(m, "review")
    got = ask_tool.servers(SimpleNamespace(asks=True, steps=tuple(steps)))["haskap-ask"]
    assert got["tools"][-1] == "starting_step" and got["args"][-1] == "--steps"
    assert "starting_step" not in ask_tool.servers(SimpleNamespace(asks=True))["haskap-ask"]["tools"]
    text = ask_tool.steps_text(steps)
    assert all(f"- `{s}`: {when}" in text for s, when in steps.items()) and ask_tool.steps_text({}) == ""


def test_what_the_agent_says_reaches_the_run(tmp_path):
    heard: list[str] = []
    with ask_person.serve(tmp_path, entry_id=PACK, step="s1", steps=("analyst", "fit"),
                          on_step=heard.append) as svc:
        proc = subprocess.Popen([PYTHON, "-I", str(MCP), "--steps"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True,
                                env={**WINDOWS_ENV, ask_person.SOCKET_ENV: str(svc.path)})

        def rpc(method: str, **params):
            _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            return json.loads(proc.stdout.readline())["result"]
        try:
            assert [t["name"] for t in rpc("tools/list")["tools"]] == ["ask_person", "cannot_do_this",
                                                                      "starting_step"]
            ok = rpc("tools/call", name="starting_step", arguments={"step": "analyst"})
            bad = rpc("tools/call", name="starting_step", arguments={"step": "rm -rf"})
        finally:
            proc.stdin.close()
            proc.wait(10)
    assert not ok["isError"] and bad["isError"] and "analyst, fit" in bad["content"][0]["text"]
    assert heard == ["analyst"]


def test_steps_at_the_same_time_work_side_by_side_until_the_next_begins():
    sm = _map("review")
    for s in ("analyst", "go-cards", "fit", "method", "domain"):
        sm.take({"kind": "told", "step": s})
    # (Its other signals, a command say, are of the step working now.)
    assert sm.take({"kind": "command", "command": "ls"}) == "domain"
    assert [sm.states[s] for s in ("analyst", "go-cards", "fit", "method", "domain", "perspective")] == [
        "completed", "completed", "working", "working", "working", "planned"]
    sm.take({"kind": "told", "step": "conformance"})
    assert {sm.states[s] for s in ("fit", "method", "domain")} == {"completed"}
    sm.end("completed")
    # (Never said: it is told of its steps, and did not say this one.)
    assert sm.states["conformance"] == "completed" and sm.states["perspective"] == "not_reached"


def test_a_later_round_begins_the_step_again():
    sm = _map("write")
    for s in ("drafter", "citations", "reviewer", "drafter"):
        sm.take({"kind": "told", "step": s})
    assert sm.states["reviewer"] == "completed" and sm.states["drafter"] == "working"
    assert sm.rounds["drafter"] == 1


def test_what_nothing_could_show_is_not_seen():
    # Told of its steps, its agent said none.
    sm = _map("write")
    sm.take({"kind": "model"})
    sm.end("completed")
    assert set(sm.states.values()) == {"completed", "not_seen"}
    # An adapter that declares nothing: its steps are guessed, so none is called not reached.
    flow = registry.load_one(PACK).manifest.graph.flow("write")
    sm = signals.StepMap(flow, ())
    sm.end("completed")
    assert set(sm.states.values()) == {"not_seen"}


def test_a_hold_after_a_step_waits_until_it_is_done(tmp_path):
    from harness.entries import run as entry_run

    m = registry.load_one(PACK).manifest
    point = next(p for p in m.entry_points if p.id == "review")
    said: list[dict] = []
    box = steering.Mailbox(tmp_path, step="s")
    live = entry_run._Live(m, point, box, said.append, "g1", SimpleNamespace(calls=[]), ["g1"],
                           SimpleNamespace(records=[]), None, tmp_path / "o", ("fit",), watch_files=False)
    for s in ("analyst", "fit", "method"):
        live.told(s)
    live.tick()
    assert [e["step"] for e in said if e.get("signal") == "step"] == ["analyst", "fit", "method"]
    assert steering.held(tmp_path, "s") is None          # (It works on beside the other reviewer.)
    live.told("conformance")
    live.tick()
    assert "fit" in steering.held(tmp_path, "s")["why"] and said[-1]["control"] == "step_boundary"


def test_a_request_is_known_by_its_instructions():
    said = {"anthropic_messages": {"system": [{"type": "text", "text": "You are the planner."}],
                                   "messages": [{"role": "user", "content": "Go"}]},
            "openai_chat": {"messages": [{"role": "system", "content": "You are the planner."},
                                         {"role": "user", "content": [{"type": "text", "text": "Go"}]},
                                         {"role": "assistant", "content": "a later word"}]},
            "openai_responses": {"instructions": "You are the planner.", "input": "Go"},
            "gemini_generate": {"systemInstruction": {"parts": [{"text": "You are the planner."}]},
                                "contents": [{"role": "user", "parts": [{"text": "Go"}]}]}}
    for protocol, doc in said.items():
        for form in (doc, json.dumps(doc).encode()):
            text = steering.instructions(protocol, form)
            assert "the planner" in text and "Go" in text and "later" not in text, protocol
    assert steering.instructions("openai_chat", b"not json") == ""
    from harness.runtime import proxy

    state = SimpleNamespace(step_asks={"g": [("plan", re.compile("the planner")), ("any", re.compile("."))]})
    call = SimpleNamespace(own_steps=[])
    proxy._Handler._follow(SimpleNamespace(state=state), SimpleNamespace(grant_id="g"), call, "openai_chat",
                           said["openai_chat"])
    assert call.own_steps == ["plan"]


# AI Scientist v3's own lines, as its renderer prints them, light up the step they are of, and
# nothing else it prints moves its graph.
def test_its_printed_lines_move_ai_scientists_graph():
    m = registry.load_one("ai-scientist-v3").manifest
    rules = m.signals.for_point("study")
    seen = []
    for line in ("agsci run /t execution.seed=1", "Investigation · 1/5", "Cycle 1/3",
                 "  Generating idea…", "Generating idea… 30s · still running",
                 "  Running experiment…", "  Experiment finished  ·  4m", "  Score: 0.50",
                 "Ablations · 2/5", "  Variant 1/2 · no memory", "Final evaluation · 3/5",
                 "Post-hoc analysis · 4/5", "  Analysis 1/3 · ranks", "Paper · 5/5",
                 "[PAPER] ⠋ Draft · started (round=0)", "[PAPER] ✓ Draft · completed (round=0) · 3m",
                 "[PAPER] ⠋ Validation · started (round=0)",
                 "[PAPER] ⠋ Evidence Audit · started (round=1)",
                 "[PAPER] ⠋ Repair · started (manuscript, round=1)", "Pipeline finished · completed"):
        hit = next((r.step for r in rules
                    if signals.matches(r, {"kind": "tool", "log": True, "text": line})), "")
        if hit and (not seen or seen[-1] != hit):
            seen.append(hit)
    assert seen == ["snapshot", "ideas", "experiment", "score", "variants", "score", "analyses",
                    "write", "compile", "audit", "write"]
