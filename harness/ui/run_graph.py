# harness/ui/run_graph.py
# Purpose: Builds a run's graph (agents, handoffs, states) from its records, and the planned graph of a definition.
# Used by: harness.ui.server, harness.ui.plan_preview, harness.ui.review_graph,
#   harness.ui.process_graph, harness.ui.blueprint_graph, and 3 other modules.
#
# A run as a graph: who worked, who handed what to whom, and where it stands. The run
# page's Graph view (harness/ui/page/graph.js) draws what this returns for GET
# /api/run/<id>/graph. Everything comes from the run's own records: the team it was
# started with (workflow.json: steps, slots and parameters.agents), drawn as planned
# until a record says an agent started; the audit log (role_started/role_ended,
# call_dispatched, plan_call and call_charged for each call's model, connection and
# requests, chain_transition, account_wait, verdicts, builds, the coordinator's
# decision, checks, the gate, and how the run ended); the delegation tree for helpers
# (reader.delegation_view); spans.jsonl for each invocation's tool calls; and
# run_start.resumed_from for the runs it continues.
# build() then draws the whole process across those runs (harness.ui.process_graph),
# marks results the current rules read differently (harness.ui.reassessed_view) and
# where the candidate stands (harness.ui.standing). plan_graph() builds the same model
# from a compiled definition alone, with planned states only.
# Nothing is inferred beyond those records: an agent with no role_started is planned
# (or, once the run has ended, not reached), and a catalogue role not in the run's team
# does not appear. Every node keeps links to the Activity entries it came from (the ids
# story.timeline gives them). "version" is a digest of the whole answer; the page sends
# it back as If-None-Match and is answered 304 while nothing changed. Read only.

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import re
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from harness.record import events
from harness.record.jsonl import read_jsonl

# The node states the answer's "states" table serves, and how each is said beside it
# (STATE_LABEL also says "refused", a helper's state, which STATES leaves out).
STATES = ("planned", "queued", "working", "waiting", "paused", "completed", "blocked", "failed",
          "warning", "interrupted", "stopped", "skipped", "not_reached", "not_applicable")
# "skipped" is said only where the run recorded the skip (its reason is on the
# node); a step with no record of running is "not reached", never "not needed".
STATE_LABEL = {
    "planned": "Planned", "queued": "Queued", "working": "Working", "waiting": "Waiting",
    "paused": "Paused, work saved", "completed": "Completed", "blocked": "Finished: blocked",
    "failed": "Failed", "interrupted": "Interrupted", "stopped": "Stopped",
    "skipped": "Skipped", "not_reached": "Not reached",
    # A step a historical record cannot take (its approval): neither waiting nor skipped.
    "not_applicable": "Not applicable",
    # A helper the delegation limits refused: asked for, never started.
    "refused": "Refused",
    # A finished check whose result is not a pass (harness.ui.execution).
    "warning": "Finished: not a pass",
}
# Which state wins when one node stands for several invocations at once
# (a reviewer reviewing two candidates): the one a person must see first.
_PRIORITY = ("working", "waiting", "queued", "interrupted", "paused", "failed", "blocked",
             "warning", "stopped", "refused", "completed", "skipped", "not_applicable",
             "not_reached", "planned")
# The execution model's words for a state, as the graph says them.
_EX_STATE = {"running": "working", "waiting": "waiting", "completed": "completed",
             "blocked": "blocked", "failed": "failed", "paused": "paused",
             "interrupted": "interrupted", "not_reached": "not_reached", "skipped": "skipped",
             "planned": "planned", "warning": "warning", "not_applicable": "not_applicable"}


# A run rule's words (the plan's ``when``), as a branch's label and as the few
# words a card has room for: (words in the rule, branch label, card tag).
_RULE_WORDS = (
    ("not exactly one candidate is eligible", "Unless exactly one is eligible", "Unless one eligible"),
    ("not eligible", "If the candidate is not eligible", "If not eligible"),
    ("tests passed", "If its tests passed", "If tests passed"),
    ("dependency manifest", "If a dependency manifest changed", "If deps changed"),
    ("final checks pass", "If the final checks pass", "If checks pass"),
    ("without a change", "If it stops without a change", "If no change"),
)


# Returns a step's run rule (the plan's "when") as the few words a branch is labelled
# with, or with tag=True as fits on its card (at most 18 characters); the whole rule
# stays in the node's details.
def short_rule(rule: str, *, tag: bool = False) -> str:
    r = re.sub(r"\s+", " ", _s(rule)).strip()
    low = r.lower()
    for words, short, card in _RULE_WORDS:
        if words in low:
            return card if tag else short
    first = r.split(". ")[0].rstrip(".")
    cap = 18 if tag else 40
    return first if len(first) <= cap else first[:cap - 1].rstrip() + "…"

# How a run's recorded status reads as the graph's phase (and its tone).
_RUN_PHASE = {
    "running": "running",
    "awaiting_approval": "waiting", "spec_paused": "waiting",
    "ready_for_pr": "completed", "no_change_needed": "completed", "report_ready": "completed",
    "spec_ticket_written": "completed",
    # Haskap would not write the task: an ending, not a fault.
    "spec_refused": "ended",
    "paused_limit": "paused", "paused_budget": "paused", "escalated_request_bound": "paused",
    "escalated_deadline": "paused",
    "interrupted": "stopped", "spec_interrupted": "stopped",
    "escalated_gate": "ended", "escalated_round_cap": "ended", "escalated_undecided": "ended",
    "escalated_no_valid_branch": "ended",
    # A loop's own endings.
    "paused_by_owner": "paused", "target_unmet": "ended", "blocked_external": "ended",
}

# The engine role a saved slot's ``role`` names (a version 2 definition uses
# its own words for some roles).
_ENGINE_ROLE = {"implementation": "builder", "research": "rnd_compare",
                "coordination": "synthesizer", "security_review": "security_reviewer",
                "architecture_review": "architecture_reviewer"}

# Each step of a definition as the stage a person reads, by its id.
_GROUP_LABEL = {
    "ticket": "Task", "compare": "Research", "research": "Research", "test_design": "Tests",
    "build": "Build", "document": "Documentation", "checks": "Checks",
    "acceptance": "Acceptance and inspection",
    "inspection": "Acceptance and inspection", "review": "Review", "decide": "Coordination",
    "deps": "Final checks", "gate": "Final checks", "approve": "Your decision",
    "app": "Application", "report": "Report",
    "read": "Your decision",
}
# Steps that are no agent's: what they are called on their node.
_CHECK_LABEL = {
    "ticket": "Task checked", "checks": "Tests and checks", "gate": "Final checks",
    "deps": "Dependency check", "approve": "Your approval", "app": "Application started",
    "report": "Report written", "read": "You read the report",
}
# A role with no step of its own in the definition: the stage it belongs to.
_ROLE_GROUP = {"spec": "ticket", "planner": "ticket", "rnd_compare": "compare",
               "test_engineer": "test_design", "builder": "build",
               "security_reviewer": "review", "architecture_reviewer": "review",
               "synthesizer": "decide", "dependency_check": "deps", "escalation": "gate",
               "browser_acceptance": "acceptance", "visual_inspector": "inspection",
               "documentation": "document"}
# What each role is asked to do, as the node's assignment when no record says more.
_ROLE_TASK = {
    "rnd_compare": "Research the task and propose approaches for the builders.",
    "test_engineer": "Write acceptance tests for the task before anything is built.",
    "builder": "Build the change in its own working copy.",
    "security_reviewer": "Review each candidate for security problems.",
    "architecture_reviewer": "Review each candidate's design and correctness.",
    "synthesizer": "Weigh the reviews and decide: select a change, or ask for another round.",
    "dependency_check": "Check new or changed dependencies, when a change adds any.",
    "escalation": "Summarise the run's decisions when it ends without an approved change.",
    "browser_acceptance": "Run the acceptance journey in a browser.",
    "visual_inspector": "Inspect the change's screens.",
    "planner": "Split the objective into tasks.",
    "documentation": ("Update the project's Markdown documentation to match each change, when "
                      "the documentation rule holds; Haskap checks its links and file "
                      "references and runs its examples that are safe to run."),
}
# How a helper's recorded status reads as a node state.
_HELPER_STATE = {"requested": "queued", "queued": "queued", "admitted": "working",
                 "running": "working", "done": "completed", "replayed": "completed",
                 "failed": "failed", "refused": "refused", "cancelled": "stopped",
                 "interrupted": "stopped", "resumable": "paused", "dormant": "planned"}
_ENDED_OUTCOME = {"ok": "completed", "replayed": "completed", "error": "failed",
                  "stuck": "failed", "interrupted": "stopped", "paused": "paused",
                  "handed_off": "completed"}


# Returns: True when blueprint x is a part of a workflow no plan lists as a workflow
#   (harness.workflow.blueprints.hidden_part); False when the library cannot be read.
def _hidden_part(x: Any) -> bool:
    from harness.workflow import blueprints as bp

    try:
        return bp.hidden_part(x)
    except Exception:  # noqa: BLE001 - a graph is drawn whatever the library's state
        return False


# Returns v as text (an enum's value), "" for None, cut to cap characters when cap is given.
def _s(v: Any, cap: int = 0) -> str:
    out = "" if v is None else str(getattr(v, "value", v))
    return out[:cap] if cap else out


# Returns an event's ts as ISO text ("" when it has none).
def _ts(e: Any) -> str:
    t = getattr(e, "ts", None)
    return t.isoformat() if isinstance(t, datetime) else _s(t)


