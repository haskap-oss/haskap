# tests/ui/test_process_graph.py
# Purpose: Checks that a run's Graph is its whole process, built by harness.ui.run_graph
#   and harness.ui.process_graph.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_graph_language.py (DONE, loop_run).
#
# The Graph has the same structure as the run's preview, with what actually happened on
# it across every run of its lineage, as one connected graph.
# A loop run (finished, running, paused, blocked) draws its plan's workflow view
# (harness.ui.workflow_view): each step with how many times it was entered and its latest
# result, the moves taken drawn as taken (as many times as the audit records), the others
# as not taken, and the step it is at marked; no grid of role boxes, and no engine ending
# or verdict card (where a loop ended is said on the last step it reached).
# A resumed chain draws the work earlier runs did as done "in run ...", never "Skipped"
# or "Planned"; calls a later run took up are said to be taken up; a later run going on
# from an ending is a resume edge.
# A composed plan draws each workflow as a group with its summary and the hand-off
# between them labelled with what was handed; the final verdict is the final candidate's
# only. A resumed chain's resumption from an ending is said by its lineage line, not an
# edge (the endings are not cards).
# A run of any other plan (single or stacked) keeps its connected flow with the same
# lineage merge, and a conditional step that did not happen is joined by its plan's
# branch, not left as a box on its own.
# The records are simulated, written by the harness's own writers; no agent runs.

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.record import events
from harness.ui import composition, run_graph
from tests.support import audit_fixture as af
from tests.support import graph_world as gw
from tests.support.shots import shots_dir
from tests.ui.test_loop_handoff_ui import C2, T, _definition, composed_run

LH = ["long-horizon", "independent-review"]
DONE = [("plan", "check_plan"), ("check_plan", "increment"), ("increment", "verify"),
        ("verify", "repair"), ("repair", "verify"), ("verify", "checkpoint"),
        ("checkpoint", "final"), ("final", "done")]
GUARD = {("check_plan", "increment"): "verified", ("verify", "repair"): "repairable & repairs_left",
         ("verify", "checkpoint"): "verified", ("final", "done"): "all_required_verified",
         ("diagnose", "blocked"): "cause_tool_defect", ("blocked", "final"): "defect_fixed"}


# Writes a long-horizon loop run: its loop decisions `pairs`, with a builder call in
# each build state, then `ending`.
# Inputs: ending is a ticket outcome (with run end) when given; kind adds a loop
# outcome; after maps a state to extra records written after its build; take_ups are
# written first; start offsets the iteration numbers; live writes a heartbeat.
# Returns: the run directory.
def loop_run(root: Path, run_id: str, pairs, *, ending: str = "", kind: str = "", resumed_from: str = "",
             take_ups=(), live: bool = False, start: int = 0, after=None) -> Path:
    c = gw.Clock(datetime(2026, 10, 14, 9, 0, 0, tzinfo=UTC))
    log, run_dir = gw._start(root, run_id, _definition(LH), c,
                             **({"resumed_from": resumed_from} if resumed_from else {}))
    t = [1.0]

    # Records `e` stamped one simulated second after the previous record.
    def at(e):
        t[0] += 1
        log.record(e.model_copy(update={"ts": c(t[0])}))
    at(events.TicketValidated(ticket_id=T))
    for x in take_ups:
        at(x)
    if not resumed_from:
        at(events.LoopStarted(ticket_id=T, blueprint="long-horizon", phase_index=0, spec_sha256="e" * 64,
                              bounds={"iterations": 8}, success=["all_required_verified"],
                              scope_sha256="a" * 64, state_version=1))
    n = 0
    for k, (a, b) in enumerate(pairs):
        if a in ("plan", "increment", "repair"):
            n += 1
            at(af.role_started(builder_id="builder-a", candidate_id="candidate-a", round=n, ticket_id=T))
            at(af.role_ended(builder_id="builder-a", candidate_id="candidate-a", round=n, ticket_id=T))
        for x in (after or {}).get(a, ()):
            at(x)
        at(events.LoopDecision(ticket_id=T, blueprint="long-horizon", iteration=start + 1 + k // 4,
                               from_state=a, to_state=b, guard=GUARD.get((a, b), "else"),
                               reason=f"{a} -> {b}", state_version=2 + k))
    if kind:
        at(events.LoopOutcome(ticket_id=T, blueprint="long-horizon", kind=kind, status=ending,
                              detail="simulated", iterations=2,
                              best={"candidate_id": "candidate-a-b2", "commit": C2}, state_version=40))
    if ending:
        at(af.outcome(ending, ticket_id=T))
        at(af.run_end())
    if live:
        gw.beat(run_dir)
    return run_dir


