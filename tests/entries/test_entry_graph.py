# tests/entries/test_entry_graph.py
# Purpose: Checks an entry's hand-drawn graph (its manifest's `graph:` section): a good one is
#   accepted, and every way of drawing it wrong is a manifest error (a move to a step it does
#   not have, a loop over rows it does not have or that are not consecutive, a move back that
#   is not within one loop or says no reason, rounds with no move back, forward moves that come
#   round, a round with no way out, a step that repeats drawn wrong, another entry point's
#   graph for one it does not have); then the converter: the same ring around every entry
#   (what it uses, Haskap's checks by output kind, your decision, what it produces), the
#   entry's own steps inside it, a step whose only move is back into its round (an agent's
#   tool) led nowhere else and drawn inside that agent, the order it is drawn in (what runs only
#   sometimes beside the rest, rounds in a box), a step that repeats on its own, the coding agents' real loops, the
#   real repeats (VideoLingo's chunks, lychee's and Lighthouse's tries),
#   MLT's render rounds, godogen's real graph, and every listed entry drawn.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import copy

import pytest

from harness.entries import entry_graph, manifest, registry
from tests.entries.test_manifest_and_registry import _m

GOOD = {
    "rows": [
        {"id": "plan", "label": "Plan", "steps": [
            {"id": "planner", "kind": "agent", "label": "Planner", "does": "Plans it."}]},
        {"id": "write", "label": "Write", "steps": [
            {"id": "writer", "kind": "agent", "label": "Writer"},
            {"id": "figures", "kind": "tool", "label": "Figures",
             "when": "When the plan asks for figures."}]},
        {"id": "review", "label": "Review", "steps": [
            {"id": "critic", "kind": "check", "label": "Critic"}]},
    ],
    "loops": [{"id": "rounds", "rows": ["write", "review"], "rounds": 3}],
    "edges": [
        {"from": "planner", "to": ["writer", "figures"]},
        {"from": "writer", "to": "critic"},
        {"from": "figures", "to": "critic"},
        {"from": "critic", "to": "writer", "back": True, "label": "Not good yet: write again"},
        {"from": "critic", "to": "end", "label": "When it is good"},
    ],
}


def _with(graph) -> dict:
    return _m(graph=graph)


# Returns: ``flow`` in short: a card its id, a box round steps that repeat ("loop", [...]), parts side by side
#   ("fork" or the step they are inside, [[...], ...]).
def _short(flow: list[dict]) -> list:
    return [(it.get("lead") or "fork", [_short(p["flow"]) for p in it["parts"]]) if "parts" in it
            else ("loop", _short(it["flow"])) if "loop" in it else it["card"] for it in flow]