# Returns the seconds from ISO time a to b (never negative), or None when either does not parse.
def _seconds(a: str, b: str) -> float | None:
    try:
        return max(0.0, (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds())
    except (TypeError, ValueError):
        return None


# Returns a failed build's tests by what was due (due_view.build_tests) as (words,
# tone), or None when that cannot be said (errors are swallowed).
def _due_build(run_dir: Path, e) -> tuple[str, str] | None:
    from harness.ui import due_view

    try:
        return due_view.build_tests(run_dir, e.ts.isoformat(), list(e.failing_tests))
    except Exception:  # noqa: BLE001 - the build's own words, never a failed graph
        return None


# Returns a milestone loop's test record in words by what was due (due_view.words).
def due_words(rec: dict) -> str:
    from harness.ui import due_view

    return due_view.words(rec)


# Returns a snake_case key as words. It avoids str.replace because the UI's read-only
# AST test takes any .replace() call for Path.replace.
def _words(key: str) -> str:
    return " ".join(_s(key).split("_"))


# Returns: "<n> <word>", with "s" added to word unless n is 1.
def _counted(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# Returns text on one line, cut to cap characters with an ellipsis.
def _short(text: Any, cap: int = 160) -> str:
    out = re.sub(r"\s+", " ", _s(text)).strip()
    return out if len(out) <= cap else out[:cap - 1].rstrip() + "…"


# --------------------------------------------------------------------- names

# Names models and connections as their cards do, and agents as the run's report does
# (troubleshooting.AgentIds over the run's audit and saved definition). When the ids
# cannot be built every lookup falls back to the raw id.
class _Names:
    # Builds the agent-id table from the raw audit and saved definition (None on any error).
    def __init__(self, raw: list[dict], saved: dict | None) -> None:
        from harness.record import jsonl
        from harness.ui import run_troubleshooting as ts

        self.ts = ts
        try:
            self.ids = ts.AgentIds(ts.Audit(jsonl.Tolerant(raw, [], [])), saved)
        except Exception:  # noqa: BLE001 - names are a courtesy; ids stand in
            self.ids = None

    # Returns {"ref", "name"} for a model reference ({} for none); the name falls back to the
    # part after "/".
    def model(self, ref: str) -> dict:
        if not ref:
            return {}
        from harness.workflow import resolve

        try:
            name = resolve.model_name(ref)
        except Exception:  # noqa: BLE001
            name = ref.split("/", 1)[-1]
        return {"ref": ref, "name": name}

    # Returns {"id", "name", "kind"} for a route ({} for none); kind is "unknown" when the
    # chain module cannot tell.
    def connection(self, route: str) -> dict:
        if not route:
            return {}
        from harness.agents import chain as chain_mod

        try:
            kind = chain_mod.kind_of(route)
        except Exception:  # noqa: BLE001
            kind = "unknown"
        return {"id": route, "name": self.ts.connection_of(route), "kind": kind}

    # Returns an agent id's report label, else fallback, else a prettified id.
    def agent(self, aid: str, fallback: str = "") -> str:
        if self.ids is not None and aid:
            with contextlib.suppress(Exception):
                return self.ids.label(aid) or fallback or aid
        return fallback or self.ts._pretty(aid)

    # Returns value with agent ids replaced by their labels (AgentIds.text), cut to cap.
    def text(self, value: Any, cap: int = 600) -> str:
        if self.ids is None:
            return _s(value, cap)
        try:
            return self.ids.text(value, cap=cap)
        except Exception:  # noqa: BLE001
            return _s(value, cap)


# --------------------------------------------------------------------- plan

# Lays the definition's steps out as rows top to bottom: a step's row is one below the
# deepest step it waits for, a loop's steps take their own rows inside it, and
# neighbouring rows of the same stage share one.
# Returns: [{"id", "label", "steps", "within"}].
def _rows(steps: list[dict]) -> list[dict]:
    by_id = {s.get("id"): s for s in steps if s.get("id")}
    top = [s for s in steps if not s.get("within")]
    inner: dict[str, list[dict]] = {}
    for s in steps:
        if s.get("within"):
            inner.setdefault(s["within"], []).append(s)

    # Returns each step's depth within group (0 without predecessors; cycles count as 0).
    def depths(group: list[dict]) -> dict[str, int]:
        ids = {s["id"] for s in group}
        out: dict[str, int] = {}

        # Returns the depth of step sid, memoised in out.
        def d(sid: str, seen: frozenset = frozenset()) -> int:
            if sid in out:
                return out[sid]
            if sid in seen:
                return 0
            s = by_id.get(sid) or {}
            before = [a for a in s.get("after") or [] if a in ids]
            v = 0 if not before else 1 + max(d(a, seen | {sid}) for a in before)
            out[sid] = v
            return v
        for s in group:
            d(s["id"])
        return out

    rows: list[dict] = []
    top_depth = depths(top)
    for level in sorted(set(top_depth.values())):
        here = [s for s in top if top_depth[s["id"]] == level]
        loops = [s for s in here if s.get("kind") == "loop"]
        plain = [s for s in here if s.get("kind") != "loop"]
        if plain:
            rows.append({"steps": [s["id"] for s in plain], "within": ""})
        for lp in loops:
            group = inner.get(lp["id"], [])
            dd = depths(group)
            for lv in sorted(set(dd.values())):
                rows.append({"steps": [s["id"] for s in group if dd[s["id"]] == lv],
                             "within": lp["id"]})
    merged: list[dict] = []
    for r in rows:
        label = _GROUP_LABEL.get(r["steps"][0], _words(r["steps"][0]).capitalize())
        if merged and merged[-1]["label"] == label and merged[-1]["within"] == r["within"]:
            merged[-1]["steps"] += r["steps"]
            continue
        merged.append({"id": "row:" + r["steps"][0], "label": label, **r})
    for r in merged:
        r["label"] = _held_label(r["steps"], r["label"])
    return merged


# A row of the shared acceptance-and-inspection stage, named by what it holds:
# browser acceptance alone is not "and inspection".
_ONLY_LABEL = {"acceptance": "Acceptance", "inspection": "Visual inspection"}


# Returns a row's label for the one acceptance or inspection step it holds alone, else label.
def _held_label(steps: list[str], label: str) -> str:
    held = {s for s in steps if s in _ONLY_LABEL}
    return _ONLY_LABEL[next(iter(held))] if len(held) == 1 and set(steps) <= set(_ONLY_LABEL) \
        else label


# Returns the default definition's steps (definition.STEPS) without labels, for a run
# that saved none.
def _default_steps() -> list[dict]:
    from harness.workflow import definition as wf

    return [{k: v for k, v in s.items() if k != "label"} for s in wf.STEPS]


# ------------------------------------------------------------------ the build

# Returns a handoff's state from the states of the work at its two ends: "active" into
# working work, "done" into waiting or queued work, "planned" when either end did not
# run, else "done".
def _edge_state(s: str, t: str) -> str:
    if t == "working":
        return "active"
    if t in ("waiting", "queued"):
        return "done"            # asked for, and not working yet
    if t in ("planned", "not_reached", "skipped", "not_applicable") or \
            s in ("planned", "not_reached", "skipped", "not_applicable"):
        return "planned"
    return "done"


_QUESTION = re.compile(r"^Question (Q[\w.-]+): (.+)$", re.MULTILINE)


# Returns (id, text) of the question a loop helper was given, read from its brief
# (loop/briefs/<sha>.txt, sha being 64 hex digits); ("", "") when not found. A brief
# that is a symlink is not read.
def _question(run_dir: Path, sha: str) -> tuple[str, str]:
    if not re.fullmatch(r"[0-9a-f]{64}", sha or ""):
        return "", ""
    path = Path(run_dir) / "loop" / "briefs" / f"{sha}.txt"
    try:
        # Never follow a link out of the run's folder.
        if path.is_symlink():
            return "", ""
        m = _QUESTION.search(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return "", ""
    return (m.group(1), _short(m.group(2), 300)) if m else ("", "")


# One agent invocation: a role_started and what followed it (end, outcome, model,
# route, requests, tool calls, waiting, result and its structured "claim").
class _Inv:
    __slots__ = (
        "agent_id",
        "answered",
        "baseline",
        "builder_id",
        "call_id",
        "candidate_id",
        "claim",
        "detail",
        "end",
        "end_index",
        "index",
        "key",
        "link",
        "model",
        "outcome",
        "planned_model",
        "planned_route",
        "requests",
        "result",
        "result_tone",
        "role",
        "round",
        "route",
        "start",
        "superseded",
        "tool_calls",
        "waiting",
    )

    # Starts an invocation from its role_started record e at audit index index; key is its
    # Activity identity (role, builder id, candidate id, round, n).
    def __init__(self, key: tuple, e: events.RoleStarted, index: int) -> None:
        self.key = key
        self.link = "agent:" + ":".join(str(x) for x in key)
        self.role, self.builder_id = e.role.value, e.builder_id or ""
        self.candidate_id, self.round = e.candidate_id or "", int(e.round or 0)
        self.start, self.end = _ts(e), ""
        self.outcome = self.detail = self.model = self.route = self.call_id = self.agent_id = ""
        self.requests: int | None = None
        self.tool_calls = 0
        self.waiting = ""
        self.superseded = False
        self.result = self.result_tone = ""
        # A browser check's comparison with the original code, in a few words:
        # its card's details only, never the card face (harness.specialists.baseline).
        self.baseline = ""
        # What its result says, as structure (``claim``): read by
        # harness.record.claims against the records, beside the words.
        self.claim: dict = {}
        self.index = index
        self.planned_model = self.planned_route = ""
        self.end_index = -1
        self.answered = False          # its call's record (plan_call) is in


_UNKNOWN = object()


# Returns a check's result as structure: role, round, candidate, revision, status, time
# and the run that made it.
def _check_claim(e, run_id: str) -> dict:
    return {"kind": "check", "role": _s(getattr(e.role, "value", e.role)),
            "round": int(e.round or 0), "candidate_id": _s(e.candidate_id),
            "revision": _s(e.revision), "status": _s(e.outcome), "at": e.ts.isoformat(),
            "run": run_id}


# Returns a dependency check's result as structure (round, candidate and
# dependency_status.of_record).
def _dependency_claim(e) -> dict:
    from harness.decide.checks import dependency_status

    return {"kind": "dependency", "round": int(getattr(e, "round", 0) or 0),
            "candidate_id": _s(getattr(e, "candidate_id", "")),
            "dependency_status": dependency_status.of_record(e)}


# Builds the graph of the run at run_dir from its records.
# Inputs: destination is where it would publish (UIState.destination_of; None when it
#   has no GitHub origin), used to say whether approval is what it waits for; unknown
#   when not given.
# Returns: grid() drawn as the whole process across the runs it continues
#   (process_graph.apply), with re-assessed results and the candidate's standing
#   marked, a request-limit pause said without an earlier record's counts at the pause
#   (pause_words.timeless), and "version" set (restamp).
def build(run_dir: Path, *, destination: object = _UNKNOWN) -> dict:
    from harness.ui import process_graph, reader

    run_dir = Path(run_dir)
    raw = reader._raw_audit(run_dir)
    out = grid(run_dir, destination=destination, raw=raw)
    # A recorded result the current rules read differently, marked on its
    # cards (harness.ui.reassessed_view).
    from harness.ui import pause_words, reassessed_view, standing

    # And where its candidate stands, as every page says it (harness.ui.standing).
    return restamp(pause_words.timeless(standing.apply_graph(reassessed_view.apply_graph(
        process_graph.apply(out, run_dir, raw), run_dir), run_dir,
        destination=reader.UNKNOWN_DESTINATION if destination is _UNKNOWN else destination)))


# Builds the run's own cards and handoffs from its records alone, with its blueprints'
# owners and delegation requirements (blueprint_graph.run_decorate).
# Inputs: raw is the raw audit rows when the caller has read them already.
# Side effects: Sets the troubleshooting.SIGNED_IN context variable for the duration of
#   the build only.
def grid(run_dir: Path, *, destination: object = _UNKNOWN, raw: list[dict] | None = None) -> dict:
    from harness.ui import reader
    from harness.ui import run_troubleshooting as ts

    run_dir = Path(run_dir)
    raw = reader._raw_audit(run_dir) if raw is None else raw
    token = ts.SIGNED_IN.set(ts.signed_in_routes(raw))
    try:
        out = _Builder(run_dir, raw, reader.UNKNOWN_DESTINATION if destination is _UNKNOWN
                       else destination).build()
    finally:
        ts.SIGNED_IN.reset(token)
    # Its blueprints: owners, Haskap's gates, and each delegation requirement
    # Haskap checked, on its lead (harness.ui.blueprint_graph).
    from harness.ui import blueprint_graph

    return blueprint_graph.run_decorate(out, run_dir, raw)


# Sets graph["version"] to a digest of the whole answer as served; called again after
# anything annotates the graph, so a changed annotation is a changed version.
# Returns: the same graph.
def restamp(graph: dict) -> dict:
    graph.pop("version", None)
    graph["version"] = hashlib.sha256(json.dumps(graph, sort_keys=True, default=str)
                                      .encode()).hexdigest()[:20]
    return graph


# How a Task Planner run's ending reads on the planner's card and on the
# task it writes: (planner state, planner result, task state, task result).
_SPEC_ENDS = {
    "spec_ticket_written": ("completed", "Wrote the task", "completed", "Written"),
    "spec_paused": ("waiting", "Waiting for your answer", "not_reached", ""),
    "spec_refused": ("blocked", "Refused the request", "skipped", "No task was written"),
    "spec_no_ticket": ("failed", "Ended without a task", "skipped", "No task was written"),
    "spec_interrupted": ("stopped", "Stopped", "skipped", "No task was written"),
    "interrupted": ("stopped", "Stopped", "skipped", "No task was written"),
    "running": ("working", "", "planned", ""),
}


# Builds one run's graph from its records (build()). Construction reads the run's view,
# typed audit log, saved definition and the execution model once and decides the run's
# phase and label (published, eligibility, completeness, record restriction); the
# build steps then fill nodes, edges and rows in order, each reading what the earlier
# ones set.
class _Builder:
    # A plan drawn before any run (``_PlanBuilder``) is never a Task Planner run.
    spec_run = False

    # Reads the run's records and the execution model and sets the phase and label.
    # Inputs: raw is the raw audit; destination is where the run would publish (or
    #   reader.UNKNOWN_DESTINATION).
    # Errors: through the reader and execution functions when a record cannot be read.
    def __init__(self, run_dir: Path, raw: list[dict], destination: object) -> None:
        from harness.ui import reader

        self.run_dir, self.raw, self.destination = run_dir, raw, destination
        self.view = reader.build_view(run_dir)
        self.audit = reader.read_audit(run_dir)
        self.saved = reader.reader_workflow(run_dir)
        self.params = (self.saved or {}).get("parameters") or {}
        self.agents_def: dict = self.params.get("agents") if isinstance(
            self.params.get("agents"), dict) else {}
        self.names = _Names(raw, self.saved)
        self.live = bool(self.view.running)
        # A Task Planner run (one ``harness spec`` or one conversation turn):
        # its work is the planner's, ending in the task it writes, never a
        # pipeline it did not run.
        self.spec_run = bool(self.audit) and isinstance(self.audit[0], events.SpecStart)
        self.status = "running" if self.live else (self.view.decision.status or "unknown")
        from harness.ui import pause_words

        # Every pause with its work saved (paused before sending too) is paused, never failed.
        self.phase = "paused" if pause_words.is_pause(self.status) else \
            _RUN_PHASE.get(self.status, "failed")
        self.label = reader.status_label(self.status, self.audit)
        self.published = False
        self.pub_state, self.pub_words = "none", ""
        self.elig: dict | None = None
        self.held: dict | None = None
        if not self.live:
            # A finished change's standing, in the run page's own words: published,
            # waiting for you, or why it cannot be (reader.eligibility).
            # (the publication's state and its words: harness.github.record.state_words)
            self.pub_state, self.pub_words = self._publication()
            self.published = self.pub_state == "published"
            if self.pub_state in ("published", "pushed", "prepared", "approved_locally"):
                # A pull request finishes the run; a pushed branch or a local commit is
                # approved and can still go on to one. Approved with no GitHub origin
                # (nothing published) finishes it too.
                self.label = self.pub_words
                if self.published or self.pub_state == "approved_locally":
                    self.phase = "completed"
            elif not reader.is_record_only(run_dir):
                self.elig = reader.eligibility(
                    self.status, integrity=reader.integrity_of(run_dir), destination=destination,
                    code=reader.code_checks(run_dir))
                if self.elig is not None:
                    # Acceptance criteria not shown met: the run page's label, and
                    # amber rather than "completed" (harness.ui.completeness_view).
                    from harness.ui import completeness_view

                    cmp = completeness_view.apply(
                        {"status": self.status, "eligibility": self.elig}, run_dir).get("completeness")
                    self.label = self.elig["label"]
                    self.phase = {"eligible": "waiting", "pending": "waiting",
                                  "no_destination": "waiting", "failed": "failed"}.get(
                        self.elig["state"], "ended")
                    if cmp and not cmp["complete"] and self.phase == "completed":
                        self.phase = "waiting"
            else:
                # A record that cannot be acted on (its working copy is gone, an
                # older schema): the run header's words, never "Waiting for your approval".
                held = reader.record_restriction(run_dir)
                if held and held.get("read_only"):
                    self.phase, self.label = "record", held["label"]
                    self.held = held
            if self.status == "report_ready" and self.phase == "completed" \
                    and self.label != reader.STATUS_LABEL["report_ready"]:
                # Its inspections did not all complete cleanly (the label says
                # so, harness.ui.check_words.report_ending): not a success.
                self.phase = "waiting"
        self.nodes: dict[str, dict] = {}
        self.edges: dict[str, dict] = {}
        self.rows: list[dict] = []
        self.slot_role: dict[str, str] = {}
        self.role_slots: dict[str, list[str]] = {}
        self.invs: list[_Inv] = []
        self.by_node: dict[str, list[_Inv]] = {}
        self.begins: dict[str, dict] = {}
        rounds = [int(e.round or 0) for e in self.audit if isinstance(e, events.RoundStart)]
        self.current_round = max(rounds) if rounds else 0
        self.loop_rows: set[str] = set()
        # The one account of what ran, shared with Activity, Review and the
        # header (harness.ui.execution): stage states, rounds, the fault.
        from harness.ui import execution

        self.ex = execution.model(run_dir, view=self.view, audit=self.audit, raw=raw,
                                  saved=self.saved, live=self.live)
        self.ex_by_id = execution.by_id(self.ex)
        self.inv_tools: dict[str, dict[str, int]] = {}
        self.blockers: dict[str, str] = {}
        self.available: list[dict] = []

    # Builds the graph: team, invocations, helpers, checks, edges and the ending, in that
    # order, then fills each round view's line and sorts nodes by row and order.
    # Returns: {"run_id", "schema", "run", "rows", "loops", "nodes", "edges", "states",
    #   "available"}.
    def build(self) -> dict:
        self._team()
        self._invocations()
        self._place_invocations()
        self._helpers()
        self._loop_helpers()
        self._checks()
        self._finish_agents()
        self._entries()
        if self.spec_run:
            self._planner()
        if self.ex is not None:
            self._set_aside_unused_helpers()
        self._edges()
        self._outcome()
        self._planner_task()
        for n in self.nodes.values():
            # Each round's card says its own line: a round shown on the page
            # never keeps another round's ("Not reached" on work that ran).
            for v in (n.get("rounds_view") or {}).values():
                if n.get("role") == "dependency_check" and v.get("result_tone") == "warn":
                    v.setdefault("line", "Could not complete")   # not a refusal: its result says so
                v.setdefault("line", "Not reached" if v.get("state") == "not_reached" else "")
            if n.get("role") == "dependency_check" and n.get("result_tone") == "warn" \
                    and n.get("state") == "warning":
                n.setdefault("line", "Could not complete")
        order = {r["id"]: i for i, r in enumerate(self.rows)}
        nodes = sorted(self.nodes.values(), key=lambda n: (order.get(n["row"], 99), n["order"],
                                                           n["id"]))
        used = {n["row"] for n in nodes}
        rows = [r for r in self.rows if r["id"] in used]
        loops = self._loops(rows)
        return {
            "run_id": self.view.run_id, "schema": 1,
            "run": self._run(),
            "rows": [{k: r[k] for k in ("id", "label", "within")} for r in rows],
            "loops": loops,
            "nodes": nodes,
            "edges": sorted(self.edges.values(), key=lambda e: e["id"]),
            "states": {k: STATE_LABEL[k] for k in STATES},
            # Helpers the team configured that no lead asked for: not work
            # that ran, so not drawn among it (each with why).
            "available": self.available,
        }

    # Adds the planned nodes and rows: one node per saved slot, one per step that is no
    # agent's (task check, tests, final checks, your decision), the acceptance tests step,
    # and the helpers the team configured under a lead. A Task Planner run keeps only the
    # ticket step.
    def _team(self) -> None:
        saved = self.saved or {}
        steps = saved.get("steps") or []
        if not steps:
            steps = _default_steps()
        if self.spec_run:
            steps = [s for s in steps if s.get("id") == "ticket"]
        self.rows = _rows(steps)
        self.loop_rows = {r["id"] for r in self.rows if r["within"]}
        row_of_step = {sid: r["id"] for r in self.rows for sid in r["steps"]}
        self.row_of_step = row_of_step
        slots = [s for s in saved.get("slots") or [] if isinstance(s, dict) and s.get("id")]
        for s in slots:
            role = _ENGINE_ROLE.get(_s(s.get("role")), _s(s.get("role")))
            self.slot_role[s["id"]] = role
            self.role_slots.setdefault(role, []).append(s["id"])
        # The chain entry each slot began on, as the run resolved it: its
        # planned model. (A run with no saved slots, such as an evaluation
        # trial, gets its agents from the records in ``_place_invocations``.)
        for e in self.audit:
            if isinstance(e, events.ResolvedRoutes):
                for r in e.routes:
                    if isinstance(r, dict) and r.get("begins") and r.get("slot"):
                        self.begins.setdefault(_s(r["slot"]), r)
        step_of_slot: dict[str, str] = {}
        for st in steps:
            if st.get("slot"):
                step_of_slot[st["slot"]] = st["id"]
        for i, sid in enumerate(self.slot_role):
            role = self.slot_role[sid]
            step = step_of_slot.get(sid) or _ROLE_GROUP.get(role, "")
            if step not in row_of_step:
                step = _ROLE_GROUP.get(role, "")
            row = row_of_step.get(step) or self._extra_row(step or "other")
            conditional = next((s.get("part") == "conditional" for s in slots if s["id"] == sid), False)
            # The escalation summary comes after the final checks, when it comes at all.
            self._agent_node(sid, role, row, order=(60 if role == "escalation" else 10 + i),
                             conditional=conditional)
        # Steps that are no agent's: the task check, tests, final checks, your decision.
        for st in steps:
            sid, kind = st.get("id"), st.get("kind")
            if kind in ("check", "human") and sid in row_of_step:
                if sid == "deps" and "dependency_check" in self.role_slots:
                    continue      # the dependency check is an agent of this team
                self._node(f"step:{sid}", kind="human" if kind == "human" else "check",
                           label=_CHECK_LABEL.get(sid, _GROUP_LABEL.get(sid, sid)),
                           row=row_of_step[sid], order=50 if sid != "deps" else 5,
                           step=sid)
        # The acceptance tests the test engineer wrote, run on a copy of each
        # candidate whose own tests passed, before browser acceptance: an
        # operation of the acceptance step, drawn where it runs.
        if "acceptance" in row_of_step and self._has_acceptance_tests():
            self._node("step:acceptance_tests", kind="check", label="Acceptance tests",
                       row=row_of_step["acceptance"], order=5, step="acceptance",
                       assignment=("Run the test engineer's acceptance tests on a copy of the "
                                   "candidate, before browser acceptance."))
        # Helpers the team configured under a lead, planned until one is asked for.
        for j, (aid, a) in enumerate(self.agents_def.items()):
            if not isinstance(a, dict) or not a.get("parent"):
                continue
            parent = _s(a.get("parent"))
            pid = f"agent:{parent}"
            if pid not in self.nodes and parent not in self.agents_def:
                continue
            self._node(f"agent:{aid}", kind="helper", label=self.names.agent(aid),
                       row="", order=100 + j, parent=pid, agent=aid,
                       sub=self._profile_name(a.get("profile")),
                       assignment="Available to " + self.names.agent(parent)
                       + " as a helper; it runs only when asked.")
            self._planned_model(self.nodes[f"agent:{aid}"], aid)

    # Tells whether the run has acceptance tests to run on its candidates (or, for a plan
    # with no records, a test engineer to write them).
    def _has_acceptance_tests(self) -> bool:
        if any(isinstance(e, events.AcceptanceTests) and e.files and not e.rejected
               for e in self.audit):
            return True
        if any(x.get("check") == "acceptance_tests" for x in self.ex_by_id.values()):
            return True
        return not self.audit and "test_engineer" in self.role_slots

    # Returns the row id for step, appending a row when the plan has none.
    def _extra_row(self, step: str) -> str:
        rid = "row:" + step
        if not any(r["id"] == rid for r in self.rows):
            self.rows.append({"id": rid, "label": _held_label([step], _GROUP_LABEL.get(
                                  step, "Other agents")),
                              "within": "", "steps": [step]})
        return rid

    # Returns an agent profile's display name ("" when unknown or on any error).
    def _profile_name(self, profile: Any) -> str:
        pid = _s(profile).split("@")[0]
        if not pid:
            return ""
        try:
            from harness.runtime.agent_profiles import BY_ID

            p = BY_ID.get(pid)
            return p.name if p is not None else ""
        except Exception:  # noqa: BLE001
            return ""

    # Credits each catalog entry that ran on the node it worked as (a builder turn: its
    # builder's node; an adapter step: its step's node): the project, its repository, the
    # exact pinned version and its licence (``credit``), from the pinned manifest where this
    # build lists the entry, else from what the run recorded.
    def _entries(self) -> None:
        from harness.entries import registry

        for e in self.audit:
            if not isinstance(e, events.AdapterStarted):
                continue
            parts = e.state.split(":")
            nid = f"agent:{parts[1]}" if parts[0] == "build" and len(parts) > 1 else \
                f"agent:{e.state}"
            n = self.nodes.get(nid)
            if n is None:
                continue
            try:
                entry = registry.get(e.entry_id)
            except ValueError:
                entry = None
            m = entry.manifest if entry is not None else None
            n["credit"] = {
                "entry": e.entry_id, "entry_point": e.entry_point,
                "name": m.name if m else e.entry_id,
                "repo": m.upstream.repo if m else "",
                "version": (m.upstream.tag if m and m.upstream.tag else e.commit[:12]),
                "commit": e.commit, "licence": m.upstream.licence if m else "",
                # With a second connection: which agent used which connection and model.
                **({"connections": [dict(c) for c in e.connections]}
                   if e.connections else {})}

    # Returns node nid, created with every field a node has, updated with kw.
    def _node(self, nid: str, **kw) -> dict:
        n = self.nodes.get(nid)
        if n is None:
            n = self.nodes[nid] = {
                "id": nid, "kind": "agent", "label": "", "sub": "", "row": "", "order": 0,
                "parent": None, "attached_to": None, "role": "", "agent": "", "step": "",
                "state": "planned", "planned": True, "conditional": False,
                "model": {}, "connection": {}, "planned_model": {}, "planned_connection": {},
                "history": [], "progress": {"requests": None, "tool_calls": 0},
                "start": "", "end": "", "elapsed_s": None, "result": "", "result_tone": "",
                "assignment": "", "detail": "", "links": [], "runs": [], "round": 0,
                "rounds": 0, "claim": {}}
        n.update(kw)
        return n

    # Creates or updates the planned node of saved slot sid ("agent:<sid>") with its label,
    # profile name, assignment and planned model.
    # Returns: the node.
    def _agent_node(self, sid: str, role: str, row: str, *, order: int,
                    conditional: bool = False) -> dict:
        a = self.agents_def.get(sid) if isinstance(self.agents_def.get(sid), dict) else {}
        from harness.ui import reader

        n = self._node(f"agent:{sid}", kind="agent", role=role, agent=sid, row=row, order=order,
                       label=self.names.agent(sid, reader.ROLE_NAME.get(role, "")),
                       sub=self._profile_name(a.get("profile")) or reader.ROLE_NAME.get(role, role),
                       conditional=conditional, assignment=_ROLE_TASK.get(role, ""))
        if n["sub"] == n["label"]:
            n["sub"] = reader.ROLE_NAME.get(role, "") if reader.ROLE_NAME.get(role) != n["label"] else ""
        self._planned_model(n, sid)
        return n

    # Sets the model and connection agent aid would begin on on node n: the resolved
    # "begins" entry, else its chain's primary.
    def _planned_model(self, n: dict, aid: str) -> None:
        r = self.begins.get(aid)
        if r is None:
            a = self.agents_def.get(aid) if isinstance(self.agents_def.get(aid), dict) else {}
            chain = [c for c in a.get("chain") or [] if isinstance(c, dict)]
            r = chain[0] if chain else {}
        n["planned_model"] = self.names.model(_s(r.get("model")))
        n["planned_connection"] = self.names.connection(_s(r.get("route")))

    # Builds every agent invocation (_Inv) from the audit log, in order: its model,
    # connection, requests, tool calls, account waits, retries (superseded) and chain moves.
    # In a loop, records of calls of one identity belong to the earliest such call still
    # open. Then sets a dependency check's round from its answer's record, and adds tools
    # (_tool_calls) and results (_results).
    # Side effects: Fills self.invs and self.dep_records, and through _tool_calls and
    #   _results self.inv_tools and self.blockers.
    def _invocations(self) -> None:
        open_: dict[tuple, _Inv] = {}
        count: dict[tuple, int] = {}
        by_call: dict[str, _Inv] = {}
        # A call is dispatched just before its role starts: held for it.
        pending: dict[tuple, events.CallDispatched] = {}
        moved_to: dict[tuple, tuple[str, str]] = {}

        # Records a call_dispatched's model, route, call id and agent id on inv.
        def dispatched(inv: _Inv, e: events.CallDispatched) -> None:
            inv.model, inv.route = e.model, e.route
            inv.call_id, inv.agent_id = e.call_id, e.agent_id
            by_call[e.call_id] = inv

        # A loop runs calls of one identity side by side (a lead's fan-out to its
        # research helpers): each call's record then belongs to the earliest of
        # them still open, in order, not to the latest started (harness.loop).
        looped = any(isinstance(x, events.LoopStarted | events.LoopDecision) for x in self.audit)
        queue: dict[tuple, list[_Inv]] = {}
        for i, e in enumerate(self.audit):
            if isinstance(e, events.RoleStarted):
                ident = (e.role.value, e.builder_id or "", e.candidate_id or "", int(e.round or 0))
                n = count.get(ident, 0)
                count[ident] = n + 1
                prev = open_.get(ident)
                # Retried under the same identity. Not in a loop: there each state's
                # call is a call of its own (the lead decomposes, then synthesises),
                # and a move to the next model is said by its chain transition.
                if prev is not None and not looped:
                    prev.superseded = True
                inv = _Inv((*ident, n), e, i)
                open_[ident] = inv
                self.invs.append(inv)
                if looped:
                    queue.setdefault(ident, []).append(inv)
                if ident in moved_to:
                    # The chain moved on: this attempt runs on the entry it moved to.
                    inv.model, inv.route = moved_to.pop(ident)
                if ident in pending:
                    dispatched(inv, pending.pop(ident))
                continue
            ident = None
            if hasattr(e, "role") and hasattr(e, "builder_id") and hasattr(e, "round"):
                role = getattr(e, "role", None)
                role = role.value if hasattr(role, "value") else _s(role)
                ident = (role, getattr(e, "builder_id", None) or "",
                         getattr(e, "candidate_id", None) or "", int(getattr(e, "round", 0) or 0))
            inv = open_.get(ident) if ident else None
            waiting = [x for x in queue.get(ident, []) if not x.end] if ident else []
            if waiting and isinstance(e, events.PlanCall | events.CallDispatched):
                inv = next((x for x in waiting if not x.answered), waiting[0])
                inv.answered = True
            elif waiting and isinstance(e, events.RoleEnded):
                inv = next((x for x in waiting if x.answered), waiting[0])
            if isinstance(e, events.RoleEnded) and inv is not None:
                inv.end, inv.outcome, inv.detail = _ts(e), e.outcome, e.detail
                inv.end_index = i
            elif isinstance(e, events.CallDispatched):
                if inv is not None and not inv.end:
                    dispatched(inv, e)
                else:
                    pending[ident] = e
            elif isinstance(e, events.PlanCall) and inv is not None:
                inv.model, inv.route = e.model or inv.model, e.route or inv.route
                inv.agent_id = e.agent_id or inv.agent_id
                inv.requests = (inv.requests or 0) + int(e.requests or 0)
                if e.tool_calls is not None:
                    inv.tool_calls = max(inv.tool_calls, int(e.tool_calls))
            elif isinstance(e, events.ChainTransition) and e.outcome == "switched":
                # The invocation that ended on the earlier entry is history now.
                last = next((x for x in reversed(self.invs) if x.key[:4] == ident), None)
                if last is not None and last.end:
                    last.superseded = True
                moved_to[ident] = (e.to_model, e.to_route)
            elif isinstance(e, events.AccountWait):
                tgt = open_.get((e.role.value, e.builder_id or "", "", 0)) or next(
                    (x for x in reversed(self.invs) if x.role == e.role.value
                     and x.builder_id == (e.builder_id or "") and not x.end), None)
                if tgt is not None:
                    from harness.subscription import policy

                    plan = policy.RUNTIME_NAMES.get(e.provider, e.account)
                    tgt.waiting = ("" if e.outcome == "admitted" else
                                   f"waiting for a free place on the {plan}"
                                   + (f" (in use by {', '.join(e.held_by)})" if e.held_by else ""))
            if isinstance(e, events.CallCharged):
                hit = by_call.get(e.call_id)
                if hit is not None:
                    hit.requests = (hit.requests or 0) + int(e.requests or 0)
        # A dependency check's call records no round: its answer's record
        # names the round and candidate whose revision it examined.
        from harness.ui import dependency_view

        self.dep_records: dict[int, Any] = {}
        for i, rec in dependency_view.bound(self.audit).items():
            inv = next((x for x in self.invs if x.index == i), None)
            if inv is not None:
                inv.round, inv.candidate_id = int(rec.round or 0), _s(rec.candidate_id)
                self.dep_records[id(inv)] = rec
        self._tool_calls()
        self._results()

    # Counts the tool calls in spans.jsonl (protocol tools excluded), each for the invocation
    # of its identity whose time it falls in, and per tool name; a span without a tool fills
    # a missing model.
    def _tool_calls(self) -> None:
        try:
            spans = read_jsonl(self.run_dir / "spans.jsonl")
        except ValueError:
            spans = []
        by_ident: dict[tuple, list[_Inv]] = {}
        for inv in self.invs:
            by_ident.setdefault(inv.key[:4], []).append(inv)

        # Returns the latest invocation of a span's identity that had begun by the span's time
        # (else the first of that identity, else None).
        def owner(sp: dict) -> _Inv | None:
            ident = (_s(sp.get("role")), sp.get("builder_id") or "", sp.get("candidate_id") or "",
                     int(sp.get("round") or 0))
            cands = by_ident.get(ident) or []
            ts = _s(sp.get("ts") or sp.get("timestamp"))
            # The latest invocation that had begun by then.
            mine = None
            for inv in cands:
                if inv.start <= ts:
                    mine = inv
            return mine or (cands[0] if cands else None)

        counted: dict[int, int] = {}
        for sp in spans:
            tool = sp.get("tool_name")
            if not tool:
                inv = owner(sp) if sp.get("model") else None
                if inv is not None and not inv.model:
                    inv.model = _s(sp.get("model"))
                continue
            if tool in ("finish", "think", "message", "FinishTool", "ThinkTool"):
                continue
            inv = owner(sp)
            if inv is not None:
                counted[id(inv)] = counted.get(id(inv), 0) + 1
                # Its own tool calls by name (a helper's are the helper's).
                by_tool = self.inv_tools.setdefault(inv.link, {})
                by_tool[_s(tool)] = by_tool.get(_s(tool), 0) + 1
        for inv in self.invs:
            inv.tool_calls = max(inv.tool_calls, counted.get(id(inv), 0))

    # Sets what each invocation produced (result words, tone and structured claim) from the
    # event that records it (approaches, builds, verdicts, decisions, specialist results,
    # dependency checks, ...).
    def _results(self) -> None:
        # Returns the latest non-superseded invocation of role whose attributes equal match, or None.
        def find(role: str, **match) -> _Inv | None:
            got = [x for x in self.invs if x.role == role and not x.superseded
                   and all(getattr(x, k) == v for k, v in match.items())]
            return got[-1] if got else None

        for e in self.audit:
            if isinstance(e, events.Approaches):
                inv = find("rnd_compare")
                if inv:
                    inv.result = f"{len(e.approaches)} approaches; {len(e.offered or [])} given to the builders"
                    inv.result_tone = "ok"
            elif isinstance(e, events.AcceptanceTests):
                inv = find("test_engineer")
                if inv:
                    # Said by criteria covered, never by how many tests (test-first contract).
                    from harness.decide import test_first

                    coverage = list(getattr(e, "coverage", None) or [])
                    said = test_first.summary(coverage) if coverage else ""
                    problems = list(getattr(e, "problems", None) or [])
                    inv.result, inv.result_tone = (
                        (f"Tests not used: {_short(e.rejected, 120)}", "warn") if e.rejected
                        else (said[:1].upper() + said[1:], "warn" if problems else "ok") if said
                        else ("Acceptance tests written; their criteria coverage was not recorded",
                              "warn" if problems else ""))
            elif isinstance(e, events.Build):
                inv = find("builder", round=int(e.round or 0), builder_id=e.builder_id)
                if inv:
                    inv.result = (f"Change: {_counted(len(e.files), 'file')}, "
                                  f"{_counted(int(e.lines_changed or 0), 'line')}; "
                                  + ("tests pass" if e.tests_passed else "tests fail"))
                    inv.result_tone = "ok" if e.tests_passed else "err"
                    # A milestone loop's later milestone's tests are not yet due (harness.ui.due_view).
                    said = None if e.tests_passed else _due_build(self.run_dir, e)
                    if said is not None:
                        inv.result = (f"Change: {_counted(len(e.files), 'file')}, "
                                      f"{_counted(int(e.lines_changed or 0), 'line')}; {said[0]}")
                        inv.result_tone = said[1]
                    # A loop's verdict on the build, as Review says it (harness.ui.execution).
                    lv_ = next((c for r in (self.ex or {}).get("rounds") or [] for c in r["candidates"]
                                if c["round"] == int(e.round or 0) and c["candidate_id"] == e.candidate_id
                                and str(c.get("state") or "").startswith("loop_")), None)
                    if lv_ is not None:
                        inv.result += f"; {(lv_['reasons'] or [''])[-1]}"
                        inv.result_tone = {"loop_verified": inv.result_tone, "loop_not_selected": "",
                                          "loop_measured": "", "loop_superseded": ""}.get(
                            lv_["state"], "err" if inv.result_tone == "err" else "warn")
                    if not inv.model and e.model:
                        inv.model = e.model
            elif isinstance(e, events.BuildAbstained):
                inv = find("builder", round=int(e.round or 0), builder_id=e.builder_id)
                if inv:
                    inv.result, inv.result_tone = "Found nothing to change", ""
            elif isinstance(e, events.Verdict):
                inv = find(e.role.value, round=int(e.round or 0), candidate_id=e.candidate_id)
                if inv:
                    cand = _s(e.candidate_id).removeprefix("candidate-").upper()
                    inv.result = (("Passed" if e.verdict == "pass" else "Blocked")
                                  + (f" candidate {cand}" if cand else " the change")
                                  + (f" (round {int(e.round or 0)})" if e.round else ""))
                    inv.result_tone = "ok" if e.verdict == "pass" else "err"
                    inv.claim = {"kind": "review", "verdict": e.verdict, "round": int(e.round or 0),
                                 "candidate_id": _s(e.candidate_id)}
                    if e.verdict == "block":
                        self.blockers[inv.link] = _short(self.names.text(e.reasoning, 600), 420)
                    if e.model and not inv.model:
                        inv.model = e.model
            elif isinstance(e, events.Synthesis):
                inv = find("synthesizer", round=int(e.round or 0))
                if inv:
                    inv.result = {"select": "Selected a change", "merge": "Merged changes",
                                  "revise": "Asked for another round",
                                  "cannot_decide": "Could not decide"}.get(e.action, e.action)
                    inv.result_tone = "warn" if e.action == "revise" else (
                        "err" if e.action == "cannot_decide" else "ok")
            elif isinstance(e, events.DependencyCheck):
                inv = find("dependency_check", round=int(getattr(e, "round", 0) or 0))
                if inv:
                    from harness.ui import dependency_view

                    oc = dependency_view.outcome_of(e)
                    inv.result = {"approved": "Dependencies approved",
                                  "incomplete": "Could not complete: not a refusal",
                                  "refused": "Dependencies refused"}[oc]
                    inv.result_tone = {"approved": "ok", "incomplete": "warn"}.get(oc, "err")
                    inv.claim = _dependency_claim(e)
            elif isinstance(e, events.SpecialistChecked):
                from harness.ui import execution

                inv = find(e.role.value if hasattr(e.role, "value") else _s(e.role),
                           round=int(e.round or 0),
                           **({"candidate_id": e.candidate_id} if e.candidate_id else {}))
                if inv:
                    # The shared model's words and state for this result.
                    sp = execution.specialist_result(e)
                    inv.result = sp["word"] + (f": {_short(sp['summary'], 160)}" if sp["summary"] else "")
                    inv.result_tone = {"completed": "ok", "failed": "err"}.get(sp["state"], "warn")
                    inv.claim = _check_claim(e, self.view.run_id)
                    inv.baseline = sp["baseline"]

    # Returns the saved slot an invocation of role belongs to: by agent id, by builder id
    # (directly or through the report's names), a lone builder slot for a builder, the
    # role's only slot, or the report's slot for the role; "" when none can be told.
    def _slot_of(self, role: str, builder_id: str, agent_id: str = "") -> str:
        if agent_id and agent_id in self.slot_role:
            return agent_id
        if builder_id:
            if builder_id in self.slot_role:
                return builder_id
            ids = self.names.ids
            got = ids.by_builder.get(builder_id) if ids is not None else None
            if got and got in self.slot_role:
                return got
            if role == "builder":
                mine = self.role_slots.get("builder") or []
                if len(mine) == 1:
                    return mine[0]
        mine = self.role_slots.get(role) or []
        if len(mine) == 1:
            return mine[0]
        ids = self.names.ids
        got = ids.by_role.get(role) if ids is not None else None
        if got and got in self.slot_role:
            return got
        return ""

    # Gives each invocation to its node (by_node). A loop helper call (its agent has a
    # parent) is set aside for _loop_helpers; helper and spec calls are not placed here. An
    # agent the saved team does not name gets a node of its own in its stage's row. Then
    # moves a between-rounds dependency check (_dependency_row).
    def _place_invocations(self) -> None:
        from harness.ui import reader

        self.loop_helper_calls: list[tuple[_Inv, str]] = []
        for inv in self.invs:
            if inv.role in ("helper", "spec"):
                continue
            # A loop's helper call (research on the helper agent's own chain, admitted
            # by Haskap; harness.loop): a helper card under its lead, not the lead's.
            own = self.agents_def.get(inv.agent_id) if inv.agent_id else None
            if isinstance(own, dict) and own.get("parent"):
                self.loop_helper_calls.append((inv, _s(own["parent"])))
                continue
            sid = self._slot_of(inv.role, inv.builder_id, inv.agent_id)
            if not sid:
                # An agent the saved team does not name (a run with no saved
                # team): drawn as its record names it, in its stage's row.
                sid = inv.builder_id or inv.role
                nid = f"agent:{sid}"
                if nid not in self.nodes:
                    step = _ROLE_GROUP.get(inv.role, "")
                    row = self.row_of_step.get(step) or self._extra_row(step or "other")
                    self._node(nid, kind="agent", role=inv.role, agent="", row=row, order=60,
                               label=(self.names.agent(inv.builder_id) if inv.builder_id
                                      else reader.ROLE_NAME.get(inv.role, inv.role)),
                               assignment=_ROLE_TASK.get(inv.role, ""))
            else:
                nid = f"agent:{sid}"
            self.by_node.setdefault(nid, []).append(inv)
        self._dependency_row()

    # Draws a dependency check that ran between rounds (on a revision's repair baseline) in
    # a row of its own inside the rounds, not among the final checks.
    def _dependency_row(self) -> None:
        recs = getattr(self, "dep_records", {})
        between = [x for x in self.invs if _s(getattr(recs.get(id(x)), "when", "")) == "baseline"]
        nid = next((k for k, v in self.by_node.items() if any(x in v for x in between)), None)
        within = next((r["within"] for r in self.rows if r["within"]), "")
        if not nid or not within or self.nodes[nid]["row"] in self.loop_rows:
            return
        rid = "row:deps-rounds"
        at = max(i for i, r in enumerate(self.rows) if r["within"] == within)
        self.rows.insert(at + 1, {"id": rid, "label": "Dependency check", "within": within,
                                  "steps": ["deps"]})
        self.loop_rows.add(rid)
        self.nodes[nid]["row"] = rid

    # Returns one invocation's node state from its outcome, the run's phase and the
    # execution model's state for it: working or waiting while live; paused or interrupted
    # for an unfinished call of a finished run; the call the run paused on is paused; a
    # finished review that blocked is blocked; a finished check whose result is not a pass
    # takes that state.
    def _inv_state(self, inv: _Inv, *, last_ended: _Inv | None) -> str:
        if not inv.end:
            if self.live:
                return "waiting" if inv.waiting else "working"
            return "paused" if self.phase == "paused" else "interrupted"
        st = _ENDED_OUTCOME.get(inv.outcome, "failed")
        if st == "failed" and self.phase == "paused" and inv is last_ended:
            return "paused"            # the stop the run paused on, its work saved
        ex = self.ex_by_id.get(inv.link)
        if st == "completed" and ex is not None and ex.get("state") == "blocked":
            return "blocked"           # finished, and its verdict blocked the candidate
        if st == "completed" and ex is not None and ex.get("state") in ("failed", "warning"):
            return ex["state"]         # finished, and its recorded result is not a pass
        return st

    # Gives each node with invocations its state, model, result, runs and links (per round
    # inside the rounds), adds earlier attempts, chain moves and sent-back tests, and gives
    # nodes with no invocation their step's recorded state.
    def _finish_agents(self) -> None:
        ended = [x for x in self.invs if x.end]
        last_ended = max(ended, key=lambda x: x.end) if ended else None
        for nid, invs in self.by_node.items():
            n = self.nodes[nid]
            n["planned"] = False
            n["rounds"] = len({x.round for x in invs if x.round})
            n["runs"] = [self._run_view(x, last_ended) for x in invs]
            own = [{"kind": "op", "id": x.link, "label": self._run_label(x)} for x in invs]
            n["links"] = own + [lk for lk in n["links"] if lk not in own]
            if n["row"] in self.loop_rows:
                # The model it ran on (its latest record), whatever round is shown.
                base = self._inv_view(n, invs, last_ended)
                n.update({k: base[k] for k in ("model", "connection", "model_recorded")})
                # Each round on its own: the work of that round only, or what
                # the records say of the step in that round when it did not run.
                views = {}
                for r in self._round_numbers(invs):
                    mine = [x for x in invs if x.round == r]
                    views[str(r)] = (self._inv_view(n, mine, last_ended) if mine
                                     else self._stage_view(n, r, invs))
                n["rounds_view"] = views
                show = str(self.current_round) if str(self.current_round) in views else (
                    max(views, key=int) if views else "")
                if show:
                    n.update(views[show])
            else:
                n.update(self._inv_view(n, invs, last_ended))
            if any(x.superseded for x in invs):
                self._attempts(n, invs, last_ended)
        self._chain_history()
        self._sent_back()
        for n in self.nodes.values():
            if not n["planned"] or n["kind"] not in ("agent", "check", "human"):
                continue
            step = self._step_of(n)
            views = ({str(r): self._stage_view(n, r, []) for r in self._round_numbers([])}
                     if n["row"] in self.loop_rows and step else {})
            if views:
                n["rounds_view"] = views
                n.update(views[str(self.current_round)] if str(self.current_round) in views
                         else views[max(views, key=int)])
            elif step and self.ex is not None:
                # Outside the rounds, or a run that never reached them.
                n.update(self._stage_view(n, 0, []))

    # Returns every round the run started and any an invocation names (the current round
    # for a live run with none).
    def _round_numbers(self, invs: list[_Inv]) -> list[int]:
        got = {int(r["number"]) for r in (self.ex or {}).get("rounds") or []}
        got |= {x.round for x in invs if x.round}
        if self.live and not got and self.current_round:
            got.add(self.current_round)
        return sorted(got)

    # Returns the plan step a node stands for: its own step, its slot's step in the plan,
    # or its role's step.
    def _step_of(self, n: dict) -> str:
        from harness.ui import execution

        if n.get("step"):
            return "decide" if n["step"] == "decide" else n["step"]
        if n.get("agent"):
            st = next((s["id"] for s in (self.ex or {}).get("plan", {}).get("steps", [])
                       if s.get("slot") == n["agent"]), "")
            if st:
                return st
        return execution.ROLE_STEP.get(n.get("role", ""), "")

    # Returns what the records say of a node's step in round rnd (0: outside the rounds)
    # when the node itself has no work there: a recorded skip in that round, a dependency
    # answer or specialist result or verdict reused without a call, a skipped role, or
    # planned / not reached with the reason (and an earlier round's result said as about
    # that round's change).
    def _stage_view(self, n: dict, rnd: int, invs: list[_Inv]) -> dict:
        step = self._step_of(n)
        from harness.ui import execution

        key = f"{rnd if step in execution.LOOP_STEPS else 0}:{step}"
        st = ((self.ex or {}).get("stages") or {}).get(key)
        if n["id"] == "step:acceptance_tests" and st is not None and st["state"] in (
                "interrupted", "completed", "failed", "running"):
            # The step's state is its operations'; this one's is its own.
            own = [x for x in self.ex_by_id.values() if x.get("check") == "acceptance_tests"
                   and x.get("round") == rnd]
            st = dict(st, state=own[-1]["state"]) if own else dict(st, state="not_reached")
        said = (((self.ex or {}).get("round_skips") or {}).get(n.get("role", "")) or {}).get(str(rnd))
        if said and rnd and n["kind"] == "agent":
            # Skipped in this round as its record says, whatever it did in another.
            short = said.split(":", 1)[0].rstrip(".")
            return {"state": "skipped", "detail": "Skipped: " + said[:1].lower() + said[1:],
                    "line": "Skipped: " + short[:1].lower() + short[1:], "result": "",
                    "result_tone": "", "start": "", "end": "", "elapsed_s": None, "round": rnd,
                    "progress": {"requests": None, "tool_calls": 0}, "claim": {}}
        if n.get("role") == "dependency_check" and rnd:
            # Its answer the final checks used in this round without asking
            # again: what that record says, as Review and Activity say it.
            from harness.ui import dependency_view

            rec = next((e for _i, e in dependency_view.reused(self.audit)
                        if int(e.round or 0) == rnd), None)
            if rec is not None:
                oc = dependency_view.outcome_of(rec)
                return {"state": dependency_view.STATE[oc],
                        "detail": (f"Used {dependency_view.where(rec)}: "
                                   f"{dependency_view.account(self.audit, rec)}."),
                        "line": dependency_view.WORD[oc],
                        "result": {"approved": "Dependencies approved",
                                   "incomplete": "Could not complete: not a refusal",
                                   "refused": "Dependencies refused"}[oc],
                        "result_tone": {"approved": "ok", "incomplete": "warn"}.get(oc, "err"),
                        "start": rec.ts.isoformat(), "end": rec.ts.isoformat(),
                        "elapsed_s": None, "round": rnd,
                        "progress": {"requests": None, "tool_calls": 0},
                        "claim": _dependency_claim(rec)}
        if n.get("role") in execution.SPECIALIST_ROLES and rnd:
            # Its result in this round, kept from the run this one resumed (no
            # call of it here): what that record says, as Review says it.
            took = next(((e, origin) for _i, e, origin in execution.uncalled_specialists(self.audit)
                         if _s(e.role) == n["role"] and int(e.round or 0) == rnd), None)
            if took is not None:
                sp = execution.specialist_result(took[0])
                from harness.ui import dependency_view

                kept = (f"kept from {dependency_view.short_run(took[1])}" if took[1]
                        else "no call of it in this run")
                return {"state": sp["state"], "detail": f"{sp['summary']} ({kept}.)",
                        "line": sp["word"], "result": sp["word"],
                        "result_tone": {"completed": "ok", "failed": "err"}.get(sp["state"], "warn"),
                        "start": sp["ts"], "end": sp["ts"], "elapsed_s": None, "round": rnd,
                        "progress": {"requests": None, "tool_calls": 0},
                        # Kept from the run it resumed: that run made it.
                        "claim": _check_claim(took[0], took[1] or ""),
                        "baseline": sp["baseline"]}
        if n.get("role") in execution.REVIEW_ROLES and rnd:
            # Its verdict in this round with no call of it here: what it says.
            v = next((e for _i, e in execution.uncalled_verdicts(self.audit)
                      if _s(e.role) == n["role"] and int(e.round or 0) == rnd), None)
            if v is not None:
                word = "Blocked" if v.verdict == "block" else "Passed"
                return {"state": "blocked" if v.verdict == "block" else "completed",
                        "detail": f"{word} (no call of it in this run).", "line": word,
                        "result": word, "result_tone": "err" if v.verdict == "block" else "ok",
                        "start": v.ts.isoformat(), "end": v.ts.isoformat(), "elapsed_s": None,
                        "round": rnd, "progress": {"requests": None, "tool_calls": 0},
                        "claim": {"kind": "review", "verdict": v.verdict, "round": rnd,
                                  "candidate_id": _s(v.candidate_id)}}
        skip = ((self.ex or {}).get("skipped_roles") or {}).get(n.get("role", ""))
        if st is None and skip and n["kind"] == "agent" and not self.live:
            # A step the plan does not draw (a loop's coordinator, dependency
            # check, Documentation): skipped as its records say, with why.
            st = {"state": "skipped", "reason": skip["reason"]}
        state = _EX_STATE.get((st or {}).get("state", ""), "not_reached" if not self.live
                              else "planned")
        if st is not None and n["kind"] == "agent" and st["state"] not in (
                "skipped", "planned", "not_reached"):
            # Other work of this step ran in that round; this agent has no
            # record of running there.
            state = "not_reached"
            st = dict(st, reason=("It did not start: the run stopped before it."
                                  if st["state"] == "interrupted" and not self.live
                                  else st["reason"] or f"No record of it in round {rnd}."))
        if self.live and state == "not_reached" and rnd == self.current_round:
            state = "planned"
        detail = (st or {}).get("reason", "")
        if st is None and not self.live:
            detail = "The run ended before this step."
        earlier = [x for x in invs if x.round and x.round < rnd and x.result]
        if earlier and state in ("planned", "not_reached"):
            last = earlier[-1]
            now = (f"It comes again in round {rnd}." if state == "planned" else
                   f"Round {rnd}: " + (detail or "no record of it in this round."))
            detail = (now + f" Its round {last.round} result ({last.result[:1].lower()}"
                      f"{last.result[1:]}) was about round {last.round}'s change, not this one.")
        view = {"state": state, "detail": detail, "result": "", "result_tone": "", "start": "",
                "end": "", "elapsed_s": None, "round": rnd,
                "progress": {"requests": None, "tool_calls": 0}, "claim": {}}
        if not invs:
            # Nothing of it ran at all: its model is the planned one only.
            view["model"], view["connection"] = {}, {}
            view["model_recorded"] = False
        return view

    # Returns a node's fields as its invocations (one round's, or all of them outside the
    # rounds) say it stands: state (by _PRIORITY), model and connection (the recorded one,
    # else the planned one), times, requests, tool calls, result and claim, candidates,
    # detail (a wait, why it stopped, a reuse, an interruption), blocker and tools.
    def _inv_view(self, n: dict, invs: list[_Inv], last_ended: _Inv | None) -> dict:
        current = [x for x in invs if not x.superseded]
        latest_round = max((x.round for x in invs), default=0)
        live_now = [x for x in current if x.round == latest_round] or current[-1:] or invs[-1:]
        states = [self._inv_state(x, last_ended=last_ended) for x in live_now]
        out: dict = {"state": min(states, key=_PRIORITY.index) if states else n["state"]}
        recorded = next((x for x in reversed(live_now) if x.model), None) or next(
            (x for x in reversed(current) if x.model), None)
        if recorded is not None:
            # The model a record names, on the connection that served it: the
            # record's, else the chain entry that has that model.
            model = recorded.model
            route = recorded.route or self._route_for(n["agent"], model)
        else:
            model = (n["planned_model"] or {}).get("ref", "")
            route = (n["planned_connection"] or {}).get("id", "")
        out["model"], out["connection"] = self.names.model(model), self.names.connection(route)
        out["model_recorded"] = recorded is not None
        out["start"] = invs[0].start
        out["end"] = max((x.end for x in invs), default="") if all(x.end for x in invs) else ""
        out["elapsed_s"] = _seconds(out["start"], out["end"]) if out["end"] else None
        out["round"] = latest_round
        reqs = [x.requests for x in live_now if x.requests is not None]
        out["progress"] = {"requests": sum(reqs) if reqs else None,
                           "tool_calls": sum(x.tool_calls for x in live_now)}
        res = [x for x in live_now if x.result]
        out["result"], out["result_tone"] = (res[-1].result, res[-1].result_tone) if res else ("", "")
        out["claim"] = dict(res[-1].claim) if res else {}
        out["baseline"] = res[-1].baseline if res else ""
        out["candidates"] = sorted({x.candidate_id for x in live_now if x.candidate_id})
        waits = [x.waiting for x in live_now if x.waiting and not x.end]
        stops = [x for x in live_now if x.end and x.outcome not in ("ok", "replayed")]
        out["detail"] = ""
        if waits:
            out["detail"] = waits[-1]
        elif stops:
            out["detail"] = self._stop_words(stops[-1])
        elif any(x.outcome == "replayed" for x in live_now):
            out["detail"] = "Reused from the run this one continues; no model call was made."
        elif out["state"] == "interrupted":
            out["detail"] = "It started and did not finish: the run stopped while it worked."
        blockers = [self.blockers.get(x.link) for x in live_now if self.blockers.get(x.link)]
        out["blocker"] = blockers[-1] if blockers else ""
        out["tools"] = self._tool_breakdown(live_now)
        return out

    # Returns the tools these invocations used, by name, most used first.
    def _tool_breakdown(self, invs: list[_Inv]) -> list[dict]:
        got: dict[str, int] = {}
        for x in invs:
            for k, v in self.inv_tools.get(x.link, {}).items():
                got[k] = got.get(k, 0) + v
        return [{"tool": k, "count": v} for k, v in sorted(got.items(), key=lambda kv: -kv[1])]

    # Returns the route of the entry of aid's chain that has model ("" when none).
    def _route_for(self, aid: str, model: str) -> str:
        a = self.agents_def.get(aid) if isinstance(self.agents_def.get(aid), dict) else {}
        for c in a.get("chain") or []:
            if isinstance(c, dict) and c.get("model") == model:
                return _s(c.get("route"))
        return ""

    # Returns why an invocation stopped, in plain words from its recorded detail, with agent
    # ids named, cut to 300 characters.
    def _stop_words(self, inv: _Inv) -> str:
        from harness.ui import story

        text = inv.detail or ""
        with contextlib.suppress(Exception):          # the recorded words stand
            if story.is_raw_failure(text):
                text = story.plain_failure(text, model=inv.model)["text"]
            elif text:
                text = story.plain_stop(text)
        return _short(self.names.text(text, 400), 300)

    # Returns an invocation's link label: round, change and model, or "Its work".
    def _run_label(self, inv: _Inv) -> str:
        parts = []
        if inv.round:
            parts.append(f"Round {inv.round}")
        if inv.candidate_id:
            parts.append(f"change {inv.candidate_id.removeprefix('candidate-').upper()}")
        if inv.model:
            parts.append(self.names.model(inv.model).get("name", ""))
        return " · ".join(p for p in parts if p) or "Its work"

    # Returns one invocation as a node's "runs" entry (state "superseded" for a retried one).
    def _run_view(self, inv: _Inv, last_ended: _Inv | None) -> dict:
        return {"link": inv.link, "round": inv.round, "candidate_id": inv.candidate_id,
                "state": "superseded" if inv.superseded else self._inv_state(inv, last_ended=last_ended),
                "model": self.names.model(inv.model), "connection": self.names.connection(inv.route),
                "start": inv.start, "end": inv.end,
                "elapsed_s": _seconds(inv.start, inv.end) if inv.end else None,
                "requests": inv.requests, "tool_calls": inv.tool_calls,
                "result": inv.result, "detail": self._stop_words(inv) if inv.end and inv.outcome
                not in ("ok", "replayed") else ""}

    # Adds the last three superseded invocations of the node's latest round as "attempt"
    # cards beside it (the entry a call left and why; the retry edge carries the cause): a
    # recorded failure is failed, a finished answer Haskap did not accept is a warning, an
    # attempt with no end is working or interrupted.
    def _attempts(self, n: dict, invs: list[_Inv], last_ended: _Inv | None) -> None:
        latest = max(x.round for x in invs)
        for k, x in enumerate([x for x in invs if x.superseded and x.round == latest][-3:]):
            aid = "attempt:" + x.link
            self._node(aid, kind="attempt", label=n["label"], sub="Earlier attempt",
                       row=n["row"], order=n["order"] - 1 + k * 0.01, attached_to=n["id"],
                       parent=n["parent"], role=n["role"], agent=n["agent"], planned=False,
                       # Failed only on a recorded failure: an attempt with no end
                       # recorded was interrupted (or is still at work), not failed.
                       # A finished one whose answer Haskap did not accept (a
                       # reviewer's, harness.ui.execution) is not a pass.
                       state=("warning" if x.outcome in ("ok", "replayed", "handed_off")
                              and (self.ex_by_id.get(x.link) or {}).get("outcome") == "not_accepted"
                              else "completed" if x.outcome in ("ok", "replayed", "handed_off")
                              else "failed" if x.outcome
                              else "working" if self.live else "interrupted"),
                       model=self.names.model(x.model), connection=self.names.connection(x.route),
                       start=x.start, end=x.end, elapsed_s=_seconds(x.start, x.end) if x.end else None,
                       progress={"requests": x.requests, "tool_calls": x.tool_calls},
                       detail=self._stop_words(x), links=[{"kind": "op", "id": x.link,
                                                            "label": self._run_label(x)}],
                       assignment=n["assignment"], round=x.round)

    # Marks the test engineer's tests sent back by Haskap's fixed rules
    # (acceptance_tests_sent_back: why, by criterion) on its node and earlier attempt, a
    # send-back known only from "revised" without a reason, and the Documentation role's
    # corrected update (documentation_update) on its earlier attempt.
    def _sent_back(self) -> None:
        from harness.ui import story

        # The Documentation role's correction turn: Haskap's link and
        # reference check, or a safe example Haskap ran that failed, sent its
        # Markdown back once; its earlier call is that, not a failed attempt.
        for e in self.audit:
            if isinstance(e, events.DocumentationUpdate) and e.corrected:
                said = "; ".join(f"{b.get('file')}:{b.get('line')} {b.get('target')} "
                                 f"({b.get('why')})" for b in e.sent_back[:4])
                ran = any(b.get("check") == "example" for b in e.sent_back)
                linked = any(b.get("check") != "example" for b in e.sent_back) or not ran
                which = ("link and reference check" if not ran else "example run" if not linked
                         else "link check and example run")
                for n in self.nodes.values():
                    if n.get("role") == "documentation" and n["kind"] == "attempt":
                        n["cause"] = ("sent back by Haskap's link check" if not ran
                                      else "sent back by Haskap's checks")
                        n["detail"] = _short(f"Haskap's {which} sent its Markdown back once"
                                             + (": " + said if said else "."), 420)
        sent = [e for e in self.audit if isinstance(e, events.AcceptanceTestsSentBack)]
        if not sent:
            # A record with no send-back event, only ``revised``: that it
            # happened is known, why is not.
            if any(isinstance(e, events.AcceptanceTests) and e.revised for e in self.audit):
                for n in self.nodes.values():
                    if n.get("role") == "test_engineer" and n["kind"] == "attempt":
                        n["cause"] = "sent back by Haskap's test rules"
                        n["detail"] = ("Haskap's test rules sent its tests back for one correction "
                                       "turn; this run did not record why.")
            return
        words = story.sent_back_words(sent[-1])
        rows = [{k: c[k] for k in ("id", "status", "note", "tests")} for c in words["criteria"]]
        said = "; ".join(f"{c['id']}: {c['note'] or ' '.join(c['status'].split('_'))}" for c in rows) \
            or "; ".join(words["problems"][:3])
        view = {"criteria": rows, "general": words["general"], "problems": words["problems"],
                "ts": _ts(sent[-1])}
        for n in self.nodes.values():
            if n.get("role") != "test_engineer" or n["kind"] not in ("agent", "attempt"):
                continue
            n["sent_back"] = view
            if n["kind"] == "attempt":
                n["cause"] = "sent back by Haskap's test rules"
                n["detail"] = _short("Haskap's test rules sent its tests back: " + said, 420)

    # Adds every switch along an agent's chain (chain_transition "switched") to its node's
    # history and links, and gives the attempt it left its cause.
    def _chain_history(self) -> None:
        from harness.subscription import continuation

        for i, e in enumerate(self.audit):
            if not isinstance(e, events.ChainTransition) or e.outcome != "switched":
                continue
            sid = self._slot_of(e.role.value, e.builder_id or "", e.agent_id)
            n = self.nodes.get(f"agent:{sid}") if sid else None
            if n is None:
                continue
            try:
                w = continuation.transition_words(e.model_dump(mode="json"))
            except Exception:  # noqa: BLE001
                w = {"what": "", "reset_at": None, "paid": False}
            n["history"].append({
                "ts": _ts(e), "from_model": self.names.model(e.from_model),
                "from_connection": self.names.connection(e.from_route),
                "to_model": self.names.model(e.to_model),
                "to_connection": self.names.connection(e.to_route),
                "cause": _s(w.get("what")), "reset_at": w.get("reset_at"),
                "paid": bool(w.get("paid")), "round": int(e.round or 0),
                "link": {"kind": "op", "id": f"event:{i}", "label": "Move to the next connection"}})
            n["links"].append(n["history"][-1]["link"])
            # The retry edge of the attempt this move left.
            att = [a for a in self.nodes.values() if a["kind"] == "attempt"
                   and a["attached_to"] == n["id"] and (a["model"] or {}).get("ref") == e.from_model]
            for a in att:
                a["cause"] = _s(w.get("what"))
                if a["cause"]:
                    a["detail"] = f"{_s(w.get('from'))} stopped: {a['cause']}."

    # Draws a loop's helper calls as helper cards under their lead, each named by the
    # question it was given (its brief as Haskap supplied it, read by _question), with its
    # own model and the outcome its record holds; the configured planned card of that
    # helper is removed.
    def _loop_helpers(self) -> None:
        if not getattr(self, "loop_helper_calls", None):
            return
        supplied = [(i, r) for i, r in enumerate(self.raw)
                    if r.get("event") == "context_supplied" and r.get("kind") == "helper"]
        ended = [x for x in self.invs if x.end]
        last_ended = max(ended, key=lambda x: x.end) if ended else None
        for k, (inv, parent) in enumerate(self.loop_helper_calls):
            lead = f"agent:{parent}"
            if lead not in self.nodes:
                continue
            # Its configured card is these calls now, never "not used".
            slot = self.nodes.get(f"agent:{inv.agent_id}")
            if slot is not None and slot.get("kind") == "helper" and slot.get("planned"):
                self.nodes.pop(f"agent:{inv.agent_id}")
            # Its brief: the helper context Haskap recorded right after this call.
            raw_i = self._raw_index(inv.end_index)
            brief = next((r for i, r in supplied if i > raw_i), None) if raw_i >= 0 else None
            qid, question = _question(self.run_dir, _s((brief or {}).get("brief_sha256")))
            name = self.names.agent(inv.agent_id, "Research helper")
            state = self._inv_state(inv, last_ended=last_ended)
            self._node(f"helper:loop:{inv.link}", kind="helper", label=name + (f" · {qid}" if qid else ""),
                       sub=self._profile_name((self.agents_def.get(inv.agent_id) or {}).get("profile"))
                       or "Helper", row="", order=200 + k, parent=lead, agent=inv.agent_id,
                       role="helper", state=state, planned=False, model=self.names.model(inv.model),
                       connection=self.names.connection(inv.route), model_recorded=bool(inv.model),
                       start=inv.start, end=inv.end,
                       elapsed_s=_seconds(inv.start, inv.end) if inv.end else None,
                       progress={"requests": inv.requests, "tool_calls": inv.tool_calls},
                       # Its own question (the card's assignment is its blueprint role's).
                       question=(f"{qid}: {question}" if qid else question),
                       detail=self._stop_words(inv) if state != "completed" else "",
                       links=[{"kind": "op", "id": inv.link, "label": self._run_label(inv)}])
            self.edges.setdefault(f"loop-helper:{inv.link}", {
                "id": f"loop-helper:{inv.link}", "from": lead, "to": f"helper:loop:{inv.link}",
                "kind": "delegation", "state": _edge_state(self.nodes[lead]["state"], state), "label": ""})

    # Returns the raw record index of a typed audit record: the same index, since the
    # reader parses every audit line in order.
    def _raw_index(self, typed_index: int) -> int:
        return typed_index

    # Adds helper nodes from the delegation tree (reader.delegation_view), each under the
    # agent or helper that asked, with its state, model (none for a helper that never
    # started), moves between connections, result and calls. A configured helper that was
    # asked for is replaced by its requests; a tree that cannot be read adds no helpers.
    def _helpers(self) -> None:
        from harness.ui import reader

        try:
            tree = reader.delegation_view(self.raw, self.run_dir)
        except Exception:  # noqa: BLE001 - the graph without helpers, never a failed page
            tree = []
        by_label: dict[str, list[_Inv]] = {}
        for inv in self.invs:
            if inv.role == "helper":
                by_label.setdefault(inv.builder_id, []).append(inv)
        routed: dict[str, list[dict]] = {}
        asked: dict[str, dict] = {}
        for e in self.raw:
            if e.get("event") == "delegation_routed":
                routed.setdefault(_s(e.get("node_id")), []).append(e)
            elif e.get("event") in ("delegation_requested", "delegation_admitted"):
                # The template it was asked as and the helper that asked, as recorded.
                row = asked.setdefault(_s(e.get("node_id")), {})
                for k in ("agent", "parent_node", "profile"):
                    if e.get(k):
                        row.setdefault(k, e[k])
        ended = [x for x in self.invs if x.end]
        last_ended = max(ended, key=lambda x: x.end) if ended else None
        used_defs: set[str] = set()
        for k, h in enumerate(tree):
            hid = _s(h.get("id"))
            if not hid:
                continue
            nid = f"helper:{hid}"
            for key, val in asked.get(hid, {}).items():
                if not h.get(key):
                    h[key] = val
            parent = (f"helper:{h['parent_node']}" if h.get("parent_node")
                      else self._lead_of(_s(h.get("parent")), _s(h.get("parent_role"))))
            state = _HELPER_STATE.get(_s(h.get("status")), "planned")
            if state in ("working", "queued") and not self.live:
                state = "paused" if self.phase == "paused" else "stopped"
            label = _s(h.get("name")) or self.names.agent(_s(h.get("agent")), f"Helper {hid}")
            mine = by_label.get(f"{h.get('parent')}.{hid}", [])
            reqs = [x.requests for x in mine if x.requests is not None]
            model, route = _s(h.get("model")), _s(h.get("route"))
            if mine and mine[-1].model and not model:
                model, route = mine[-1].model, mine[-1].route or route
            history = []
            moves = routed.get(hid, [])
            for a, b in itertools.pairwise(moves):
                history.append({"ts": _s(b.get("ts")),
                                "from_model": self.names.model(_s(a.get("model"))),
                                "from_connection": self.names.connection(_s(a.get("route"))),
                                "to_model": self.names.model(_s(b.get("model"))),
                                "to_connection": self.names.connection(_s(b.get("route"))),
                                "cause": _short(self.names.text(b.get("reason"), 300), 200),
                                "paid": _s(b.get("billing")) == "api", "round": 0, "link": None})
            # Asked for and never started (refused by the delegation limits, or
            # still queued): no model was used, so none is shown as if it ran.
            not_started = state == "refused" or (state == "queued" and not moves and not mine)
            # When it was asked; it has no start, and no time at work, until it starts.
            asked_at = _s(h.get("requested"))
            start = "" if not_started else asked_at
            end = _s(h.get("ended")) if state in ("completed", "failed", "stopped") else ""
            result = _short(h.get("summary_plain") or h.get("summary") or "", 200)
            files = h.get("changed_files") or []
            if files:
                result = (result + " " if result else "") + f"({_counted(len(files), 'file')} changed)"
            detail = _short(h.get("reason_plain") or h.get("reason")
                            or h.get("error_plain") or h.get("error") or "", 300)
            if h.get("integrated"):
                result = (result + " " if result else "") + "Merged by the agent that asked."
            n = self._node(
                nid, kind="helper", label=label, sub=self._profile_name(h.get("profile")) or "Helper",
                row="", order=200 + k, parent=parent, agent=_s(h.get("agent")), role="helper",
                state=state, planned=False, helper_status=_s(h.get("status")),
                model={} if not_started else self.names.model(model),
                connection={} if not_started else self.names.connection(route),
                model_recorded=bool(model) and not not_started, not_started=not_started, asked=asked_at,
                planned_model=self.names.model(model) if not_started else {},
                planned_connection=self.names.connection(route) if not_started else {},
                history=history, start=start, end=end,
                elapsed_s=_seconds(start, end) if end else None,
                progress={"requests": sum(reqs) if reqs else None,
                          "tool_calls": sum(x.tool_calls for x in mine)},
                result=result, result_tone="ok" if state == "completed" else "",
                assignment=_short(h.get("task_plain") or h.get("task") or "", 600),
                detail=detail if state in ("failed", "stopped", "paused", "refused") else
                ("Queued: it starts when a place is free or what it depends on has finished."
                 if state == "queued" else ""),
                links=[{"kind": "helper", "id": hid, "label": "Its entry under the agent that asked"}],
                runs=[self._run_view(x, last_ended) for x in mine],
                depth=int(h.get("depth") or 1), round=int(h.get("round") or 0),
                returned=bool(end) and state == "completed", integrated=bool(h.get("integrated")),
                tools=self._tool_breakdown(mine),
                candidates=[(self.ex_by_id.get(f"helper:{hid}") or {}).get("candidate_id")]
                if (self.ex_by_id.get(f"helper:{hid}") or {}).get("candidate_id") else [])
            if h.get("agent"):
                used_defs.add(_s(h["agent"]))
                pdef = self.nodes.get(f"agent:{h['agent']}")
                # Its configured model; one that never started keeps the model it
                # was asked on when its configuration names none.
                if pdef is not None and (not not_started or pdef.get("planned_model")):
                    n["planned_model"] = pdef["planned_model"]
                    n["planned_connection"] = pdef["planned_connection"]
                if pdef is not None:
                    # The first request of a configured helper takes its place.
                    n["order"] = pdef["order"] if not pdef.get("_taken") else n["order"]
                    pdef["_taken"] = True
        # A configured helper that was asked for is drawn as its requests; a
        # helper configured under it then hangs from its first request.
        first: dict[str, str] = {}
        for n in sorted(self.nodes.values(), key=lambda n: n["order"]):
            if n["kind"] == "helper" and n["id"].startswith("helper:") and n["agent"] in used_defs:
                first.setdefault(f"agent:{n['agent']}", n["id"])
        for aid in used_defs:
            self.nodes.pop(f"agent:{aid}", None)
        for n in self.nodes.values():
            if n["parent"] in first:
                n["parent"] = first[n["parent"]]
        for n in self.nodes.values():
            n.pop("_taken", None)
            if n["kind"] == "helper" and n["parent"] and n["parent"] not in self.nodes:
                n["parent"] = None
                n["row"] = n["row"] or self._extra_row("other")

    # Moves helpers the team configured and no lead asked for out of the drawing into the
    # run's (and their lead's) "available" list, with why they did not run.
    def _set_aside_unused_helpers(self) -> None:
        unused = [nid for nid, n in self.nodes.items()
                  if n["kind"] == "helper" and nid.startswith("agent:") and n["planned"]]
        for nid in unused:
            n = self.nodes.pop(nid)
            lead = self.nodes.get(n["parent"] or "") or {}
            if not lead:
                why = "Its lead did not ask for it."
            elif lead.get("planned"):
                why = ("Its lead has not started." if self.live
                       else "Its lead did not run, so it could not ask.")
            elif self.live and lead.get("state") in ("working", "waiting"):
                why = "Its lead has not asked for it."
            else:
                why = "Its lead did not ask for it: no delegation is recorded."
            row = {"id": n["agent"], "label": n["label"], "sub": n["sub"],
                   "lead": n["parent"] or "", "lead_label": lead.get("label", ""),
                   "model": n["planned_model"], "connection": n["planned_connection"],
                   "why": why}
            self.available.append(row)
            if lead:
                lead.setdefault("available", []).append(row)
        for n in self.nodes.values():
            if n["kind"] == "helper" and n["parent"] in unused:
                n["parent"] = None

    # Returns the node id of the agent a helper's recorded parent label names ("<role> of
    # ...", a builder id, or a role), or None.
    def _lead_of(self, label: str, role: str) -> str | None:
        if " of " in label:
            role = label.split(" of ", 1)[0]
            sid = self._slot_of(role, "")
        elif role == "builder" or label.startswith("builder"):
            sid = self._slot_of("builder", label)
        else:
            sid = self._slot_of(role or label, "")
        if sid:
            return f"agent:{sid}"
        for nid, n in self.nodes.items():
            if n["kind"] == "agent" and (n["agent"] == label or nid == f"agent:{label}"):
                return nid
        return None

    # Sets the steps that are code, not agents, from the events they record: the task
    # check, the final checks (a gate that failed only on checks that could not complete is
    # a warning), the dependency skip, the approval (approved only on the record, never
    # because a configuration did not ask; not applicable for a read-only record), the tests
    # and regression check per round, the acceptance tests per round, and reviewers'
    # evidence re-run links. Planned steps of a finished run become not reached.
    def _checks(self) -> None:
        # Returns an Activity link to audit record i.
        def link(i: int, label: str) -> dict:
            return {"kind": "op", "id": f"event:{i}", "label": label}

        ticket = self.nodes.get("step:ticket")
        gate = self.nodes.get("step:gate")
        approve = self.nodes.get("step:approve")
        checks = self.nodes.get("step:checks")
        deps = self.nodes.get("step:deps")
        outcome = ""
        for i, e in enumerate(self.audit):
            if ticket is not None and isinstance(e, events.TicketValidated):
                ticket.update(state="completed", planned=False, start=_ts(e), end=_ts(e),
                              result="The task passed its checks", result_tone="ok")
                ticket["links"].append(link(i, "Task accepted"))
            elif ticket is not None and isinstance(e, events.TicketRejected):
                ticket.update(state="failed", planned=False, start=_ts(e), end=_ts(e),
                              result="The task failed its checks", result_tone="err")
                ticket["links"].append(link(i, "Task rejected"))
            elif gate is not None and isinstance(e, events.Gate):
                rest = [f for f in e.failures if f != "human_approval"]
                gate.update(state="failed" if rest else "completed", planned=False,
                            start=gate["start"] or _ts(e), end=_ts(e),
                            result=("Failed: " + ", ".join(_words(f) for f in rest))
                            if rest else "Passed", result_tone="err" if rest else "ok",
                            round=int(e.round or 0))
                gate.pop("line", None)
                from harness.ui import check_words

                kinds = check_words.gate_kinds(e.findings, e.failures)
                if rest and kinds["incomplete"] and not kinds["failed"]:
                    # Every check it failed on could not complete: nothing refused
                    # or failed the change (the run's ending says so too).
                    gate.update(state="warning", line="Could not complete", result_tone="warn",
                                result="Could not complete: " + ", ".join(kinds["incomplete"]))
                gate["claim"] = {"kind": "gate", "round": int(e.round or 0),
                                 "gate": ("passed" if not rest else "incomplete"
                                          if kinds["incomplete"] and not kinds["failed"] else "failed"),
                                 "failures": rest}
                gate["links"].append(link(i, f"Final checks, round {e.round}"))
            elif deps is not None and isinstance(e, events.StageSkipped) and \
                    _s(e.stage) == "dependency_check":
                deps.update(state="skipped", planned=False, detail="No dependency changed.")
            elif isinstance(e, events.TicketOutcome):
                outcome = e.status
                if approve is not None:
                    approve["links"].append(link(i, "How the task ended"))
        # Approved only on the record (the gate's finding of an approval given
        # before the run), never because a configuration did not ask for one
        # (harness.record.truthful).
        from harness.record import truthful

        before = truthful.approval_before_run(
            [{"event": "gate", "findings": e.findings, "failures": e.failures}
             for e in self.audit if isinstance(e, events.Gate)])
        if approve is not None:
            if self.pub_state in ("published", "pushed", "prepared", "approved_locally") or (
                    outcome == "ready_for_pr" and before == "recorded"):
                approve.update(state="completed", planned=False,
                               result=self.pub_words or "Approved", result_tone="ok")
                approve["claim"] = {"kind": "approval",
                                    "approval": "published" if self.published else "approved"}
            elif self.held is not None:
                # A historical record cannot be approved: not waiting, not applicable.
                approve.update(state="not_applicable", planned=False,
                               result="Not applicable: " + self.held["label"],
                               detail=_short(self.held.get("sentence") or "", 300))
            elif self.elig is not None and self.elig["state"] in ("eligible", "no_destination"):
                # With no GitHub origin it is approved all the same; nothing is published.
                approve.update(state="waiting", planned=False, detail="Needs your approval." + (
                    " Nothing is published: this repository has no GitHub origin."
                    if self.elig["state"] == "no_destination" else ""))
            elif self.elig is not None:
                # Evidence not yet shown, or failed: approval is not reached.
                approve.update(state="not_reached", planned=False,
                               detail=_short(self.elig["label"] + " " + (self.elig.get("next") or ""),
                                             300))
        if checks is not None:
            from harness.ui import story

            found = story._checks(self.audit, self.run_dir)
            mine = [c for c in found.values() if not c["role"] and c["check"] in ("tests", "efficacy")]
            if mine:
                views = {}
                for r in sorted({c["round"] for c in mine} | set(self._round_numbers([]))):
                    now = [c for c in mine if c["round"] == r]
                    views[str(r)] = (self._checks_view(now) if now else
                                     self._stage_view(checks, r, []))
                checks.update(planned=False, rounds=len({c["round"] for c in mine}),
                              rounds_view=views)
                show = str(self.current_round) if str(self.current_round) in views else max(
                    views, key=int)
                checks.update(views[show])
                for c in sorted(mine, key=lambda c: c["start"] or ""):
                    checks["links"].append({
                        "kind": "op",
                        "id": f"check:{c['check']}:{c['round']}:{c['candidate_id']}:{c['role']}",
                        "label": f"{_words(c['check']).capitalize()}, round {c['round']}"
                                 + (f", change {c['candidate_id'].removeprefix('candidate-').upper()}"
                                    if c["candidate_id"] else "")})
            acc = self.nodes.get("step:acceptance_tests")
            runs = [x for x in self.ex_by_id.values() if x.get("check") == "acceptance_tests"]
            if acc is not None and (runs or self._round_numbers([])):
                views = {}
                for r in self._round_numbers([]):
                    xs = [x for x in runs if x["round"] == r]
                    v = self._stage_view(acc, r, [])
                    if xs:
                        x = xs[-1]
                        v.update(state=_EX_STATE.get(x["state"], x["state"]), start=x["start"],
                                 end=x["end"], elapsed_s=_seconds(x["start"], x["end"]) if
                                 x["start"] and x["end"] else None,
                                 result=("" if x["state"] == "interrupted" else
                                         "Passed" if x["outcome"] == "passed" else
                                         due_words(x) or _words(x["outcome"]).capitalize()),
                                 result_tone=("ok" if x["outcome"] == "passed" else
                                              "" if x["outcome"] == "not_yet_due" else "err"),
                                 candidates=[x["candidate_id"]] if x["candidate_id"] else [])
                        if x["state"] == "interrupted":
                            v["detail"] = "It did not finish: the run stopped during it."
                        if x.get("start") or x.get("inferred"):
                            # Its Activity entry (an inferred one has one too).
                            acc["links"].append({"kind": "op", "id": x["id"],
                                                 "label": f"Acceptance tests, round {r}"})
                    views[str(r)] = v
                acc.update(planned=False, rounds=len(views), rounds_view=views)
                show = str(self.current_round) if str(self.current_round) in views else max(
                    views, key=int)
                acc.update(views[show])
            # Reviewers' evidence re-runs are theirs.
            for c in found.values():
                if c["role"]:
                    sid = self._slot_of(c["role"], "")
                    n = self.nodes.get(f"agent:{sid}") if sid else None
                    if n is not None:
                        n["links"].append({
                            "kind": "op",
                            "id": f"check:{c['check']}:{c['round']}:{c['candidate_id']}:{c['role']}",
                            "label": f"Evidence re-run, round {c['round']}"})
        for n in (ticket, gate, approve, checks, deps):
            if n is not None and n["planned"] and not self.live:
                n["state"] = "not_reached"

    # Returns the tests and regression check of one round as the node's state, times,
    # result and tone.
    def _checks_view(self, now: list[dict]) -> dict:
        st = ["working" if not c["end"] else
              "failed" if c["outcome"] in ("failed", "error", "unverified", "could_not_run")
              else "completed" for c in now]
        if not self.live:
            st = ["interrupted" if s == "working" else s for s in st]
        ends = [c["end"] for c in now]
        failed = sum(1 for s in st if s == "failed")
        starts = [c["start"] for c in now if c["start"]]
        # A milestone loop's suite: what its verification counted as due.
        later = [w for c in now if (w := due_words(c))]
        out = {"state": min(st, key=_PRIORITY.index), "start": min(starts) if starts else "",
               "end": max(ends) if all(ends) else "", "round": now[0]["round"],
               "result": (f"{len(now) - failed} of {len(now)} passed" if all(ends)
                          else f"{sum(1 for e in ends if e)} of {len(now)} finished")
               + (f" ({'; '.join(later)})" if later else ""),
               "result_tone": "err" if failed else "ok" if all(ends) else "",
               "detail": "", "candidates": sorted({c["candidate_id"] for c in now
                                                   if c["candidate_id"]})}
        out["elapsed_s"] = _seconds(out["start"], out["end"]) if out["start"] and out["end"] else None
        return out

    # Returns: (state, words) of the run's publication record (reader.publication_of):
    #   "published" (a pull request), "pushed" (a branch) or "prepared" (a local commit) with
    #   the words of its Git state; "approved_locally" (approved with no GitHub origin); ("none",
    #   "") for anything else or when it cannot be read.
    def _publication(self) -> tuple[str, str]:
        from harness.ui import reader

        try:
            pub = reader.publication_of(self.run_dir)
        except Exception:  # noqa: BLE001
            return "none", ""
        state = str(pub.get("state") or "none")
        ap = pub.get("approval") or {}
        if ap.get("state") == "approved_locally":
            # Approved with no GitHub origin: nothing published (stages.approve_local).
            return "approved_locally", "Approved. Nothing published."
        if state not in ("published", "pushed", "prepared"):
            return "none", ""
        return state, str(pub.get("words") or "")

    # Adds (or replaces) the edge "kind:src->dst" when both nodes exist and differ. Without
    # a fixed state it follows its ends' states, per round for a handoff between nodes that
    # have rounds.
    def _edge(self, src: str, dst: str, kind: str, *, label: str = "", state: str = "") -> None:
        if src not in self.nodes or dst not in self.nodes or src == dst:
            return
        eid = f"{kind}:{src}->{dst}"
        fixed = bool(state)
        if not state:
            state = _edge_state(self.nodes[src]["state"], self.nodes[dst]["state"])
        self.edges[eid] = {"id": eid, "from": src, "to": dst, "kind": kind, "state": state,
                           "label": label}
        a, b = self.nodes[src].get("rounds_view"), self.nodes[dst].get("rounds_view")
        if not fixed and kind == "handoff" and (a or b):
            # Its state in each round, from the two ends' states in that round.
            rs = sorted(set(a or {}) | set(b or {}), key=int)
            self.edges[eid]["rounds_view"] = {
                r: _edge_state(((a or {}).get(r) or self.nodes[src])["state"],
                               ((b or {}).get(r) or self.nodes[dst])["state"]) for r in rs}

    # Gives each step that runs on a condition the rule the plan states for it (on its node
    # and, once per step, on the handoff into it) and, in a run, whether the condition
    # occurred in each round, from the execution model's stages.
    def _rules_on_branches(self) -> None:
        if self.ex is None:
            return
        rules = {s["id"]: s for s in self.ex["plan"]["steps"] if s.get("when")}
        stages = self.ex.get("stages") or {}
        labelled: dict[str, bool] = {}
        # The step's own member first (the slot the plan's rule is written for:
        # browser acceptance for the acceptance step), so the rule labels the
        # branch it governs, not an operation drawn beside it.
        slot_of = {s["id"]: s.get("slot") for s in self.ex["plan"]["steps"]}
        for n in sorted(self.nodes.values(), key=lambda n: (
                0 if n.get("agent") and n["agent"] == slot_of.get(self._step_of(n)) else 1,
                n["order"], n["id"])):
            if n["kind"] not in ("agent", "check", "human") or n["parent"]:
                continue
            step = self._step_of(n)
            rule = rules.get(step)
            if rule is None:
                continue
            seen = {}
            for key, st in stages.items():
                if st["step"] != step:
                    continue
                occurred = (False if st["state"] == "skipped" else
                            True if st["state"] in ("completed", "blocked", "failed", "interrupted",
                                                    "running", "waiting", "paused",
                                                    "not_applicable") else None)
                seen[key.split(":", 1)[0]] = {
                    "occurred": occurred,
                    "reason": st["reason"] if st["state"] == "skipped" else
                    (("it applied, and the step was interrupted" if st["state"] == "interrupted"
                      else "it applied and is running" if st["state"] in ("running", "waiting")
                      else "it applied; a historical record cannot take it"
                      if st["state"] == "not_applicable"
                      else "it ran") if occurred else
                     "Not reached, so whether it applied is not known." if not self.live
                     else "Not decided yet.")}
            n["condition"] = {"rule": rule["when"], "short": short_rule(rule["when"]),
                              "tag": short_rule(rule["when"], tag=True),
                              "required": bool(rule.get("required")), "rounds": seen}
            n["conditional"] = True
            for e in self.edges.values():
                if e["to"] == n["id"] and e["kind"] == "handoff":
                    e["conditional"] = True
                    # The rule once per step: on the branch into its first node.
                    if not e["label"] and not labelled.get(step):
                        e["label"] = n["condition"]["short"]
                        labelled[step] = True

    # Adds the edges: handoffs between the members of each step and those it comes after
    # (past a step with no members, and out of a loop from its last steps), revision loops
    # from the coordinator to the builders, the escalation branch, delegations to helpers
    # (labelled with how each stands), the plan's rules on conditional branches, and
    # retries from earlier attempts.
    def _edges(self) -> None:
        saved = self.saved or {}
        steps = saved.get("steps") or _default_steps()
        by_id = {s.get("id"): s for s in steps}
        members: dict[str, list[str]] = {}
        for n in self.nodes.values():
            if n["kind"] not in ("agent", "check", "human") or n["parent"]:
                continue
            st = n.get("step") or ""
            if not st and n["agent"]:
                st = next((s["id"] for s in steps if s.get("slot") == n["agent"]), "")
            if not st:
                st = _ROLE_GROUP.get(n["role"], "")
                if st == "gate" and n["role"] == "escalation":
                    continue           # runs when the run escalates: its edge is below
            members.setdefault(st, []).append(n["id"])
        # A loop's members, as a predecessor: its last steps.
        loops = {s["id"] for s in steps if s.get("kind") == "loop"}
        inner = {lp: [s for s in steps if s.get("within") == lp] for lp in loops}

        # Returns the member node ids that stand for step sid as a predecessor: its own members,
        # a loop's last steps' members, or (for a step with none) what it comes after.
        def last_of(sid: str) -> list[str]:
            if sid in loops:
                group = inner[sid]
                ids = {s["id"] for s in group}
                ends = [s["id"] for s in group if not any(s["id"] in (t.get("after") or [])
                                                          for t in group)]
                out = [m for e in ends for m in last_of(e)]
                return out or [m for s in ids for m in members.get(s, [])]
            got = members.get(sid)
            if got:
                return got
            s = by_id.get(sid) or {}
            after = s.get("after") or []
            if not after and s.get("within") in loops:
                # The first step of a loop with no members (no builder drawn):
                # what the loop itself comes after.
                after = by_id[s["within"]].get("after") or []
            return [m for a in after for m in last_of(a)]

        for s in steps:
            sid = s.get("id")
            if s.get("kind") == "loop" or sid not in by_id:
                continue
            befores = list(s.get("after") or [])
            if not befores and s.get("within") in loops:
                befores = list(by_id[s["within"]].get("after") or [])
            targets = members.get(sid) or []
            # A step with no members of its own (a team without a coordinator)
            # does not break the chain: ``last_of`` reaches past it.
            for b in befores:
                for src in last_of(b):
                    for dst in targets:
                        self._edge(src, dst, "handoff")
        # Revision loops: the coordinator back to the builders.
        coord = [m for m in members.get("decide", [])]
        builders = members.get("build", [])
        revised: dict[int, str] = {}
        for e in self.audit:
            if isinstance(e, events.Synthesis) and e.action == "revise":
                revised[int(e.round or 0)] = e.action
        started = {int(e.round or 0) for e in self.audit if isinstance(e, events.RoundStart)}
        max_rounds = int(self.params.get("max_rounds") or 0)
        for c in coord:
            for b in builders:
                loops_done = sorted(r + 1 for r in revised if r + 1 in started)
                if loops_done:
                    working = self.nodes[b]["state"] in ("working", "waiting")
                    label = ("Revise: round " + ", ".join(str(r) for r in loops_done)
                             if len(loops_done) < 3 else f"Revised {len(loops_done)} times")
                    self._edge(c, b, "revision", label=label,
                               state="active" if working and self.live else "done")
                elif max_rounds > 1 and self.nodes[c]["state"] in ("planned", "working", "waiting"):
                    self._edge(c, b, "revision", label=f"Up to {max_rounds} rounds",
                               state="planned")
        # Escalation, when the run escalated.
        esc = [n["id"] for n in self.nodes.values() if n["role"] == "escalation" and not n["parent"]]
        src = "step:gate" if "step:gate" in self.nodes else (coord[0] if coord else "")
        for x in esc:
            if not self.nodes[x]["planned"]:
                self._edge(src, x, "handoff", label="Escalated")
            elif self.nodes[x]["state"] == "planned":
                # Still possible: the branch it would take, drawn as planned.
                rule = next((s["when"] for s in (self.ex or {}).get("plan", {}).get("steps", [])
                             if s["id"] == "escalate" and s.get("when")), "")
                self._edge(src, x, "handoff", label=short_rule(rule) if rule
                           else "If it ends without a change", state="planned")
        # Delegation: each helper from the agent that asked, said as it stands:
        # asked, waiting, working, its result returned (and merged) or not.
        for n in self.nodes.values():
            if n["kind"] == "helper" and n["parent"]:
                word = ("" if n["planned"] else
                        "Asked · waiting" if n["state"] in ("queued", "waiting") else
                        "Asked · working" if n["state"] == "working" else
                        ("Returned · merged" if n.get("integrated") else "Returned its result")
                        if n.get("returned") else
                        "No result: " + STATE_LABEL.get(n["state"], n["state"]).lower()
                        if n["state"] in ("failed", "stopped", "interrupted", "paused") else
                        "Refused: not started" if n["state"] == "refused" else "Asked")
                self._edge(n["parent"], n["id"], "delegation", label=word)
        self._rules_on_branches()
        # Retries: an earlier attempt to the attempt that replaced it.
        for n in list(self.nodes.values()):
            if n["kind"] == "attempt":
                self._edge(n["id"], n["attached_to"], "retry", label=n.get("cause", ""),
                           state="failed" if n["state"] == "failed" else "done")

    # Draws a Task Planner run's own cards in one row: the Task Planner (model, connection and
    # request count from proxy.jsonl, else
    # model and connection from its spans; state from the run's ending) and the task it
    # writes; a task never written is
    # removed from the drawing.
    def _planner(self) -> None:
        from harness.ui import reader

        row = (self.nodes["step:ticket"]["row"] if "step:ticket" in self.nodes
               else self._extra_row("ticket"))
        start = next((_ts(e) for e in self.audit if isinstance(e, events.SpecStart)), "")
        end = ("" if self.live else
               next((_ts(e) for e in reversed(self.audit) if isinstance(e, reader._SPEC_ENDINGS)), ""))
        calls = [r for r in read_jsonl(self.run_dir / "proxy.jsonl") if _s(r.get("role")) == "spec"]
        spans = [r for r in read_jsonl(self.run_dir / "spans.jsonl")
                 if _s(r.get("role")) == "spec" and r.get("model")]
        used = calls[-1] if calls else (spans[-1] if spans else {})
        st, said, task_st, task_said = _SPEC_ENDS.get(
            self.status, ("warning", self.label, "skipped", "No task was written"))
        tone = {"completed": "ok", "failed": "err", "blocked": "err"}.get(st, "")
        self._node("agent:spec", kind="agent", role="spec", agent="spec", row=row, order=5,
                   label=self._profile_name("spec") or "Task Planner", sub="",
                   state=st, planned=False, start=start, end=end,
                   elapsed_s=_seconds(start, end) if start and end else None,
                   model=self.names.model(_s(used.get("model"))),
                   connection=self.names.connection(_s(used.get("provider"))),
                   progress={"requests": len(calls) if calls else None, "tool_calls": 0},
                   result=said, result_tone=tone,
                   assignment=("Ask questions until the request is one clear task, then "
                               "write the task."))
        ticket = self.nodes.get("step:ticket")
        if ticket is not None and task_st == "skipped":
            # Ended without writing one, and no later turn of this run can:
            # not drawn as a stage it could still reach.
            del self.nodes["step:ticket"]
        elif ticket is not None:
            written = next((e for e in self.audit if isinstance(e, events.SpecTicket)), None)
            ticket.update(label="Task written" if written else "Task", state=task_st,
                          planned=task_st == "planned",
                          result=(task_said + (f": {written.ticket_id}" if written else "")
                                  if task_said else ""),
                          result_tone="ok" if task_st == "completed" else "",
                          start=_ts(written) if written else "", end=_ts(written) if written else "",
                          assignment="The task the Task Planner writes; a run checks it first.")

    # Joins a Task Planner run's planner card to the task it writes.
    def _planner_task(self) -> None:
        if not self.spec_run or "agent:spec" not in self.nodes:
            return
        self._edge("agent:spec", "step:ticket", "handoff", label="Writes the task")

    # Adds an ending node for a run that failed, paused or stopped, joined to the agent it
    # stopped on (or the last work that ran), so the process stays one connected graph. A
    # Haskap fault is marked on the operation it interrupted instead (_mark_fault).
    def _outcome(self) -> None:
        if self.live or self.phase not in ("failed", "paused", "stopped"):
            return
        fault = ((self.ex or {}).get("run") or {}).get("fault")
        if fault is not None:
            # A Haskap fault is no agent: it is marked on the operation it
            # interrupted, not drawn as a stage of its own.
            self._mark_fault(fault)
            return

        label = {"paused": "Paused", "stopped": "Stopped", "failed": "Failed"}[self.phase]
        stop = [n for n in self.nodes.values() if n["kind"] in ("agent", "helper", "check")
                and n["state"] in ("failed", "paused", "stopped", "interrupted")]
        stop.sort(key=lambda n: n["end"] or n["start"] or "")
        where = stop[-1] if stop else None
        if where is None:
            # No card stopped (the run ended before any work it records): the
            # ending follows the last work that ran, else the first step, so
            # the process stays one connected graph.
            ran = [n for n in self.nodes.values() if not n["parent"] and n["kind"] != "outcome"
                   and n["state"] not in ("planned", "not_reached", "skipped", "not_applicable")]
            ran.sort(key=lambda n: n["end"] or n["start"] or "")
            where = ran[-1] if ran else self.nodes.get("step:ticket")
        top = where
        while top is not None and top.get("parent") and top["parent"] in self.nodes:
            top = self.nodes[top["parent"]]
        # Beside the agent it stopped on, so the failure reads where it happened.
        last_row = (top["row"] if top is not None and top["row"] else
                    self.rows[-1]["id"] if self.rows else self._extra_row("other"))
        links = []
        for i, e in enumerate(self.audit):
            if isinstance(e, events.RunFailed | events.RunInterrupted | events.BudgetExceeded):
                links.append({"kind": "op", "id": f"event:{i}", "label": "How the run stopped"})
        self._node("outcome", kind="outcome", label=label,
                   sub=self.label,
                   row=last_row, order=(top["order"] + 0.5) if top is not None else 90,
                   state=self.phase, planned=False, detail=_short(self.names.text(
                       self.view.decision.meaning or self.view.decision.reason, 300), 300),
                   links=links[-1:])
        if top is not None:
            # A stop on a helper reads from its top-level agent.
            self._edge(top["id"], "outcome", "failure", label="", state="failed")

    # Puts the fault's annotation on the node of the operation it interrupted (in the round
    # it happened) and sets that node interrupted, or failed when the record says it failed;
    # nothing is marked when the records do not establish where.
    def _mark_fault(self, fault: dict) -> None:
        xid = fault.get("execution") or ""
        target = None
        if fault.get("operation") == "acceptance_tests":
            target = self.nodes.get("step:acceptance_tests")
        if target is None and xid:
            target = next((n for n in self.nodes.values()
                           if any(lk.get("id") == xid for lk in n.get("links") or [])), None)
        note = {"exact": bool(fault.get("exact")), "round": fault.get("round") or 0,
                "candidate_id": fault.get("candidate_id") or "",
                "summary": "Haskap fault here" + ("" if fault.get("exact") else " (inferred)"),
                "where": fault.get("operation_label") or "", "basis": fault.get("basis") or "",
                "at": fault.get("at") or "", "detail": _short(fault.get("detail"), 600),
                "paths": list(fault.get("paths") or [])}
        if target is None:
            return
        target["fault"] = note
        r = str(note["round"])
        view = (target.get("rounds_view") or {}).get(r)
        # The work it stopped: interrupted, unless the record says it failed.
        word = "failed" if (self.ex_by_id.get(xid) or {}).get("state") == "failed" else "interrupted"
        if view is not None:
            view.update(state=word, fault=note)
            if str(self.current_round) == r:
                target.update(state=word)
        else:
            target.update(state=word)
        if word == "interrupted":
            target["detail"] = ("Haskap stopped the run during this step"
                                + ("." if note["exact"] else
                                   "; where is inferred from the records (see below)."))
            if view is not None:
                view["detail"] = target["detail"]

    # Returns the round loops among rows: their rows, the latest round, the plan's maximum
    # and the round list.
    def _loops(self, rows: list[dict]) -> list[dict]:
        out = []
        for lp in {r["within"] for r in rows if r["within"]}:
            rounds = [int(e.round) for e in self.audit if isinstance(e, events.RoundStart)]
            n = max(rounds) if rounds else 0
            mx = int(self.params.get("max_rounds") or 0)
            label = (f"Rounds: {n} of up to {mx}" if n and mx else f"Up to {mx} rounds" if mx
                     else "Rounds")
            out.append({"id": lp, "label": label, "rows": [r["id"] for r in rows if r["within"] == lp],
                        "round": n, "max_rounds": mx, "rounds": self._round_list()})
        return out

    # Returns each round for the round selector: its state, what decided it, the
    # candidates it made and the one it revised.
    def _round_list(self) -> list[dict]:
        out = []
        for r in (self.ex or {}).get("rounds") or []:
            cands = [{"key": c["key"], "candidate_id": c["candidate_id"], "state": c["state"],
                      "files": c["files"], "lines": c["lines"], "tests_passed": c["tests_passed"],
                      "parent_key": c["parent_key"],
                      "verdicts": c["verdicts"]} for c in r["candidates"]]
            dec = r.get("decision") or {}
            rev = r.get("revises") or {}
            out.append({
                "number": r["number"], "state": r["state"], "fault": bool(r.get("fault")),
                "decision": dec.get("words", ""), "action": dec.get("action", ""),
                "rationale": _short(self.names.text(dec.get("rationale", ""), 600), 400),
                "revises": ({"round": rev["round"], "candidate_id": rev.get("candidate_id", ""),
                             "commit": _s(rev.get("commit"))[:12]} if rev else None),
                "candidates": cands})
        return out

    # Returns the graph's "run": status, phase, label, times, working count, lineage, team
    # flag, the execution model's state and stop reason, the fault (with whether a node
    # carries it) and the rounds left incomplete.
    def _run(self) -> dict:
        working = sum(1 for n in self.nodes.values() if n["state"] == "working")
        lineage = self._lineage()
        ex_run = (self.ex or {}).get("run") or {}
        fault = ex_run.get("fault")
        return {"id": self.view.run_id, "status": self.status, "phase": self.phase,
                "label": self.label,
                "running": self.live, "started": self.view.started, "ended": self.view.ended,
                "working": working, "resumed_from": self.view.resumed_from, "lineage": lineage,
                "team": bool(self.slot_role), "state": ex_run.get("state", ""),
                "stopped_because": ex_run.get("stopped_because", ""),
                "current_round": self.current_round,
                "fault": ({"exact": bool(fault.get("exact")), "where": fault.get("operation_label", ""),
                           "round": fault.get("round") or 0, "basis": fault.get("basis", ""),
                           "placed": any(n.get("fault") for n in self.nodes.values()),
                           "detail": _short(fault.get("detail"), 600),
                           "paths": list(fault.get("paths") or [])} if fault else None),
                "incomplete": [{"round": x["round"], "label": x["label"], "state": x["state"]}
                               for x in (self.ex or {}).get("incomplete") or []]}

    # Returns the runs this one continues, nearest first (harness.record.lineage.before),
    # each with its id and whether its audit.jsonl was found.
    def _lineage(self) -> list[dict]:
        from harness.record import lineage as runs

        return [{"run_id": d.name, "found": (d / "audit.jsonl").is_file()}
                for d in runs.before(self.run_dir)]


# ------------------------------------------------------------------ the plan

# The same graph model as a run's, built from a compiled definition alone: no run
# directory and no records, so every node is planned. Used through plan_graph (the
# Workflows page's "View graph", the setup page's plan graph and review graph) and by
# loop_graph.fragment.
class _PlanBuilder(_Builder):
    # Sets the builder's state for a plan with no run (live True so nodes stay planned) and
    # the entry each agent would begin on from the team view (its first available chain entry).
    def __init__(self, definition: dict, team: dict | None) -> None:
        self.run_dir = Path(".")
        self.raw, self.destination = [], None
        self.view = None
        self.audit = []
        self.saved = definition
        self.params = (definition or {}).get("parameters") or {}
        self.agents_def = self.params.get("agents") if isinstance(
            self.params.get("agents"), dict) else {}
        self.names = _Names([], definition)
        # Planned, not ended: nodes stay "planned"; conditional ones say when.
        self.live = True
        self.status, self.phase = "planned", "planned"
        self.label = "Plan preview: nothing has run"
        self.published, self.elig = False, None
        self.pub_state, self.pub_words = "none", ""
        self.nodes, self.edges, self.rows = {}, {}, []
        self.slot_role, self.role_slots = {}, {}
        self.invs, self.by_node = [], {}
        self.current_round = 0
        self.loop_rows = set()
        self.ex, self.ex_by_id = None, {}
        self.inv_tools, self.blockers, self.available = {}, {}, []
        # The entry each agent will begin on, when the team view says (the
        # first available entry of its chain); else its primary.
        self.begins = {}
        for a in (team or {}).get("agents") or []:
            chain = [c for c in a.get("chain") or [] if isinstance(c, dict)]
            first = next((c for c in chain if c.get("available")), None)
            if a.get("id") and first is not None:
                self.begins[str(a["id"])] = {"model": first.get("model"),
                                             "route": first.get("route")}

    # Builds the planned graph: the team's nodes with the workflows they belong to and the
    # plan's rules on conditional steps, the plan's edges with revision and escalation
    # branches drawn as conditional, and the stack's components.
    # Returns: the graph dict ("run" marked as a preview).
    def plan(self) -> dict:
        from harness.catalog import agent_settings

        self._team()
        effective = agent_settings.recorded(self.params)
        stack = (self.saved or {}).get("stack") or {}
        steps = {st.get("id"): st for st in (stack.get("plan") or {}).get("steps") or []}
        slots = {sl.get("id"): sl for sl in (stack.get("plan") or {}).get("slots") or []}
        # The names of the workflows the plan records.
        from harness.workflow import stack as stack_mod

        comps = stack_mod.names((self.saved or {}).get("parameters"))
        shorts = dict(comps)
        with contextlib.suppress(Exception):
            from harness.workflow import blueprints as bp_mod

            shorts.update({k: b.short or b.name for k, b in bp_mod.blueprints().items()})
        conditions = self._conditions()
        for n in self.nodes.values():
            n["state"], n["planned"] = "planned", True
            sid = n.get("agent") if n["kind"] == "agent" else ""
            if sid in effective:
                n["agent_settings"] = agent_settings.describe(effective[sid])
            step = n.get("step") or ""
            owner = (slots.get(sid) or {}).get("component", "") if sid else ""
            owners = [owner] if owner else list((steps.get(step) or {}).get("components") or [])
            n["components"] = [comps.get(x, x) for x in owners]
            when = conditions.get(sid or step, "")
            if when:
                # The plan's own rule for when it runs: what triggers it.
                n["conditional"] = True
                part = next((x.get("part") for x in (self.saved or {}).get("slots") or []
                             if isinstance(x, dict) and x.get("id") == sid), "")
                n["condition"] = {"rule": when, "short": short_rule(when),
                                  "tag": short_rule(when, tag=True),
                                  "required": part != "conditional", "rounds": {}}
                n["detail"] = "Runs " + when[:1].lower() + when[1:]
            elif n["conditional"]:
                # A conditional slot whose plan states no rule: said as that, no rule invented.
                n["detail"] = "Runs only on a condition the plan does not state."
            elif n["kind"] == "helper":
                n["detail"] = ""           # its assignment says it, once
            else:
                n["detail"] = "Planned. Nothing has run."
            if n["components"]:
                n["detail"] += " Part of " + " and ".join(n["components"]) + "."
        self._edges()
        # The conditional branches, drawn as such: a revision round when a
        # review asks for changes, the escalation summary when the run stops.
        said: set[str] = set()
        for e in sorted(self.edges.values(), key=lambda e: e["id"]):
            e["state"] = "planned"
            if e["kind"] == "revision":
                e["label"] = "If no candidate is eligible" + (
                    f" (up to {self.params.get('max_rounds')} rounds)"
                    if self.params.get("max_rounds") else "")
            to = self.nodes.get(e["to"]) or {}
            if e["kind"] == "handoff" and to.get("condition"):
                e["conditional"] = True
                # The rule on the branch it governs: into the step's own slot
                # member when it has one (not an operation drawn beside it).
                step = to.get("step") or next((st.get("id") for st in steps.values()
                                               if st.get("slot") and st.get("slot") == to.get("agent")), "")
                own = (steps.get(step) or {}).get("slot")
                governs = not own or to.get("agent") == own or f"agent:{own}" not in self.nodes
                if not e["label"] and governs and e["to"] not in said:
                    e["label"] = to["condition"]["short"]
                    said.add(e["to"])
        coord = [n["id"] for n in self.nodes.values() if n["role"] == "synthesizer"]
        builders = [n["id"] for n in self.nodes.values() if n["role"] == "builder"
                    and not n["parent"]]
        for c in coord:
            for b in builders:
                if f"revision:{c}->{b}" not in self.edges:
                    self._edge(c, b, "revision", label="If no candidate is eligible",
                               state="planned")
        esc = [n["id"] for n in self.nodes.values() if n["role"] == "escalation"
               and not n["parent"]]
        src = "step:gate" if "step:gate" in self.nodes else (coord[0] if coord else "")
        for x in esc:
            rule = (self.nodes[x].get("condition") or {}).get("short") or "If the run stops"
            self._edge(src, x, "handoff", label=rule, state="planned")
            self.edges[f"handoff:{src}->{x}"]["conditional"] = True
        order = {r["id"]: i for i, r in enumerate(self.rows)}
        nodes = sorted(self.nodes.values(), key=lambda n: (order.get(n["row"], 99), n["order"],
                                                           n["id"]))
        used = {n["row"] for n in nodes}
        rows = [r for r in self.rows if r["id"] in used]
        loops = []
        for lp in {r["within"] for r in rows if r["within"]}:
            mx = int(self.params.get("max_rounds") or 0)
            loops.append({"id": lp, "label": f"Up to {mx} rounds" if mx else "Rounds",
                          "rows": [r["id"] for r in rows if r["within"] == lp], "round": 0,
                          "max_rounds": mx})
        return {
            "run_id": "", "schema": 1,
            "run": {"id": "", "status": "planned", "phase": "planned", "label": self.label,
                    "running": False, "preview": True, "started": "", "ended": "",
                    "working": 0, "resumed_from": "", "lineage": [],
                    "team": bool(self.slot_role)},
            "rows": [{k: r[k] for k in ("id", "label", "within")} for r in rows],
            "loops": loops,
            "nodes": nodes,
            "edges": sorted(self.edges.values(), key=lambda e: e["id"]),
            "states": {k: STATE_LABEL[k] for k in STATES},
            "setting_choices": agent_settings.declarations(),
            "review_warnings": list(self.params.get("review_warnings") or []),
            # A part shown as its workflow's option or as Haskap's reviews (blueprints.PARTS):
            # marked, so the plan's list of workflows leaves it out.
            "stack": {"components": [{"id": x, "name": comps.get(x, x), "short": shorts.get(x, x),
                                      **({"part": True} if _hidden_part(x) else {})}
                                     for x in stack.get("components") or []],
                      "plan_sha256": stack.get("plan_sha256", "")},
        }

    # Returns {step or slot id: the condition it runs under}, from the plan's steps, else the
    # build workflow's own words (dependency check, escalation, coordinator defaults).
    def _conditions(self) -> dict[str, str]:
        out: dict[str, str] = {}
        plan = ((self.saved or {}).get("stack") or {}).get("plan") or {}
        for st in plan.get("steps") or []:
            if st.get("when"):
                out[st["id"]] = st["when"]
        with contextlib.suppress(Exception):
            from harness.workflow import presentation

            if not plan:
                for sid, w in presentation.BUILD_STEPS.items():
                    if not callable(w) and w[1]:
                        out.setdefault(sid, w[1])
            out.setdefault("dependency-check", presentation.BUILD_STEPS["deps"][1])
            out.setdefault("escalation", presentation.BUILD_STEPS["escalate"][1])
            out.setdefault("coordinator", out.get("decide", ""))
        return {k: v for k, v in out.items() if v}


# Draws a compiled definition (harness.workflow.v4.canonical) as the run graph's node
# and edge model with planned states only, decorated with blueprint owners, hand-off
# artifacts, required helpers and gates (blueprint_graph.decorate), and a "version" digest.
# Inputs: team is the setup page's team view (agents.team_view), for the chain entry each
#   agent would begin on; machine=True keeps loop workflows as their state machines
#   (blueprint_graph.decorate).
# Reads no run records and sends no model request.
def plan_graph(compiled_plan: dict, team: dict | None = None, *, machine: bool = False) -> dict:
    out = _PlanBuilder(compiled_plan, team).plan()
    # A plan of workflow blueprints: owners, the artifacts handed between
    # them, required helpers, Haskap's gates (harness.ui.blueprint_graph).
    from harness.ui import blueprint_graph

    out = blueprint_graph.decorate(out, compiled_plan, machine=machine)
    out["version"] = hashlib.sha256(json.dumps(out, sort_keys=True, default=str)
                                    .encode()).hexdigest()[:20]
    return out


__all__: Sequence[str] = ("STATES", "STATE_LABEL", "build", "plan_graph")