# Returns the run's audit.jsonl records as dicts.
def _audit(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# Returns the ids of top-level cards that no edge joins to the rest (a helper card hangs
# from its lead and is not counted).
def _joined(g: dict) -> set[str]:
    ends = {x for e in g["edges"] for x in (e["from"], e["to"])}
    return {n["id"] for n in g["nodes"] if not n.get("parent") and n["id"] not in ends}


# Returns the graph's nodes keyed by id.
def _by(g: dict) -> dict[str, dict]:
    return {n["id"]: n for n in g["nodes"]}


# Returns the moves (hand-offs and revisions) between two steps of one loop, keyed by (from
# state, to state).
def _machine_edges(g: dict) -> dict[tuple[str, str], dict]:
    out = {}
    for e in g["edges"]:
        a, z = e["from"].split(":"), e["to"].split(":")
        if a[0] == z[0] == "state" and len(a) == len(z) == 3 and e["kind"] in ("handoff", "revision"):
            out[(a[2], z[2])] = e
    return out


# A finished loop run draws its connected workflow view with each audited move between two
# steps taken as many times, other moves untaken, visit counts and results per step, skipped
# and not-reached Documentation and role cards with why, context marks on the latest step,
# no ending, verdict or diagnosis card, and no group for its one workflow.
def test_a_finished_loop_run_draws_its_machine_with_the_moves_it_took(tmp_path):
    rule = events.DocumentationRule(ticket_id=T, round=2, candidate_id="candidate-a", rule="documentation-rule/1",
                                    applies=False)
    condensed = events.ContextCondensed(ticket_id=T, agent="builder-a", role="builder", conversation_id="c",
                                        runtime="codex", trigger="auto", observed_by="runtime_event")
    never = events.StageSkipped(ticket_id=T, round=2, stage="dependency_check", role="dependency_check",
                                condition="the loop did not reach a final verdict on a candidate (simulated)")
    run = loop_run(tmp_path / "runs", "run-pg-done", DONE, ending="awaiting_approval", kind="completed",
                   after={"repair": [rule, condensed], "final": [never]})
    g = run_graph.build(run)
    nodes = _by(g)
    # The plan's machine, joined end to end; no grid of role boxes beside it.
    assert not _joined(g), _joined(g)
    assert not [i for i in nodes if i.startswith("agent:builder") or i == "agent:coordinator"], list(nodes)
    # Skipped only where a record says so, with why (the Documentation rule below).
    assert [n["id"] for n in g["nodes"] if n["state"] == "skipped"] == ["state:long-horizon:repair:documentation"]
    # Each move the audit records between two drawn steps is drawn taken, as many times;
    # every other one not taken. (The repair going back to the check it came from is its way
    # in: one line.)
    took = Counter((r["from_state"], r["to_state"]) for r in _audit(run) if r["event"] == "loop_decision")
    edges = _machine_edges(g)
    for pair, e in edges.items():
        if pair in took:
            assert (e["state"], e["taken"]) == ("done", took[pair]), (pair, e)
        else:
            assert e["state"] == "untaken" and not e.get("taken"), (pair, e)
    drawn = {i.split(":")[2] for i in nodes if i.startswith("state:long-horizon:") and i.count(":") == 2}
    assert {p for p in took if set(p) <= drawn} - {("repair", "verify")} <= set(edges), (took, edges)
    # Out of the steps into what follows them (Haskap's review card; no review ran in this
    # stand-in run).
    out = {e["to"]: e["state"] for e in g["edges"] if e["from"] == "state:long-horizon:checkpoint"
           and not e["to"].startswith("state:")}
    assert out.get("verdict:reviews") == "untaken", out     # Haskap's review card
    # Each step with how many times it was entered and its latest result.
    verify = nodes["state:long-horizon:verify"]
    assert (verify["visits"], verify["state"]) == (2, "completed") and "tally" not in verify, verify
    assert verify["result"].endswith("→ Checkpoint"), verify["result"]
    assert not {"state:long-horizon:done", "state:long-horizon:diagnose", "state:long-horizon:exhausted",
                "state:long-horizon:final"} & set(nodes)
    assert nodes["state:long-horizon:increment"]["calls_list"], nodes["state:long-horizon:increment"]
    # Each card links to its Activity entries (its calls, its loop decisions), and every link resolves.
    from tests.ui.test_run_graph import _links_resolve

    assert any(lk["id"].startswith("agent:builder:") for lk in nodes["state:long-horizon:increment"]["links"])
    assert not _links_resolve(run, g)
    # The Documentation role: its rule recorded as not holding at the repair (skipped, with
    # why); after the increment nothing recorded (not reached), never a guess.
    assert nodes["state:long-horizon:repair:documentation"]["state"] == "skipped"
    assert "did not hold" in nodes["state:long-horizon:repair:documentation"]["result"]
    assert nodes["state:long-horizon:increment:documentation"]["state"] == "not_reached"
    # A role the loop never got to, recorded as skipped for that: not reached.
    assert nodes["agent:dependency-check"]["state"] == "not_reached", nodes["agent:dependency-check"]
    # The builder's context marks are on the latest state it served.
    from harness.ui import context_view as cv

    marked = [n["id"] for n in cv.annotate(g, run)["nodes"] if n.get("context")]
    assert marked == ["state:long-horizon:repair"], marked
    assert g["run"]["process"]["loop"] is True
    # One workflow is no group: it is drawn as Build's graph is.
    assert g["groups"] == [] and g["view"] == "workflow", g["groups"]
    # A step that did not happen says why on its card: not reached, or its record's reason.
    assert nodes["state:long-horizon:increment:documentation"]["line"] == "Not reached"
    assert nodes["state:long-horizon:repair:documentation"]["line"].startswith("Its rule did not hold")
    # Every move is a move (solid): none of the plan's transitions is conditional.
    assert not [e["id"] for e in g["edges"] if e.get("conditional")]


# Feeds loop_run's `after` records for a state that is visited more than once: each
# iteration returns the next batch.
# State: the batches not yet used, consumed one per visit.
class _Each:
    # Keeps the batches in order.
    def __init__(self, *batches):
        self.batches = list(batches)

    # Returns an iterator over the next batch and removes it.
    def __iter__(self):
        return iter(self.batches.pop(0))


STOPPED = "the agent stopped without reporting its work"


# Writes a loop run whose increment state is built twice (rounds 2 and 3; the plan's
# call is round 1), each build followed by a Documentation call.
# Inputs: calls gives, per build, the role's outcome and Haskap's documentation update
# outcome; an "error" outcome carries the STOPPED words.
# Returns: the run directory.
def _doc_run(root: Path, run_id: str, calls) -> Path:
    pairs = [("plan", "check_plan"), ("check_plan", "increment"), ("increment", "verify"),
             ("verify", "checkpoint"), ("checkpoint", "increment"), ("increment", "verify"),
             ("verify", "checkpoint"), ("checkpoint", "final"), ("final", "done")]

    # Returns the records of one Documentation call in round `r`: its start, its end and
    # Haskap's update.
    def doc(r, ended, update):
        kw = {"stage": "document", "role": "documentation", "builder_id": None,
              "candidate_id": "candidate-a", "round": r, "ticket_id": T}
        return [af.role_started(**kw),
                af.role_ended(**kw, outcome=ended, detail=STOPPED if ended == "error" else ""),
                events.DocumentationUpdate(ticket_id=T, round=r, candidate_id="candidate-a",
                                           outcome=update)]
    return loop_run(root, run_id, pairs, ending="awaiting_approval", kind="completed",
                    after={"increment": _Each(*(doc(r, *c) for r, c in zip(DOC_ROUNDS, calls)))})


DOC_ROUNDS = (2, 3)
DOC_CARD = "state:long-horizon:increment:documentation"


# A state built twice has one Documentation card listing both calls with their round and
# own state; a failed call (an error, or a failed update) makes the card failed with the
# call's own Activity error in its detail and the rule moved to its own field.
@pytest.mark.parametrize("calls", [(("error", "failed"), ("ok", "unchanged")),
                                   (("ok", "unchanged"), ("ok", "failed")),
                                   (("ok", "updated"), ("ok", "unchanged"))],
                         ids=["first-fails", "update-refused-later", "none-fails"])
def test_each_documentation_call_keeps_its_own_state_on_the_card(tmp_path, calls):
    from harness.specialists.documentation import RULE
    from harness.ui import reader

    run = _doc_run(tmp_path / "runs", "run-pg-docs", calls)
    g = run_graph.build(run)
    card = _by(g)[DOC_CARD]
    bad = [r for r, (ended, update) in zip(DOC_ROUNDS, calls) if ended == "error" or update == "failed"]
    assert card["calls_list"] == [
        f"This run · Documentation · round {r} · candidate-a · {'failed' if r in bad else 'ok'}"
        for r in DOC_ROUNDS], card["calls_list"]
    assert "visits_list" not in card and card["calls_title"].startswith("Each Documentation"), card
    assert card["state"] == ("failed" if bad else "completed"), card
    if bad:
        assert card["result"] == "Failed after build round " + ", ".join(map(str, bad)), card
        said = [t.get("error") or "" for t in reader.live_view(run)["timeline"]
                if t.get("role") == "documentation" and t.get("kind") == "agent" and t.get("error")]
        assert all(w.lower() in card["detail"].lower() for w in said), (said, card["detail"])
        assert card["rule"] == RULE and RULE not in card["detail"], card
    else:
        assert card["detail"] == RULE and "rule" not in card, card
    assert not _joined(g), _joined(g)


# In Chrome (desktop and phone): the failed Documentation card's details show the call's
# error in a red note, the rule separately, and the calls under the heading the server
# names.
# A screenshot when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_failed_documentation_card_shows_its_calls_error_and_names_its_calls(tmp_path, size):
    import threading
    import time

    from harness.config import load_config
    from harness.specialists.documentation import RULE
    from harness.ui import reader, server
    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    root = tmp_path / "pr" / "runs"
    run = _doc_run(root, "run-pg-docs-ui", (("error", "failed"), ("ok", "unchanged")))
    card = _by(run_graph.build(run))[DOC_CARD]
    activity = [t["error"] for t in reader.live_view(run)["timeline"]
                if t.get("role") == "documentation" and t.get("error")]
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "pr" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1440, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    try:
        signin.open_signed_in(page, base, f"/#run/{run.name}/graph", session=signin.owner_session(base))
        sel = f'#panel-graph .g-node[data-node="{DOC_CARD}"]'
        page.js(f"await until(() => document.querySelector('{sel}'), 20000);"
                f" document.querySelector('{sel}').focus(); return 1")
        page.click(sel)
        shown = page.js("""await until(() => !document.getElementById('graph-details').hidden); 
            await new Promise(r => setTimeout(r, 300));
            const p = document.getElementById('graph-details'), note = p.querySelector('[data-part=graph-detail-note]');
            const list = p.querySelector('[data-part=graph-calls-list]');
            return {note: note ? note.innerText : '', red: !!note && note.classList.contains('t-err'),
                    rule: (p.querySelector('[data-part=graph-rule]') || {}).innerText || '',
                    heading: list ? list.previousElementSibling.innerText : '',
                    calls: list ? [...list.children].map(li => li.innerText) : [],
                    moved: !!p.querySelector('[data-part=graph-visits-list]')}""")
        if (shots := shots_dir("process-graph")) is not None:
            page.shot(shots / f"graph-documentation-failed-details-{size}-standin.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert activity and shown["red"], (activity, shown)
    assert all(a.lower() in shown["note"].lower() for a in activity), (activity, shown["note"])
    assert RULE not in shown["note"] and shown["rule"] == RULE, shown
    assert shown["heading"].lower() == card["calls_title"].lower(), shown
    assert shown["calls"] == card["calls_list"] and not shown["moved"], shown


# A running loop marks its current state working and the move into it active; later
# states and the gate are still ahead.
def test_a_running_loop_marks_the_state_it_is_at_and_the_move_into_it(tmp_path):
    run = loop_run(tmp_path / "runs", "run-pg-live", DONE[:3], live=True)
    g = run_graph.build(run)
    nodes = _by(g)
    assert g["run"]["running"] is True
    here = nodes["state:long-horizon:verify"]
    assert (here["state"], here.get("current")) == ("working", True), here
    assert _machine_edges(g)[("increment", "verify")]["state"] == "active"
    # What it has not reached yet is still ahead of it.
    assert nodes["state:long-horizon:checkpoint"]["state"] == "planned"
    assert nodes["step:gate"]["state"] in ("planned", "queued"), nodes["step:gate"]
    assert not _joined(g)


# A paused loop is paused at its current state, the rest planned, and no machine state
# is drawn not reached.
def test_a_paused_loop_is_paused_where_it_stopped_and_the_rest_is_still_ahead(tmp_path):
    run = loop_run(tmp_path / "runs", "run-pg-paused", DONE[:6], ending="paused_by_owner")
    g = run_graph.build(run)
    nodes = _by(g)
    here = nodes["state:long-horizon:checkpoint"]
    assert (here["state"], here.get("current")) == ("paused", True), here
    assert nodes["state:long-horizon:final_repair"]["state"] == "planned"
    assert nodes["step:gate"]["state"] == "planned"
    assert "not_reached" not in {n["state"] for n in g["nodes"] if n["id"].startswith("state:")
                                 and n["id"].count(":") == 2}


BLOCKED = DONE[:-1] + [("final", "diagnose"), ("diagnose", "blocked")]


# A blocked loop says on the last step it reached that it ended blocked there; the final
# checks and your approval are not reached; no ending, verdict or diagnosis card.
def test_a_blocked_loop_shows_where_it_was_blocked(tmp_path):
    run = loop_run(tmp_path / "runs", "run-pg-blocked", BLOCKED, ending="blocked_external",
                   kind="external_blocker")
    g = run_graph.build(run)
    nodes = _by(g)
    last = nodes["state:long-horizon:checkpoint"]
    assert last["line"] == "Ended: Blocked" and last["result"].startswith("The workflow ended after this step: blocked"), last
    assert not {"state:long-horizon:blocked", "state:long-horizon:diagnose", "state:long-horizon:final",
                "state:long-horizon:done"} & set(nodes)
    assert nodes["step:gate"]["state"] == "not_reached", nodes["step:gate"]
    assert not _joined(g)


# Writes a blocked loop run and a later run resumed from it that takes up its three
# builder calls and finishes.
# Returns: (origin run directory, later run directory).
def _resumed_chain(root: Path) -> tuple[Path, Path]:
    origin = loop_run(root, "run-pg-origin", BLOCKED, ending="blocked_external", kind="external_blocker")
    take = [events.ResumeTakeUp(kind="answer", origin_run_id=origin.name, ticket_id=T, stage="build",
                                agent_role="builder", builder_id="builder-a",
                                detail=f"Taken up from {origin.name}: the '{s}' step's builder call finished "
                                       "there; it is not made again (simulated).")
            for s in ("plan", "increment", "repair")]
    later = loop_run(root, "run-pg-later", [("blocked", "final"), ("final", "done")], ending="awaiting_approval",
                     kind="completed", resumed_from=origin.name, take_ups=take, start=2)
    return origin, later


# The later run's graph draws the origin's steps as done in the origin run, its take-ups
# as taken up, its lineage, and nothing skipped or planned.
def test_a_resumed_chain_shows_the_earlier_runs_work_as_done_there_never_skipped(tmp_path):
    origin, later = _resumed_chain(tmp_path / "runs")
    g = run_graph.build(later)
    nodes = _by(g)
    short = origin.name.removeprefix("run-")[:6]
    for s in ("plan", "check_plan", "increment", "verify", "repair", "checkpoint"):
        n = nodes[f"state:long-horizon:{s}"]
        assert n["state"] in ("completed", "warning"), (s, n["state"])
        assert n["in_run"]["short"] == short and short in n["line"], (s, n)
    # The calls this run took up are said taken up, from where.
    for s in ("plan", "increment", "repair"):
        assert nodes[f"state:long-horizon:{s}"]["taken_up"]["from"] == short, s
    # Its ending and the later run's resumption from it are not cards (the lineage says them).
    assert not [e for e in g["edges"] if e["kind"] == "resume"]
    # The earlier run's Activity entries are its own: none linked from this run's graph.
    from tests.ui.test_run_graph import _links_resolve

    assert not _links_resolve(later, g)
    # Nothing that ran anywhere in the chain reads skipped or planned.
    assert not [n["id"] for n in g["nodes"] if n["state"] in ("skipped", "planned")]
    assert not _joined(g)
    assert g["run"]["process"]["lineage"] == [short, later.name.removeprefix("run-")[:6]]


# A composed run draws each loop workflow as a group with its summary, the hand-off into
# Refine against a rubric's candidate input card labelled with the handed candidate, and
# every machine move counted as the audit records it.
def test_a_composed_run_draws_each_workflow_as_a_group_with_what_was_handed(tmp_path):
    run = composed_run(tmp_path / "runs")
    g = run_graph.build(run)
    groups = {x["id"]: x for x in g["groups"]}
    assert [x["blueprint"] for x in g["groups"] if x["kind"] == "loop"] == ["long-horizon", "quality-refinement"]
    lh, qr = groups["group:long-horizon"], groups["group:quality-refinement"]
    # No open or folded default in the data: the page shows every step first.
    assert not [x for x in g["groups"] if "expanded" in x]
    assert lh["summary"].startswith("Completed, handed on · 2 iterations · best candidate-a-b2"), lh
    assert qr["summary"].startswith("Completed · ") and qr["state"] == "completed", qr
    assert set(lh["nodes"]) >= {"state:long-horizon:plan", "state:long-horizon:checkpoint"}
    # The hand-off: from its last step into Refine against a rubric's input card (where its
    # workflow draws what it uses), which says what was handed; on from it to its first state.
    hand = next(e for e in g["edges"] if e["from"] == "state:long-horizon:checkpoint"
                and e["to"] == "io:quality-refinement:in:candidate")
    assert hand["state"] == "done" and hand["handed"]["label"] == f"candidate-a-b2 ({C2[:7]})", hand
    assert hand["title"].startswith("Handed candidate candidate-a-b2"), hand
    card = _by(g)["io:quality-refinement:in:candidate"]
    assert (card["state"], card["line"], card["label"]) == ("completed", f"candidate-a-b2 ({C2[:7]})", "Candidate")
    assert card["row"] == "row:quality-refinement:uses" and card["id"] in qr["nodes"]
    on = next(e for e in g["edges"] if e["from"] == card["id"])
    assert (on["to"], on["state"]) == ("state:quality-refinement:produce", "done")
    assert not _joined(g)
    took = Counter((r["blueprint"], r["from_state"], r["to_state"]) for r in _audit(run)
                   if r["event"] == "loop_decision")
    for e in g["edges"]:
        a, z = e["from"].split(":"), e["to"].split(":")
        if e["kind"] in ("handoff", "revision") and a[0] == z[0] == "state" and len(a) == len(z) == 3 \
                and a[1] == z[1]:
            assert e.get("taken", 0) == took.get((a[1], a[2], z[2]), 0), e


# With two passes through the verdict (the browser check failed on the first candidate
# and passed on the revised one), the phase's verdict line reports the second pass only.
def test_the_final_verdict_is_the_final_candidates_only(tmp_path):
    run = tmp_path / "runs" / "run-pg-verdict"
    run.mkdir(parents=True)
    rows = [{"event": "run_start", "run_id": run.name},
            {"event": "loop_started", "blueprint": "quality-refinement"}]

    # Returns the records of one pass through the verdict: the move into it, the browser
    # check, a review verdict and the gate.
    def judge(outcome, verdict):
        return [{"event": "loop_decision", "blueprint": "quality-refinement", "iteration": 1,
                 "from_state": "confirm", "to_state": "final"},
                {"event": "specialist_checked", "role": "browser_acceptance", "outcome": outcome},
                {"event": "verdict", "role": "security_reviewer", "verdict": verdict, "round": 1},
                {"event": "gate", "passed": outcome == "passed", "failures": [] if outcome == "passed"
                 else ["check:browser acceptance"]}]
    rows += judge("failed", "block")
    rows += [{"event": "loop_decision", "blueprint": "quality-refinement", "iteration": 2,
              "from_state": "final", "to_state": "revise"}]
    rows += judge("passed", "pass")
    rows += [{"event": "loop_decision", "blueprint": "quality-refinement", "iteration": 2,
              "from_state": "final", "to_state": "done"},
             # A record after the verdict state was left is not the verdict's.
             {"event": "stage_skipped", "stage": "dependency_check", "role": "dependency_check"}]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    got = composition.read(run, workflow=_definition())
    [qr] = [p for p in got["phases"] if p["blueprint"] == "quality-refinement"]
    assert qr["verdict"] == ["1 review passed", "Browser acceptance: passed", "final checks passed"], qr


# A single run of another plan stays connected, with the escalation summary that did not
# happen joined by untaken edges and no lineage block.
def test_a_single_run_of_another_plan_keeps_its_connected_flow(tmp_path):
    run = gw.completed_run(tmp_path / "runs")
    g = run_graph.build(run)
    nodes = _by(g)
    # The escalation summary did not happen: joined by its plan's branch, not taken.
    assert not _joined(g), _joined(g)
    esc = [e for e in g["edges"] if e["to"] == "agent:escalation"]
    assert esc and all(e["state"] == "untaken" for e in esc), esc
    assert nodes["agent:builder-a"]["state"] == "completed" and "in_run" not in nodes["agent:builder-a"]
    assert "process" not in g["run"]


# Writes a run that continues a finished one for one small change: research and tests
# taken up from the origin, the build, the reviews and the final checks made again.
# Returns: the run directory.
def follow_up(root: Path, origin: Path) -> Path:
    c = gw.Clock(datetime(2026, 10, 11, 9, 0, 0, tzinfo=UTC))
    log, run_dir = gw._start(root, "run-graph-change", gw.team(), c, resumed_from=origin.name)

    # Records `e` at simulated time `t`.
    def at(t, e):
        log.record(e.model_copy(update={"ts": c(t)}))
    at(0.1, events.RunResumed(resumed_from=origin.name, conversations="copied", detail="continued (simulated)"))
    at(1, events.TicketValidated(ticket_id=T))
    for t, (stage, role) in enumerate((("compare", "rnd_compare"), ("test_design", "test_engineer"))):
        at(2 + t, events.ResumeTakeUp(kind="answer", origin_run_id=origin.name, ticket_id=T, stage=stage,
                                      agent_role=role, detail=f"Taken up from {origin.name}: its answer is "
                                                              "kept, not asked again (simulated)."))
        at(2.5 + t, events.StageSkipped(stage=stage, role=role, condition=f"taken up from {origin.name}",
                                        ticket_id=T, round=0))
    at(10, af.round_start(2))
    at(11, af.role_started(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=2))
    at(80, af.role_ended(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=2))
    at(81, af.build(builder_id=gw.BUILDER_ID, candidate_id="candidate-a", round=2, model=gw.CLAUDE["model"],
                    family="anthropic"))
    for role, t in (("security_reviewer", 90), ("architecture_reviewer", 95)):
        at(t, af.role_started(stage="review", role=role, builder_id=None, candidate_id="candidate-a", round=2))
        at(t + 2, af.role_ended(stage="review", role=role, builder_id=None, candidate_id="candidate-a", round=2))
        at(t + 3, af.verdict(role=role, verdict="pass", round=2))
    at(120, events.Gate(ticket_id=T, round=2, branch="b1", passed=False, failures=["human_approval"],
                        findings=[]))
    at(121, af.outcome("awaiting_approval", rounds_used=2))
    at(122, af.run_end())
    return run_dir


# A follow-up of finished work draws the origin's research and tests as done in that run
# and taken up, its own build and checks as this run's, nothing skipped or planned, and
# its hand-offs done.
def test_a_follow_up_of_finished_work_shows_the_whole_graph(tmp_path):
    root = tmp_path / "runs"
    origin = gw.completed_run(root)
    run = follow_up(root, origin)
    grid = _by(run_graph.grid(run))
    # Its own records alone call the research and the tests skipped.
    assert grid["agent:research"]["state"] == "skipped" and grid["agent:test-engineer"]["state"] == "skipped"
    g = run_graph.build(run)
    nodes = _by(g)
    short = origin.name.removeprefix("run-")[:6]
    for nid in ("agent:research", "agent:test-engineer"):
        n = nodes[nid]
        assert n["state"] == "completed" and n["in_run"]["short"] == short, n
        assert n["taken_up"]["from"] == short and "taken up" in n["detail"].lower(), n
    assert nodes["agent:builder-a"]["state"] == "completed" and "in_run" not in nodes["agent:builder-a"]
    # The final checks and your approval are about this run's change, never the earlier run's.
    assert not [x for x in ("step:gate", "step:approve") if "in_run" in nodes[x]], nodes["step:approve"]
    assert not [n["id"] for n in g["nodes"] if n["state"] in ("skipped", "planned")
                and n["kind"] in ("agent", "check")], [(n["id"], n["state"]) for n in g["nodes"]]
    assert not _joined(g), _joined(g)
    # The handoffs between work done in either run are drawn done.
    into = next(e for e in g["edges"] if e["from"] == "agent:research" and e["to"] == "agent:test-engineer")
    assert into["state"] == "done", into
    assert g["run"]["process"]["lineage"] == [short, "graph-"]


from tests.planning.test_blueprints import (
    _definition as _stack_definition,
)
from tests.planning.test_blueprints import world  # noqa: F401 - the fixed team


# A stacked plan of research, tests, build and reviews draws a connected flow, and a run
# resumed from it draws the earlier run's research and tests as done there.
def test_a_stacked_run_of_other_workflows_keeps_its_connected_flow(world, tmp_path):  # noqa: F811
    d = _stack_definition(world, ["prepare", "test-design", "implement", "independent-review"])
    assert not d["stack"]["plan"].get("phases")
    root = tmp_path / "runs"
    c = gw.Clock(datetime(2026, 10, 12, 9, 0, 0, tzinfo=UTC))
    log, origin = gw._start(root, "run-pg-stack", d, c)
    builder = next(s["id"] for s in d["slots"] if s["role"] == "builder")
    t = [1.0]

    # Records `e` in log `lg`, one simulated second after the previous record.
    def at(lg, e):
        t[0] += 1
        lg.record(e.model_copy(update={"ts": c(t[0])}))
    at(log, events.TicketValidated(ticket_id=T))
    for stage, role in (("compare", "rnd_compare"), ("test_design", "test_engineer")):
        at(log, af.role_started(stage=stage, role=role, ticket_id=None, builder_id=None, round=None))
        at(log, af.role_ended(stage=stage, role=role, ticket_id=None, builder_id=None, round=None))
    at(log, af.outcome("paused_by_owner"))
    at(log, af.run_end())
    g = run_graph.build(origin)
    assert not _joined(g), _joined(g)
    assert {n["owner"] for n in g["nodes"] if n.get("owner")} >= {"prepare", "test-design"}
    # Resumed: the research and the tests are the earlier run's, done there.
    log2, later = gw._start(root, "run-pg-stack-2", d, c, resumed_from=origin.name)
    at(log2, events.TicketValidated(ticket_id=T))
    at(log2, af.round_start(1))
    at(log2, af.role_started(builder_id=builder, candidate_id="candidate-a", round=1))
    gw.beat(later)
    g = run_graph.build(later)
    nodes = _by(g)
    short = origin.name.removeprefix("run-")[:6]
    research = next(n for n in g["nodes"] if n.get("role") == "rnd_compare" and not n.get("parent"))
    tests_ = next(n for n in g["nodes"] if n.get("role") == "test_engineer")
    for n in (research, tests_):
        assert n["state"] == "completed" and n["in_run"]["short"] == short, n
    assert nodes[f"agent:{builder}"]["state"] == "working"
    assert not _joined(g), _joined(g)