def _refused(graph, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        manifest.EntryManifest.model_validate(_with(graph))


def test_a_good_graph_is_accepted():
    m = manifest.EntryManifest.model_validate(_with(GOOD))
    assert m.graph.flow("run").step_ids() == ["planner", "writer", "figures", "critic"]
    assert m.graph.loops[0].title == "Up to 3 rounds"
    # No graph yet is allowed: it is drawn later.
    assert manifest.EntryManifest.model_validate(_m()).graph is None


def test_a_move_to_a_step_it_does_not_have_is_refused():
    g = copy.deepcopy(GOOD)
    g["edges"][1]["to"] = "nobody"
    _refused(g, "goes to 'nobody', which is not a step")
    g = copy.deepcopy(GOOD)
    g["edges"][0]["from"] = "ghost"
    _refused(g, "starts at 'ghost', which is not a step")


def test_a_loop_over_rows_it_does_not_have_or_not_together_is_refused():
    g = copy.deepcopy(GOOD)
    g["loops"][0]["rows"] = ["write", "nowhere"]
    _refused(g, r"loop 'rounds' names rows it does not have: \['nowhere'\]")
    g = copy.deepcopy(GOOD)
    g["loops"][0]["rows"] = ["plan", "review"]
    _refused(g, "consecutive")
    g = copy.deepcopy(GOOD)
    del g["loops"][0]["rounds"]
    _refused(g, "says how many rounds")


def test_a_move_back_must_be_a_round_repeated_and_say_why():
    g = copy.deepcopy(GOOD)
    g["edges"][3]["label"] = ""
    _refused(g, "says why")
    g = copy.deepcopy(GOOD)
    g["edges"][3]["to"] = "planner"
    _refused(g, "within one loop's rows")
    g = copy.deepcopy(GOOD)
    g["edges"][3]["back"] = False
    _refused(g, "goes to an earlier row")
    g = copy.deepcopy(GOOD)
    del g["edges"][3]
    _refused(g, "has no move back within it")


def test_forward_moves_never_come_round():
    g = copy.deepcopy(GOOD)
    g["edges"].append({"from": "figures", "to": "writer"})
    g["edges"].append({"from": "writer", "to": "figures"})
    _refused(g, "come back round")


# A coding agent's real loop: the agent decides, a tool runs, back to the agent, until it
# answers. Its tools move only back, so they lead nowhere else.
LOOP = {
    "rows": [
        {"id": "think", "label": "Decide", "steps": [
            {"id": "agent", "kind": "agent", "label": "Agent"}]},
        {"id": "act", "label": "Act", "steps": [
            {"id": "shell", "kind": "tool", "label": "Shell"},
            {"id": "files", "kind": "tool", "label": "Files"}]},
    ],
    "loops": [{"id": "turns", "rows": ["think", "act"], "rounds": 60}],
    "edges": [
        {"from": "agent", "to": ["shell", "files"]},
        {"from": "shell", "to": "agent", "back": True, "label": "Its output"},
        {"from": "files", "to": "agent", "back": True, "label": "Its output"},
        {"from": "agent", "to": "end", "label": "When it answers with no tool call"},
    ],
}


def test_a_round_needs_a_way_out():
    manifest.EntryManifest.model_validate(_with(LOOP))
    g = copy.deepcopy(LOOP)
    del g["edges"][3]
    _refused(g, r"no move ever leads on from \['agent', 'shell', 'files'\] to the end")
    # A step with no move at all is a way out, as before.
    g = copy.deepcopy(LOOP)
    del g["edges"][3]
    del g["edges"][2]
    out = entry_graph.graph_object(manifest.EntryManifest.model_validate(_with(g)))
    assert any(e["from"] == "own:files" and e["to"] == "haskap:checks"
               for e in out["edges"])


def test_a_step_whose_only_move_is_back_leads_nowhere_else():
    g = entry_graph.graph_object(manifest.EntryManifest.model_validate(_with(LOOP)))
    edges = {(e["from"], e["to"]): e for e in g["edges"]}
    assert edges[("own:shell", "own:agent")]["kind"] == "revision"
    assert edges[("own:shell", "own:agent")]["label"] == "Its output"
    # Its tools are inside it, no box of rounds round them; each says what it goes back for.
    assert _short(g["flow"]) == ["haskap:uses", ("own:agent", [["own:shell"], ["own:files"]]),
                                 "haskap:checks", "haskap:approve", "haskap:produces"]
    nodes = {n["id"]: n for n in g["nodes"]}
    assert nodes["own:files"]["goes_back"] == [{"to": "own:agent", "words": "Its output"}]
    assert nodes["own:agent"]["goes_on"] == [
        {"to": "haskap:checks", "words": "When it answers with no tool call"}]
    assert edges[("own:agent", "haskap:checks")]["label"] == (
        "When it answers with no tool call")
    assert ("own:shell", "haskap:checks") not in edges
    assert ("own:files", "haskap:checks") not in edges
    assert [b for a, b in edges if a == "haskap:uses"] == ["own:agent"]
    # Each move of several says its condition.
    g2 = copy.deepcopy(LOOP)
    g2["edges"][0]["label"] = "When it acts"
    out = {(e["from"], e["to"]): e["label"] for e in entry_graph.graph_object(
        manifest.EntryManifest.model_validate(_with(g2)))["edges"]}
    assert out[("own:agent", "own:shell")] == "When it acts"
    assert out[("own:agent", "own:files")] == "When it acts"


# The single-loop coding agents: the agent decides, its tools run and go back to it, and only
# the agent (or mini-swe-agent's submit command) leads on to Haskap's checks.
# (Codex's memories, when a task turns them on, are written after its agent, before the checks.)
@pytest.mark.parametrize("eid,out,after", [
    ("claude-code", "agent", ()), ("codex", "agent", ("memory",)), ("opencode", "agent", ()),
    ("goose", "agent", ()), ("openhands", "agent", ()), ("mini-swe-agent", "bash", ())])
def test_the_coding_agents_real_loops(eid, out, after):
    g = entry_graph.graph_object(registry.get(eid).manifest)
    own = [n["id"] for n in g["nodes"] if n["id"].startswith("own:")]
    # Its tools are drawn inside it; one that can also end the run stands after it, both in a box of rounds.
    assert [k for it in g["flow"] for k in ("lead", "loop") if k in it] == ["lead" if out == "agent" else "loop"]
    # They are its tools, not a team it leads.
    assert all(it["how"] == "uses" for it in g["flow"] if "lead" in it)
    to_checks = [e["from"] for e in g["edges"] if e["to"] == "haskap:checks"]
    assert sorted(to_checks) == sorted(f"own:{o}" for o in (out, *after))
    backs = {e["from"] for e in g["edges"] if e["kind"] == "revision"}
    assert backs == set(own) - {"own:agent", *(f"own:{o}" for o in after)}


# One step that repeats on its own (a part at a time, a try again): a loop round its card alone,
# with how many times or until what, and no move back; the step stays in its row.
def test_a_step_that_repeats_on_its_own():
    g = copy.deepcopy(GOOD)
    g["loops"].append({"id": "tries", "repeats": "figures", "rounds": 3})
    m = manifest.EntryManifest.model_validate(_with(g))
    assert m.graph.loops[1].title == "Up to 3 times"
    out = entry_graph.graph_object(m)
    nodes = {n["id"]: n for n in out["nodes"]}
    assert nodes["own:figures"]["repeats"] == "Up to 3 times"
    assert all(n["repeats"] == "" for i, n in nodes.items() if i != "own:figures")
    # No box of its own: the only one is the rounds'.
    assert [it["loop"] for it in out["flow"] if "loop" in it] == ["loop:rounds"]
    assert not any(e["from"] == e["to"] for e in out["edges"])
    # Until what, in its own words; on a graph with no other loop, and with no move back.
    g = {"rows": GOOD["rows"], "edges": [e for e in GOOD["edges"] if not e.get("back")],
         "loops": [{"id": "parts", "repeats": "writer", "label": "A part at a time"}]}
    out = entry_graph.graph_object(manifest.EntryManifest.model_validate(_with(g)))
    assert not any("loop" in it for it in out["flow"])
    assert {n["id"]: n["repeats"] for n in out["nodes"]}["own:writer"] == "A part at a time"


def test_a_step_that_repeats_is_drawn_strictly():
    def bad(loop: dict, match: str) -> None:
        g = copy.deepcopy(GOOD)
        g["loops"].append({"id": "tries", **loop})
        _refused(g, match)
    bad({"repeats": "nobody", "rounds": 3}, "repeats 'nobody', which is not a step")
    bad({"repeats": "end", "rounds": 3}, "repeats 'end', which is not a step")
    bad({"repeats": "figures"}, "says how many times")
    bad({"repeats": "figures", "rounds": 1}, "greater than or equal to 2")
    bad({"repeats": "figures", "rows": ["plan"], "rounds": 3}, "not both")
    bad({"rounds": 3}, "names no rows")
    bad({"repeats": "figures", "label": "x" * (entry_graph.REPEAT_WORDS + 1)},
        "keep it to 36 characters")
    g = copy.deepcopy(GOOD)
    g["loops"] += [{"id": "a", "repeats": "figures", "rounds": 3},
                   {"id": "b", "repeats": "figures", "rounds": 4}]
    _refused(g, "step 'figures' is repeated by two loops")
    # It is not a way to move a step back to itself.
    g = copy.deepcopy(GOOD)
    g["loops"].append({"id": "tries", "repeats": "figures", "rounds": 3})
    g["edges"].append({"from": "figures", "to": "figures", "back": True, "label": "Again"})
    _refused(g, "goes to itself")


# The repeats once kept in a note, drawn: VideoLingo's translation a chunk at a time, lychee's
# and Lighthouse's tries.
@pytest.mark.parametrize("eid,point,step,words", [
    ("videolingo", "", "translator", "Chunk by chunk, two at once"),
    ("lychee", "check-web", "web", "Up to 4 tries a link"),
    ("lighthouse-ci", "", "lighthouse", "Up to 3 tries a page")])
def test_the_real_repeats(eid, point, step, words):
    g = entry_graph.graph_object(registry.get(eid).manifest, point)
    assert {n["id"]: n["repeats"] for n in g["nodes"] if n["repeats"]} == {f"own:{step}": words}
    assert not any(e["kind"] == "revision" for e in g["edges"])


def test_ids_labels_and_fields_are_checked():
    g = copy.deepcopy(GOOD)
    g["rows"][1]["steps"][1]["id"] = "planner"
    _refused(g, "step id 'planner' is used twice")
    g = copy.deepcopy(GOOD)
    g["rows"][0]["steps"][0]["kind"] = "robot"
    _refused(g, "kind")
    g = copy.deepcopy(GOOD)
    g["rows"][0]["steps"][0]["id"] = "end"
    _refused(g, "cannot be called 'end'")
    g = copy.deepcopy(GOOD)
    g["rows"][0]["steps"][0]["colour"] = "red"
    _refused(g, "colour")
    g = copy.deepcopy(GOOD)
    g["rows"][2]["steps"] = []
    _refused(g, "has no steps")


def test_another_entry_points_graph_must_name_one_it_has():
    g = copy.deepcopy(GOOD)
    g["entry_points"] = {"other": copy.deepcopy(GOOD)}
    _refused(g, r"graph.entry_points names entry points it does not have: \['other'\]")
    bad = copy.deepcopy(GOOD)
    bad["edges"][1]["to"] = "nobody"
    g = copy.deepcopy(GOOD)
    g["entry_points"] = {"run": bad}
    _refused(g, "not a step")


# Entries listed in adapters/index.yaml that may be listed with no graph yet, each with why: an
# explicit exception, so a new entry is not listed undrawn by accident. None today; the "not
# drawn yet" page is checked on an entry whose graph a test takes away (tests/ui/
# test_catalog_and_results.py without_graph).
NOT_DRAWN_YET: dict[str, str] = {}


# Every listed entry has its graph, but an exception above; and an exception is for a listed
# entry that still has none.
def test_every_listed_entry_has_its_graph():
    listed = registry.listed()
    assert listed
    undrawn = [eid for eid in listed if registry.get(eid).manifest.graph is None]
    missing = [eid for eid in undrawn if eid not in NOT_DRAWN_YET]
    assert not missing, (f"listed with no graph: section: {missing} (draw it: docs/guides/entries.md, "
                         "\"Its graph\")")
    stale = [eid for eid in NOT_DRAWN_YET if eid not in undrawn]
    assert not stale, f"an exception for an entry that is not listed or has its graph: {stale}"
    assert all(why.strip() for why in NOT_DRAWN_YET.values())


# The ring is made from the entry point, the same for every entry; the entry's own steps are
# inside it.
def test_the_converter_puts_haskaps_ring_around_its_own_steps():
    m = manifest.EntryManifest.model_validate(_with(GOOD))
    g = entry_graph.graph_object(m)
    assert g["run"]["preview"] is True and g["states"]["planned"] == "Planned"
    # What it may do beside the writing is one of the ways side by side; the rounds are a box round both and the review.
    assert _short(g["flow"]) == [
        "haskap:uses", "own:planner", ("loop", [("fork", [["own:writer"], ["own:figures"]]), "own:critic"]),
        "haskap:checks", "haskap:approve", "haskap:produces"]
    box = next(it for it in g["flow"] if "loop" in it)
    assert (box["title"], box["why"]) == ("Up to 3 rounds", "Not good yet: write again")
    assert box["flow"][0]["how"] == "some"
    nodes = {n["id"]: n for n in g["nodes"]}
    assert nodes["haskap:uses"]["kind"] == "io" and nodes["haskap:uses"]["label"] == "Checked task"
    assert nodes["own:planner"]["kind"] == "agent"
    assert nodes["own:planner"]["line"] == "Echo agent's own step"
    assert nodes["own:planner"]["assignment"] == "Plans it."
    assert nodes["own:figures"]["kind"] == "check" and nodes["own:figures"]["only"]
    assert nodes["own:figures"]["condition"]["tag"] == "If the plan asks for figures"
    # A report: checked, reviewed by another family, and its quotations looked up.
    checks = nodes["haskap:checks"]["own"]
    assert [x["label"] for x in checks] == ["Deliverables checked", "Second review", "Quotes checked"]
    assert all(x["line"] and x["state"] == "planned" for x in checks)
    assert nodes["haskap:approve"]["kind"] == "human"
    assert nodes["haskap:produces"]["label"] == "Sourced report"
    edges = {(e["from"], e["to"]): e for e in g["edges"]}
    assert ("haskap:uses", "own:planner") in edges
    assert edges[("own:critic", "own:writer")]["kind"] == "revision"
    assert edges[("own:critic", "haskap:checks")]["label"] == "When it is good"
    assert edges[("haskap:checks", "haskap:approve")]["label"] == "If the checks pass"
    assert ("haskap:approve", "haskap:produces") in edges
    # Every edge joins two nodes it has.
    assert all(e["from"] in nodes and e["to"] in nodes for e in g["edges"])
    with pytest.raises(KeyError):
        entry_graph.graph_object(m, "nope")
    with pytest.raises(LookupError):
        entry_graph.graph_object(manifest.EntryManifest.model_validate(_m()))


# A change to the working copy gets Haskap's checks of a change; the ring is otherwise the same.
def test_a_change_gets_the_change_checks():
    data = _with(GOOD)
    data["entry_points"][0]["outputs"] = [{"name": "work", "kind": "files"}]
    g = entry_graph.graph_object(manifest.EntryManifest.model_validate(data))
    assert [x["label"] for n in g["nodes"] if n["id"] == "haskap:checks" for x in n["own"]] == [
        "Deliverables checked", "Change checked"]


# Every entry point of every listed entry is drawn: each of its cards once, in the order it runs.
def test_every_step_of_every_entry_is_drawn_once():
    def ids(flow: list[dict]) -> list[str]:
        out = []
        for it in flow:
            out += [it[k] for k in ("card", "lead") if k in it] + ids(it.get("flow", []))
            out += [x for p in it.get("parts", ()) for x in ids(p["flow"])]
        return out

    for eid in registry.listed():
        m = registry.get(eid).manifest
        for p in m.entry_points:
            g = entry_graph.graph_object(m, p.id)
            assert sorted(ids(g["flow"])) == sorted(n["id"] for n in g["nodes"]), (eid, p.id)


# Godogen's graph, drawn from its source: one agent following its runtime, a build check and a
# look at the running game in rounds, and per target its own build check and delivery.
def test_godogens_graph():
    m = registry.get("godogen").manifest
    g = entry_graph.graph_object(m)
    nodes = {n["id"]: n for n in g["nodes"]}
    assert nodes["own:publish"]["label"] == "Publish its runtime"
    assert nodes["own:gate"]["label"] == "Godot build check"
    assert nodes["haskap:produces"]["label"] == "Files and Playable build"
    assert [it["title"] for it in g["flow"] if "loop" in it] == ["Rounds until it plays right"]
    csharp = entry_graph.graph_object(m, "make-game-csharp")
    assert "own:export" not in {n["id"] for n in csharp["nodes"]}
    assert any(e["from"] == "own:judge" and e["to"] == "haskap:checks"
               for e in csharp["edges"])
    for p in m.entry_points:
        g = entry_graph.graph_object(m, p.id)
        ids = {n["id"] for n in g["nodes"]}
        assert all(e["from"] in ids and e["to"] in ids for e in g["edges"]), p.id


# MLT's graph, from its brief and their own renders: the agent writes the scene
# or the project, its pinned image renders it, it is checked (MLT's length first, then a
# still looked at), and back to the agent until it looks right.
@pytest.mark.parametrize("eid,agent,steps,backs", [
    ("mlt", "editor", ["probe", "editor", "melt", "duration", "still", "judge"],
     {"melt", "duration", "judge"})])
def test_mlt_render_rounds(eid, agent, steps, backs):
    m = registry.get(eid).manifest
    assert m.graph.step_ids() == steps
    g = entry_graph.graph_object(m)
    assert [it["title"] for it in g["flow"] if "loop" in it] == ["Renders until it looks right"]
    revisions = [(e["from"], e["to"]) for e in g["edges"] if e["kind"] == "revision"]
    assert sorted(revisions) == sorted((f"own:{b}", f"own:{agent}") for b in backs)
    assert [e["label"] for e in g["edges"] if e["to"] == "haskap:checks"] == [
        "When it looks right"]
    nodes = {n["id"]: n for n in g["nodes"]}
    # MLT renders to whatever container the project asks for: its video, and its data, audio and
    # image outputs (all optional, the project decides), so the Deliverables node names them all.
    assert nodes["haskap:produces"]["label"] == "Video, Data, Audio and Image"
    assert all(e["from"] in nodes and e["to"] in nodes for e in g["edges"])
