# harness/ui/process_graph.py
# Purpose: Draws a run's graph as the whole process across its lineage, on the structure of its plan preview.
# Used by: harness.ui.run_graph, harness.record.truthful.
#
# A run's Graph as the whole process: the same structure as its preview, with what
# actually happened drawn on it, across every run of its lineage. A run's records alone
# (run_graph) give one card per team role and say nothing of work a run it continues
# did; without this a resumed run would read "Skipped" or "Planned" where the work was
# done before it, and a loop run would draw unconnected role boxes.
# lineage: the run and the runs it continues, oldest first (resumed from another, or
# started again from a newer base). apply: for a plan of loop workflows, the plan's own
# graph (run_graph.plan_graph, loop_graph.plan) with the lineage's records on it: each
# state with how many times the loop entered it, in which runs, how it last left it and
# its result; transitions taken drawn as taken (with counts) and the others dimmed; the
# state the run is at marked; a later run's resumption from an ending drawn as a resume
# edge; hand-offs on the later loop's input card; composed workflows as groups; and why
# a step did not happen. Cards outside the machine are the role cards of the latest run
# of the lineage that did the work, said as done "in run ..." or "taken up, not made
# again". Any other run keeps its connected flow with the same lineage merge.
# Only the records are read: nothing asks a model, starts a tool or writes a record.
# harness.record.truthful uses continued_requests only.

from __future__ import annotations

import contextlib
import copy
import re
from pathlib import Path
from typing import Any

# A card's states that say work was done (or is being done) there.
DID = ("working", "waiting", "queued", "paused", "completed", "blocked", "failed", "warning",
       "interrupted", "stopped", "refused")
# A run's endings that are a pause (resuming goes on from the same state).
PAUSED = ("paused_by_owner", "paused_limit", "paused_budget", "escalated_request_bound",
          "escalated_deadline", "paused_scope")
# The fields that place a card in the drawing. A card copied from the run
# that did the work keeps these from the card it replaces (this run's or the
# plan's); everything else, what happened, comes from that run.
_PLACE = ("id", "row", "order", "owner", "haskap", "parent", "attached_to", "components",
          "kind")
_STEP = re.compile(r"the '([\w-]+)' step's")
# A loop's record of a role it never got to (harness.loop.engine.record_unused):
# "The loop did not reach a final verdict …", "… made no evaluation call".
_NOT_REACHED = re.compile(r"(?i)^the loop (did not reach|did not build|made no)\b")
# Earlier runs' grids, by (path, size, mtime): drawn again only when the log
# changes. Cleared whole past 64 entries (a bound, not an LRU).
_GRIDS: dict[tuple[str, int, int], dict] = {}


# Returns a run id as the page says it: the first 6 characters after its "run-" prefix.
def short(run_id: str) -> str:
    return str(run_id).removeprefix("run-")[:6]


# Returns v as a string ("" for None).
def _s(v: Any) -> str:
    return "" if v is None else str(v)


# ------------------------------------------------------------------ lineage

# Lists this run and the runs it continues, oldest first, as every resume reads them
# (harness.record.lineage.walk with newer_base=True).
# Inputs: raw is this run's audit rows when the caller has read them already.
# Returns: [{"dir", "id", "short", "raw", "how"}], where "how" is how the next run
#   continues this one ("resumed", "newer_base") and "" for the run itself; a continued
#   run with no audit.jsonl is left out.
def lineage(run_dir: Path, raw: list[dict] | None = None) -> list[dict]:
    from harness.record import lineage as runs
    from harness.ui import reader

    run_dir = Path(run_dir)
    out = [{"dir": d, "id": d.name, "short": short(d.name), "how": how,
            "raw": (raw if raw is not None and d == run_dir else reader._raw_audit(d))}
           for d, how in runs.walk(run_dir, newer_base=True)
           if d == run_dir or (d / "audit.jsonl").is_file()]
    return out[::-1]


# Returns an earlier run's own graph (run_graph.grid: its role cards from its records).
# Side effects: Caches it in _GRIDS by (path, size, mtime) of audit.jsonl (the cache is
#   cleared past 64 entries); a run whose log cannot be stat'ed is drawn every time.
def grid(run_dir: Path) -> dict:
    from harness.ui import run_graph

    run_dir = Path(run_dir)
    try:
        st = (run_dir / "audit.jsonl").stat()
        key = (str(run_dir), st.st_size, st.st_mtime_ns)
    except OSError:
        key = None
    if key is not None and key in _GRIDS:
        return _GRIDS[key]
    g = run_graph.grid(run_dir)
    if key is not None:
        if len(_GRIDS) > 64:
            _GRIDS.clear()
        _GRIDS[key] = g
    return g


# ------------------------------------------------------------------- apply

# Draws the run's graph g as the whole process (see the module paragraph).
# Inputs: raw is this run's audit rows, if read already.
# Returns: for a plan of loop workflows, a new graph from _loop_process (g is used when
#   that plan graph cannot be drawn); for any other run, g changed in place: lineage
#   cards merged, unjoined cards connected by the plan's branches, and why-not lines.
def apply(g: dict, run_dir: Path, raw: list[dict] | None = None) -> dict:
    from harness.ui import reader

    run_dir = Path(run_dir)
    chain = lineage(run_dir, raw)
    try:
        definition = reader.reader_workflow(run_dir)
    except Exception:  # noqa: BLE001 - a run without a readable definition keeps its own graph
        definition = None
    plan = ((definition or {}).get("stack") or {}).get("plan") if isinstance(definition, dict) else None
    phases = (plan or {}).get("phases") if isinstance(plan, dict) else None
    grids = [grid(x["dir"]) for x in chain[:-1]] + [g]
    if isinstance(phases, list) and any(isinstance(p, dict) and p.get("kind") == "loop"
                                        for p in phases):
        with contextlib.suppress(_NoPlanGraph):
            return _loop_process(g, chain, grids, definition, run_dir)
    if len(chain) > 1:
        _merge_cards(g, chain, grids)
    if isinstance(definition, dict):
        _connect(g, definition)
    _why_not(g.get("nodes") or [])
    return g


# Gives each step card that did not happen a line saying why ("Not reached", or the
# first clause of its skip reason); cards that already have a line are kept.
# Side effects: Changes nodes in place.
def _why_not(nodes: list[dict]) -> None:
    for n in nodes:
        if n.get("line") or n.get("kind") not in ("agent", "check", "human", "helper", "io"):
            continue
        if n.get("state") == "not_reached":
            n["line"] = "Not reached"
        elif n.get("state") == "skipped":
            why = _s(n.get("result") or n.get("detail")).strip()
            why = re.split(r"(?<=[.;])\s|\s\(", why, maxsplit=1)[0].rstrip(".;") if why else ""
            why = why.removeprefix("Skipped: ")
            n["line"] = why[:1].upper() + why[1:] if why else "Skipped"


# Joins cards the run's records join to nothing (a conditional step that did not happen)
# where the plan joins them, drawn as not taken (or planned while running), and joins an
# unjoined "outcome" card after the last work that finished.
# Side effects: Appends edges to g in place; a plan this catalogue cannot draw adds nothing.
def _connect(g: dict, definition: dict) -> None:
    from harness.ui import run_graph

    nodes = {n["id"]: n for n in g.get("nodes") or []}
    joined = {x for e in g.get("edges") or [] for x in (e.get("from"), e.get("to"))}
    if "outcome" in nodes and "outcome" not in joined:
        # How a run that stopped between two steps ended (paused, stopped):
        # after the last work it finished.
        last = max((n for n in nodes.values() if n.get("kind") in ("agent", "check", "human")
                    and not n.get("parent") and n.get("state") in DID and (n.get("end") or n.get("start"))),
                   key=lambda n: str(n.get("end") or n.get("start")), default=None)
        if last is not None:
            g.setdefault("edges", []).append({"id": f"handoff:{last['id']}->outcome", "from": last["id"],
                                              "to": "outcome", "kind": "handoff", "state": "done",
                                              "label": "", "conditional": False})
            joined |= {last["id"], "outcome"}
    alone = [nid for nid, n in nodes.items() if nid not in joined and not n.get("parent")
             and n.get("kind") in ("agent", "check", "human")]
    if not alone:
        return
    try:
        pg = run_graph.plan_graph(definition)
    except Exception:  # noqa: BLE001 - a plan this catalogue cannot draw: as recorded
        return
    run = g.get("run") or {}
    over = not run.get("running") and run.get("status") not in ("", "unknown", "running")
    have = {e["id"] for e in g.get("edges") or []}
    for e in pg.get("edges") or []:
        ends = (e.get("from"), e.get("to"))
        if e["id"] in have or not set(ends) & set(alone) or not all(x in nodes for x in ends):
            continue
        g.setdefault("edges", []).append({**copy.deepcopy(e), "state": "untaken" if over else "planned",
                                          "conditional": True})
        have.add(e["id"])


# Raised by _loop_process when a loop plan's graph cannot be drawn; apply then falls
# back to the run's own graph.
class _NoPlanGraph(Exception):
    pass


# Tells whether card n is in a state that says work was done or is being done (DID).
def _did(n: dict | None) -> bool:
    return bool(n) and n.get("state") in DID


# Returns every resume_take_up record of the lineage, each with "_run", the index of the
# run that recorded it.
def _taken_ups(chain: list[dict]) -> list[dict]:
    out = []
    for k, x in enumerate(chain):
        for r in x["raw"]:
            if isinstance(r, dict) and r.get("event") == "resume_take_up":
                out.append({**r, "_run": k})
    return out


# Cards about the run's own candidate and ending, never an earlier run's: the
# final checks, your approval or reading, how the run ended.
OWN = ("step:gate", "step:approve", "step:report", "step:read", "outcome")


# Finds card nid as the latest run of the lineage that worked on it has it.
# Returns: (card, index k of that run in the chain); else the latest card found that did
#   no work; (None, -1) when no run has it. A card in OWN is only ever this run's.
def _merged(nid: str, chain: list[dict], grids: list[dict]) -> tuple[dict | None, int]:
    found = None
    for k in range(len(grids) - 1, -1, -1):
        if nid in OWN and k < len(grids) - 1:
            break
        n = next((x for x in grids[k].get("nodes") or [] if x.get("id") == nid), None)
        if n is None:
            continue
        if found is None:
            found = (n, k)
        if _did(n):
            return n, k
    return found if found else (None, -1)


# Marks a card from run k with where its work was done when not in this run ("in_run",
# "Done in run ..." detail, and "taken_up" when a later run took it up), clearing an
# earlier run's Activity links and rounds; a card this run took up is marked "taken_up",
# with "continued", requests and searches when this run went on in the same thread.
# Side effects: Changes card in place.
def _say_where(card: dict, k: int, chain: list[dict], take_ups: list[dict]) -> None:
    last = len(chain) - 1
    role = card.get("role") or ""
    took = [t for t in take_ups if t["_run"] > k and _s(t.get("origin_run_id")) == chain[k]["id"]
            and role and _s(t.get("agent_role")) == role and t.get("kind") in ("answer", "check")]
    # A take-up in this run of work an earlier run of the lineage did.
    mine = [t for t in take_ups if t["_run"] == last and role and _s(t.get("agent_role")) == role
            and t.get("kind") in ("answer", "check")]
    if k == last and not mine:
        return
    if k < last:
        card["in_run"] = {"id": chain[k]["id"], "short": chain[k]["short"]}
        if took:
            card["taken_up"] = {"from": chain[k]["short"], "detail": _s(took[-1].get("detail")),
                                "kind": _s(took[-1].get("kind"))}
        card["detail"] = (f"Done in run {chain[k]['short']}"
                          + ("; taken up by a later run, not made again." if took else ".")
                          + (" " + _s(card.get("detail")) if card.get("detail") else "")).strip()
        # Its Activity entries are that run's, not this one's.
        card["links"] = []
        card.pop("rounds_view", None)
    elif mine:
        origin = _s(mine[-1].get("origin_run_id"))
        card["taken_up"] = {"from": short(origin), "detail": _s(mine[-1].get("detail")),
                            "kind": _s(mine[-1].get("kind"))}
        asked = continued_requests(chain[last]["raw"], mine[-1])
        if asked:
            # Taken up, then continued in this run in the same thread (its own
            # calls' requests): this run's work, never said as plain "taken up".
            card["taken_up"].update(continued=True, requests=asked,
                                    searches=_searches(chain[last]["dir"], role))


# Returns the requests this run's own plan_call records made in the conversation of a
# call it took up (replayed calls excluded); 0 when it only took it up.
def continued_requests(rows: list[dict], take_up: dict) -> int:
    conv = _s(take_up.get("conversation_id"))
    return sum(int(r.get("requests") or 0) for r in rows if conv and isinstance(r, dict)
               and r.get("event") == "plan_call" and _s(r.get("conversation_id")) == conv
               and r.get("outcome") != "replayed") if conv else 0


# Returns the web searches role recorded in the run's research.jsonl; 0 when the file
# cannot be read.
def _searches(run_dir: Path, role: str) -> int:
    from harness.record.jsonl import read_jsonl

    try:
        rows = read_jsonl(Path(run_dir) / "research.jsonl")
    except OSError:
        return 0
    return sum(1 for r in rows if isinstance(r, dict) and r.get("kind") == "search"
               and _s(r.get("role") or r.get("agent")) == role)


# Tells whether this run's own record skipped the card's step in one of its rounds (the
# run's own structure, never replaced by an earlier run's work in another round).
def _own_round_skip(n: dict) -> bool:
    return n.get("state") == "skipped" and any(
        isinstance(v, dict) and v.get("state") == "skipped" and str(r).isdigit() and int(r) >= 1
        for r, v in (n.get("rounds_view") or {}).items())


# Returns the rounds a card worked in (its calls'), else its own round, else [].
def _rounds_of(n: dict) -> list[int]:
    got = sorted({int(x["round"]) for x in n.get("runs") or () if isinstance(x, dict)
                  and str(x.get("round") or "").isdigit() and int(x["round"]) >= 1})
    return got or ([int(n["round"])] if str(n.get("round") or "").isdigit()
                   and int(n["round"]) >= 1 else [])


# Merges the lineage into a run of a plan that is not a loop plan: each card this run
# did not work on itself that an earlier run did becomes that run's card (in this run's
# place), said as done there, unless this run's own record skipped it in a round; edges
# between two cards that both did work are drawn done.
# Side effects: Changes g's nodes, edges and run["process"] in place.
def _merge_cards(g: dict, chain: list[dict], grids: list[dict]) -> None:
    take_ups = _taken_ups(chain)
    nodes = g.get("nodes") or []
    for i, n in enumerate(nodes):
        if n.get("kind") not in ("agent", "check", "human", "helper") or _did(n):
            if _did(n):
                _say_where(n, len(chain) - 1, chain, take_ups)
            continue
        got, k = _merged(n["id"], chain, grids)
        if got is None or not _did(got) or k == len(chain) - 1:
            continue
        if _own_round_skip(n):
            # Skipped in this run's round, as its record says; the earlier
            # run's work stays that run's, said in the details only.
            n["earlier"] = {"id": chain[k]["id"], "short": chain[k]["short"],
                            "rounds": _rounds_of(got)}
            continue
        card = copy.deepcopy(got)
        for f in _PLACE:
            if f in n:
                card[f] = n[f]
        _say_where(card, k, chain, take_ups)
        nodes[i] = card
    for n in nodes:
        if n.get("in_run") or n.get("taken_up"):
            _line(n)
    states = {n["id"]: n.get("state") for n in nodes}
    for e in g.get("edges") or []:
        if e.get("state") == "planned" and _did({"state": states.get(e.get("from"))}) \
                and _did({"state": states.get(e.get("to"))}):
            e["state"] = "done"
            e.pop("rounds_view", None)
    g.setdefault("run", {})["process"] = {"lineage": [x["short"] for x in chain]}


# Sets the card's few words of where its work was done ("In run ffd481", "Taken up from
# run 4fdbc2"), or for a Haskap step or an ending, how it stands.
# Side effects: Sets n["line"] in place (unchanged when none of the cases applies).
def _line(n: dict) -> None:
    from harness.ui.run_graph import STATE_LABEL

    word = STATE_LABEL.get(n.get("state") or "", n.get("state") or "")
    where = (n.get("in_run") or {}).get("short")
    kind = n.get("kind")
    agent = kind in ("agent", "helper")
    if where:
        # An agent's card has room for a few words beside its connection.
        n["line"] = f"In run {where}" if agent else (
            ("Reached" if kind == "outcome" else "Done") if n.get("state") in
            ("completed", "warning", "blocked") else word) + f" in run {where}"
    elif (n.get("taken_up") or {}).get("continued") and kind != "outcome":
        n["line"] = "Continued here"     # the details say from where, and its requests
    elif n.get("taken_up") and kind != "outcome":
        kept = n["taken_up"].get("kind") == "check"
        n["line"] = ((("Kept: " if kept else "Taken up: ") if agent else
                      ("Kept from run " if kept else "Taken up from run ")) + n["taken_up"]["from"])
    elif kind == "outcome":
        n["line"] = "Reached" if n.get("visits") else word
    elif kind in ("check", "human") and str(n.get("id", "")).startswith("state:"):
        n["line"] = word if n.get("current") or not n.get("visits") else (
            "Not a pass" if n.get("state") == "warning" else "This run")
    if kind == "outcome" and n.get("sub") and n.get("outcome") \
            and n["sub"].lower() != " ".join(str(n["outcome"]).split("_")):
        # Two endings of one kind ("Bounds reached"): which one this is.
        n["line"] = f"{n['sub']} · {_lc(n.get('line') or word)}"


# -------------------------------------------------------------- the loops

# Collects every loop decision, call and take-up of the lineage, by state.
# Inputs: specs maps each loop blueprint to its LoopSpec dict (_specs).
# Returns: {"states": {(blueprint, state): visits, by_run, exits, calls, taken_up,
#   links, doc_rules, doc_updates}, "trans": {(blueprint, from, to): run indexes},
#   "last": {blueprint: (state, run)}, "ended": {blueprint: loop_outcome},
#   "status": [each run's ticket_outcome status], "last_decision"}. An unreadable audit
#   log adds nothing.
def _walk(chain: list[dict], specs: dict[str, dict]) -> dict:
    from harness.ui import reader

    st: dict[tuple[str, str], dict] = {}
    trans: dict[tuple[str, str, str], list[int]] = {}
    last: dict[str, tuple[str, int]] = {}
    ended: dict[str, dict] = {}
    seen_bp: set[str] = set()
    status: list[str] = []
    cur_bp = ""
    open_calls: dict[tuple, dict] = {}
    idents: dict[tuple, int] = {}
    current_run = len(chain) - 1
    last_decision: tuple[str, str, str] | None = None

    # Returns the record of state s of blueprint bp, creating an empty one.
    def at(bp: str, s: str) -> dict:
        return st.setdefault((bp, s), {"visits": 0, "by_run": {}, "exits": [], "calls": [],
                                       "taken_up": [], "links": []})

    # Returns the state blueprint bp is in now: its latest recorded state, else its start.
    def state_now(bp: str) -> str:
        if bp in last:
            return last[bp][0]
        return _s((specs.get(bp) or {}).get("start"))

    for k, x in enumerate(chain):
        try:
            audit = reader.read_audit(x["dir"]) if k < current_run else None
        except Exception:  # noqa: BLE001 - an unreadable earlier log adds nothing
            audit = []
        if audit is None:
            try:
                audit = reader.read_audit(x["dir"])
            except Exception:  # noqa: BLE001
                audit = []
        run_status = ""
        cur_bp = ""
        for i, e in enumerate(audit):
            ev = e.EVENT
            if ev == "loop_started":
                cur_bp = e.blueprint
                start = _s((specs.get(cur_bp) or {}).get("start"))
                if cur_bp not in seen_bp and start:
                    # Its first state, entered as it starts.
                    seen_bp.add(cur_bp)
                    first = at(cur_bp, start)
                    first["visits"] += 1
                    first["by_run"][k] = first["by_run"].get(k, 0) + 1
                    last[cur_bp] = (start, k)
            elif ev == "loop_decision":
                bp = e.blueprint or cur_bp
                cur_bp = bp
                if bp not in seen_bp:
                    seen_bp.add(bp)
                    first = at(bp, e.from_state)
                    first["visits"] += 1
                    first["by_run"][k] = first["by_run"].get(k, 0) + 1
                frm = at(bp, e.from_state)
                frm["exits"].append({"to": e.to_state, "guard": e.guard, "run": k,
                                     "iteration": e.iteration, "by": e.by, "ts": _ts(e)})
                if k == current_run:
                    frm["links"].append(i)
                to = at(bp, e.to_state)
                to["visits"] += 1
                to["by_run"][k] = to["by_run"].get(k, 0) + 1
                trans.setdefault((bp, e.from_state, e.to_state), []).append(k)
                last[bp] = (e.to_state, k)
                last_decision = (bp, e.from_state, e.to_state)
            elif ev == "loop_outcome":
                ended[e.blueprint or cur_bp] = {"kind": _s(e.kind), "status": _s(e.status), "run": k,
                                                "best": dict(e.best or {}),
                                                "iterations": int(e.iterations or 0)}
            elif ev == "loop_handoff":
                cur_bp = ""
            elif ev == "ticket_outcome":
                run_status = _s(getattr(e, "status", ""))
            elif ev == "role_started":
                # The call's Activity id, as run_graph names an invocation.
                ident = (e.role.value, _s(e.builder_id), _s(e.candidate_id), int(e.round or 0))
                nth = idents.get((k, ident), 0)
                idents[(k, ident)] = nth + 1
                if not cur_bp and k and last_decision:
                    # A resumed run goes on in the loop its lineage was in before
                    # its own first decision: its first call (the paused build,
                    # under its own round) is that loop's.
                    cur_bp = last_decision[0]
                if not cur_bp:
                    continue
                s = state_now(cur_bp)
                call = {"run": k, "role": e.role.value, "candidate_id": _s(e.candidate_id),
                        "round": int(e.round or 0), "start": _ts(e), "end": "", "outcome": "",
                        "state": s, "bp": cur_bp, "index": i if k == current_run else -1,
                        "link": "agent:" + ":".join(str(x) for x in (*ident, nth))
                        if k == current_run else ""}
                at(cur_bp, s)["calls"].append(call)
                open_calls[(k, e.role.value, _s(e.builder_id), _s(e.candidate_id), e.round)] = call
            elif ev == "role_ended":
                c = open_calls.pop((k, e.role.value, _s(e.builder_id), _s(e.candidate_id), e.round), None)
                if c is not None:
                    c["end"], c["outcome"] = _ts(e), _s(getattr(e, "outcome", ""))
                    c["detail"] = _s(getattr(e, "detail", ""))
            elif ev == "documentation_rule" and cur_bp:
                at(cur_bp, state_now(cur_bp)).setdefault("doc_rules", []).append(
                    (bool(e.applies), _s(getattr(e, "detail", ""))))
            elif ev == "documentation_update" and cur_bp:
                # Haskap's verdict on that build's update is its call's.
                s = at(cur_bp, state_now(cur_bp))
                s.setdefault("doc_updates", []).append(_s(e.outcome))
                c = next((c for c in reversed(s["calls"]) if c["run"] == k
                          and c["role"] == "documentation" and c["round"] == int(e.round or 0)), None)
                if c is not None:
                    c["update"] = _s(e.outcome)
            elif ev == "resume_take_up":
                m = _STEP.search(_s(e.detail))
                # The loop whose step it names: the one at work, else the one
                # the lineage's latest decision was in (a resumed run takes its
                # calls up before its first decision of its own).
                fits = [b for b, sp in specs.items() if m and m.group(1) in (sp.get("states") or {})]
                bp = (cur_bp if cur_bp in fits else last_decision[0]
                      if last_decision and last_decision[0] in fits else fits[0] if fits else "")
                if m and bp and e.kind in ("answer", "check"):
                    at(bp, m.group(1))["taken_up"].append(
                        {"run": k, "from": short(e.origin_run_id), "detail": _s(e.detail),
                         "role": _s(getattr(e.agent_role, "value", e.agent_role) or "")})
        status.append(run_status)
    return {"states": st, "trans": trans, "last": last, "ended": ended, "status": status,
            "last_decision": last_decision}


# Returns an event's ts as ISO text, or "" when it has none.
def _ts(e) -> str:
    with contextlib.suppress(Exception):
        return e.ts.isoformat()
    return ""


# Returns each loop phase's "loop" spec dict from the definition's plan, by blueprint id.
def _specs(definition: dict) -> dict[str, dict]:
    plan = ((definition or {}).get("stack") or {}).get("plan") or {}
    return {_s(p.get("blueprint")): p["loop"] for p in plan.get("phases") or []
            if isinstance(p, dict) and p.get("kind") == "loop" and isinstance(p.get("loop"), dict)}


# The move a later run makes that no plan declares: going on with bounds the
# owner raised (the loop engine's ``owner`` guard).
RESUME_WORDS = {"owner": "bounds you raised"}


# Returns text with its first letter in lower case.
def _lc(text: str) -> str:
    return text[:1].lower() + text[1:]


# Returns a recorded guard in words ("" for none or "else"), including the resume moves
# no plan declares (RESUME_WORDS); a guard that cannot be parsed is its id in words.
def _guard_words(guard: str) -> str:
    from harness.ui import loop_graph as lg

    if guard in ("", "else"):
        return ""
    if guard in RESUME_WORDS:
        return RESUME_WORDS[guard]
    try:
        return lg.guard_words(guard, False)
    except Exception:  # noqa: BLE001 - a guard this version cannot parse: as recorded
        return " ".join(guard.split("_"))


# Builds a loop plan run's graph: the plan graph's states, cards and edges with the
# lineage's records on them (see the module paragraph).
# Inputs: grids are each run's own graph, oldest first, with g last.
# Returns: a new graph built on g with rows, nodes, edges, stack, groups and
#   run["process"], drawn as the workflow view (workflow_view.view run=True).
# Errors: _NoPlanGraph when the plan graph cannot be drawn or has no loop states.
def _loop_process(g: dict, chain: list[dict], grids: list[dict], definition: dict,
                  run_dir: Path) -> dict:
    from harness.ui import composition, run_graph

    try:
        pg = run_graph.plan_graph(definition, machine=True)
    except Exception as exc:
        raise _NoPlanGraph from exc
    if not any(str(n.get("id", "")).startswith("state:") for n in pg.get("nodes") or []):
        # A plan of loops saved without the blueprint format's marker: its
        # phases drawn the same way.
        from harness.ui import loop_graph

        try:
            pg = loop_graph.plan(pg, definition)
        except Exception as exc:
            raise _NoPlanGraph from exc
    if not any(str(n.get("id", "")).startswith("state:") for n in pg.get("nodes") or []):
        raise _NoPlanGraph
    specs = _specs(definition)
    w = _walk(chain, specs)
    take_ups = _taken_ups(chain)
    run = g.get("run") or {}
    live = bool(run.get("running"))
    last_status = next((s for s in reversed(w["status"]) if s), "") if not live else ""
    this_status = w["status"][-1] if w["status"] else ""
    # Over: nothing more will happen in this lineage until someone starts
    # another run. A paused run is not over: what it has not reached is
    # still ahead of it (planned), and resuming goes on from where it is.
    paused = not live and (this_status or run.get("status") or "") in PAUSED
    over = not live and not paused and bool(this_status or run.get("status") not in
                                            ("", "unknown", "running"))
    nodes = {n["id"]: n for n in pg["nodes"]}
    labels = {n["id"]: n.get("label") or "" for n in pg["nodes"]}
    out_nodes: list[dict] = []
    dropped: set[str] = set()
    cur_bp = w["last_decision"][0] if w["last_decision"] else ""
    for n in pg["nodes"]:
        nid = n["id"]
        if nid.startswith("state:"):
            out_nodes.append(_state_card(n, nodes, w, chain, specs, live=live, over=over,
                                         status=this_status or run.get("status") or "",
                                         labels=labels))
            continue
        if nid.startswith("io:"):
            # What an earlier loop hands a later one (its input card): handed
            # or not is read with the hand-offs (_edges).
            card = copy.deepcopy(n)
            card["state"] = "not_reached" if over else "planned"
            out_nodes.append(card)
            continue
        if n.get("parent") and n.get("kind") == "helper":
            # A planned helper under a card that did work: the run's own
            # helpers stand in its place (added with their lead below).
            top = nodes.get(n["parent"]) or {}
            got, _k = _merged(top.get("id", ""), chain, grids)
            if _did(got):
                dropped.add(nid)
                continue
        got, k = _merged(nid, chain, grids)
        if got is None:
            # Never recorded by any run: the plan's card, not reached once the run is over.
            card = copy.deepcopy(n)
            card["planned"] = True
            if over:
                card["state"] = "not_reached"
            out_nodes.append(card)
            continue
        card = copy.deepcopy(got)
        for f in _PLACE:
            if f in n:
                card[f] = copy.deepcopy(n[f])
        card["label"] = n.get("label") or card.get("label")
        if not _did(card) and card.get("state") == "planned" and over:
            card["state"] = "not_reached"
        if card.get("state") == "skipped" and _NOT_REACHED.match(_s(card.get("detail"))):
            # Recorded as skipped because the loop never got there (its
            # verdict, a build): not reached, with the record's reason.
            card["state"] = "not_reached"
        if paused and card.get("state") == "not_reached":
            card["state"] = "planned"
        _say_where(card, k, chain, take_ups)
        out_nodes.append(card)
        # Its helpers and earlier attempts, as that run drew them.
        src = grids[k]
        kids = [x for x in src.get("nodes") or [] if x.get("parent") == nid
                or (x.get("kind") == "attempt" and x.get("attached_to") == nid and k == len(chain) - 1)]
        for x in kids:
            c = copy.deepcopy(x)
            c["row"] = card["row"]
            if k < len(chain) - 1:
                c["in_run"] = {"id": chain[k]["id"], "short": chain[k]["short"]}
                c["links"] = []
            out_nodes.append(c)
    ids = {n["id"] for n in out_nodes}
    # A loop's fan-out helpers that ran: under their state (the run's own cards).
    _loop_helpers(out_nodes, grids, chain, ids, dropped)
    ids = {n["id"] for n in out_nodes}
    by_id = {n["id"]: n for n in out_nodes}
    edges = _edges(pg, by_id, w, chain, run_dir, live=live, over=over)
    # Helpers' delegations, as their runs drew them.
    for k, src in enumerate(grids):
        for e in src.get("edges") or []:
            if e.get("kind") == "delegation" and e.get("from") in ids and e.get("to") in ids \
                    and not any(x["id"] == e["id"] for x in edges):
                edges.append(copy.deepcopy(e))
    edges = [e for e in edges if e.get("from") in ids and e.get("to") in ids
             and e.get("to") not in dropped]
    comp = composition.read(run_dir, chain[-1]["raw"], workflow=definition)
    groups = _groups(pg, out_nodes, w, comp, over=over)
    for n in out_nodes:
        _line(n)
    _why_not(out_nodes)
    rows = pg["rows"]
    used = {n["row"] for n in out_nodes}
    out = {**g, "rows": [r for r in rows if r["id"] in used], "nodes": out_nodes,
           "edges": sorted(edges, key=lambda e: e["id"]), "loops": []}
    out["stack"] = pg.get("stack") or {}
    out["groups"] = groups
    run = {**run, "process": {"lineage": [x["short"] for x in chain], "loop": True,
                              "current": cur_bp, "last_status": last_status}}
    out["run"] = run
    # Drawn as the workflow view, as its preview is (harness.ui.workflow_view).
    from harness.ui import workflow_view

    plan = ((definition or {}).get("stack") or {}).get("plan") or {}
    return workflow_view.view(out, plan.get("phases") or [], (definition or {}).get("parameters"),
                              run=True)


# Builds one loop state's card (a copy of plan card n) with what the lineage's records
# say of it: its state, result, visits and runs, its calls and links; a
# "state:<bp>:<s>:documentation" card is the Documentation role beside that build.
# Inputs: status is this run's ending, for a loop paused or stopped here.
# Returns: the new card.
def _state_card(n: dict, nodes: dict, w: dict, chain: list[dict], specs: dict, *, live: bool,
                over: bool, status: str, labels: dict) -> dict:
    card = copy.deepcopy(n)
    parts = n["id"].split(":")
    bp, s = parts[1], parts[2]
    extra = parts[3] if len(parts) > 3 else ""
    last_run = len(chain) - 1
    card["planned"] = False
    labels = {**labels, **{f"state:{bp}:{k}": v for k, v in
                           _state_words(specs.get(bp), bp).items()}}
    if extra:
        # The Documentation role beside a build, or a fan-out's helper: its
        # calls in that state.
        stat = w["states"].get((bp, s)) or {}
        calls = [c for c in stat.get("calls") or [] if (extra == "documentation"
                                                         and c["role"] == "documentation")]
        if not calls:
            rules = stat.get("doc_rules") or []
            if rules and not any(a for a, _d in rules):
                # Recorded: the rule was evaluated on each build here and did not hold.
                card["state"] = "skipped"
                card["result"] = "Its rule did not hold for the change (recorded for each build here)"
                said = next((d for _a, d in reversed(rules) if d), "")
                card["detail"] = ("Skipped: the documentation rule does not hold for the change"
                                  + (f" ({said})" if said else "") + ".")
                return card
            card["state"] = "not_reached" if over or stat.get("visits") else "planned"
            card["planned"] = True
            return card
        k = calls[-1]["run"]
        card["state"] = "completed" if calls[-1]["end"] or k < last_run else (
            "working" if live else "interrupted")
        # One card for every build of the state: a call that ended in an
        # error, or whose update Haskap recorded as failed, is drawn failed
        # whichever build it followed (a later one does not hide it).
        failed = [c for c in calls if _doc_failed(c)]
        if failed:
            card["state"] = "failed"
            card["result"] = "Failed after build round " + ", ".join(
                str(c["round"]) for c in failed if c["round"]) if any(c["round"] for c in failed) \
                else "Failed"
            card["result_tone"] = "err"
            # Its note says the calls' own errors, as Activity does; the rule
            # it runs on stays in its details.
            card["rule"] = card.get("detail") or ""
            said = [(c["round"], _doc_error(c)) for c in failed]
            card["detail"] = (" ".join(f"Round {r}: {w}" for r, w in said)
                              if len(said) > 1 else said[0][1])
        _tally(card, len(calls), {c["run"] for c in calls}, k, chain)
        card["calls_list"] = [_call_line(c, chain) for c in calls]
        card["calls_title"] = "Each Documentation call"
        card["links"] = [{"kind": "op", "id": c["link"], "label": "Documentation call"}
                         for c in calls if c.get("link")][-6:]
        return card
    stat = w["states"].get((bp, s)) or {}
    v = int(stat.get("visits") or 0)
    loop_spec = specs.get(bp) or {}
    body = (loop_spec.get("states") or {}).get(s) or {}
    ended = w["ended"].get(bp)
    if not v:
        reached_end = ended is not None or over
        card["state"] = "not_reached" if reached_end else "planned"
        card["planned"] = True
        return card
    by_runs = set(stat["by_run"])
    k = max(by_runs)
    exits = stat.get("exits") or []
    if n.get("kind") == "outcome":
        kind = _s(body.get("outcome") or n.get("outcome"))
        card["state"] = {"completed": "completed", "external_blocker": "blocked"}.get(kind, "warning")
        if exits:
            # Ended here, then a later run went on from it (its resumption).
            card["result"] = "Reached; " + "; ".join(
                f"resumed in run {chain[x['run']]['short']}" + (f" ({_lc(_guard_words(x['guard']))})"
                                                              if _guard_words(x["guard"]) else "")
                for x in exits)
            card["resumed"] = True
        else:
            card["result"] = "The loop ended here"
        _tally(card, v, by_runs, k, chain)
        return card
    lastst, lastk = w["last"].get(bp, ("", -1))
    if lastst == s and (ended is None or ended["run"] < lastk):
        # Where the loop is: at work, paused or stopped here.
        card["state"] = ("working" if live else "paused" if status in PAUSED else
                         "stopped" if over else "working")
        card["current"] = True
        card["result"] = {"working": "The loop is here now",
                          "paused": "Paused here: resuming goes on from this state",
                          "stopped": "The run stopped here"}.get(card["state"], "")
    else:
        x = exits[-1] if exits else None
        if x:
            # Its last move, for the workflow view's words (workflow_view._lit).
            card["last_exit"] = {"to": x["to"], "guard": x["guard"]}
        target = labels.get(f"state:{bp}:{x['to']}", x["to"]) if x else ""
        words = _guard_words(x["guard"]) if x else ""
        card["state"] = ("failed" if x and body.get("action") == "check" and _check_failed(x)
                         else "warning" if x and _not_a_pass(x, loop_spec) else "completed")
        card["result"] = (f"Last: {_lc(words)} → {target}" if words else f"Last: → {target}") \
            if x else ""
        card["result_tone"] = {"warning": "warn", "failed": "err"}.get(card["state"], "")
    # Entered in an earlier run and gone on with in a later one (a resume
    # continues the round it paused in): its work is that later run's.
    k = max([k, *(x["run"] for x in exits), *(c["run"] for c in stat.get("calls") or [])])
    _tally(card, v, by_runs, k, chain)
    # Its own calls (the Documentation role's are on its card beside it).
    own = {x.get("role") for x in nodes.values() if not str(x["id"]).startswith("state:")}
    calls = [c for c in stat.get("calls") or []
             if not (c["role"] == "documentation" and f"{n['id']}:documentation" in nodes)
             and c["role"] not in own]
    # The reviews and checks made in this state are on their own cards.
    elsewhere = [c for c in stat.get("calls") or [] if c["role"] in own]
    # When it last did anything (its latest call or move on): where an
    # agent's context marks go among the states it serves.
    card["last_at"] = max([x.get("ts") or "" for x in exits] + [c.get("start") or "" for c in calls]
                          + [""])
    lines = [f"{chain[x['run']]['short'] == chain[-1]['short'] and 'This run' or 'Run ' + chain[x['run']]['short']}"
             f" · iteration {x['iteration']} · → {labels.get(f'state:{bp}:' + x['to'], x['to'])}"
             + (f" ({_lc(_guard_words(x['guard']))})" if _guard_words(x["guard"]) else "")
             for x in exits]
    card["visits_list"] = lines
    if calls or elsewhere:
        card["calls_list"] = [_call_line(c, chain) for c in calls + elsewhere]
    if stat.get("taken_up"):
        t = stat["taken_up"][-1]
        card["taken_up"] = {"from": t["from"], "detail": t["detail"],
                            "count": len(stat["taken_up"])}
    from harness.ui import reader

    card["links"] = [{"kind": "op", "id": c["link"], "label": reader.ROLE_NAME.get(c["role"], c["role"]) + " call"}
                     for c in calls if c.get("link")][-6:] + [
        {"kind": "op", "id": f"event:{i}", "label": "Loop decision"} for i in (stat.get("links") or [])[-6:]]
    return card


# Returns each state's words as the strip and Activity say them
# (context_view.state_labels), or {} when they cannot be read.
def _state_words(loop_spec: dict | None, bp: str) -> dict[str, str]:
    from harness.ui import context_view

    try:
        return context_view.state_labels(loop_spec, bp)
    except Exception:  # noqa: BLE001
        return {}


# Tells whether a check state's exit x says its check did not pass (a guard term such as "not
# cad_check_passed"): the check's card is failed then, whatever comes next.
def _check_failed(x: dict) -> bool:
    return any(neg and name.endswith("_passed")
               for neg, name in _terms(_s(x.get("guard"))))


# Returns: The (negated, name) terms of a guard expression; [] for "else" or one that does not
#   read.
def _terms(guard: str) -> list[tuple[bool, str]]:
    from harness.loop import spec as loopspec

    if not guard or guard == "else":
        return []
    try:
        return list(loopspec.parse_guard(guard))
    except ValueError:
        return []


# Tells whether leaving a state by exit x is not a pass: into an ending other than
# completed, into a stall diagnosis, or by a repair or cause_ guard.
def _not_a_pass(x: dict, loop_spec: dict) -> bool:
    states = loop_spec.get("states") or {}
    to = states.get(x["to"]) or {}
    g = _s(x.get("guard"))
    if to.get("action") == "end":
        return to.get("outcome") != "completed"
    if to.get("action") == "check" and to.get("check") == "diagnose":
        return True
    return "repairable" in g or g.startswith("cause_")


# Sets on a card how many times it was entered and in which runs ("visits",
# "visit_runs", "tally" such as "×4"), and "in_run" when its latest work was in an
# earlier run.
def _tally(card: dict, visits: int, runs: set[int], k: int, chain: list[dict]) -> None:
    last = len(chain) - 1
    card["visits"] = visits
    card["visit_runs"] = [chain[r]["short"] for r in sorted(runs)]
    if k < last:
        card["in_run"] = {"id": chain[k]["id"], "short": chain[k]["short"]}
    card["tally"] = (f"×{visits}" if visits > 1 else "")


# Tells whether a Documentation call failed: it ended in error or stuck, or Haskap
# recorded its update as failed.
def _doc_failed(c: dict) -> bool:
    return c["outcome"] in ("error", "stuck") or c.get("update") == "failed"


# Returns a failed Documentation call's own error as Activity words it, as a sentence.
def _doc_error(c: dict) -> str:
    from harness.ui import reader, story

    text = c.get("detail") or ""
    with contextlib.suppress(Exception):          # the recorded words stand
        text = (story.plain_failure(text)["text"] if story.is_raw_failure(text)
                else reader._plain_stop(text) if text else "")
    if not text:
        text = ("Haskap recorded its update as failed" if c.get("update") == "failed"
                else "it ended on an error")
    text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


# Returns one call as its card lists it: run, role, round (Documentation only),
# candidate and outcome, joined by " · ".
def _call_line(c: dict, chain: list[dict]) -> str:
    from harness.ui import reader

    who = reader.ROLE_NAME.get(c["role"], " ".join(c["role"].split("_")).capitalize())
    where = "This run" if c["run"] == len(chain) - 1 else f"Run {chain[c['run']]['short']}"
    doc = c["role"] == "documentation"
    # Documentation's card holds a call per build: each says its build round.
    said = ("failed" if doc and _doc_failed(c)
            else _s(c.get("outcome")) or ("finished" if c.get("end") else ""))
    return " · ".join(x for x in (where, who, f"round {c['round']}" if doc and c.get("round") else "",
                                  c.get("candidate_id") or "", said) if x)


# Moves the helper cards that ran for a fan-out state (the run's own cards under its
# lead's role card, from the latest run that has them) under the state, in place of the
# plan's planned helpers.
# Side effects: Changes out_nodes and dropped in place.
def _loop_helpers(out_nodes: list[dict], grids: list[dict], chain: list[dict], ids: set[str],
                  dropped: set[str]) -> None:
    fan = [n for n in out_nodes if str(n["id"]).startswith("state:") and n.get("kind") == "agent"
           and n.get("state") in DID and any(str(x.get("parent") or "") == n["id"] for x in out_nodes)]
    for n in fan:
        lead = f"agent:{n.get('agent')}"
        for k in range(len(grids) - 1, -1, -1):
            hs = [x for x in grids[k].get("nodes") or [] if x.get("parent") == lead
                  and x.get("kind") == "helper" and x["id"] not in ids]
            if not hs:
                continue
            planned = [x for x in out_nodes if x.get("parent") == n["id"] and x.get("planned")]
            dropped.update(x["id"] for x in planned)
            out_nodes[:] = [x for x in out_nodes if x["id"] not in dropped]
            for x in hs:
                c = copy.deepcopy(x)
                c["parent"], c["row"] = n["id"], n["row"]
                if k < len(chain) - 1:
                    c["in_run"] = {"id": chain[k]["id"], "short": chain[k]["short"]}
                    c["links"] = []
                out_nodes.append(c)
            break


# Builds the loop plan's edges with what happened: each taken (with how many times),
# untaken or planned, hand-offs labelled with what they carried, and a "resume" edge
# for each move a later run made that the plan does not draw.
# Returns: the list of edges.
# Side effects: Marks the input cards in by_id that a hand-off reached (state, line, detail).
def _edges(pg: dict, by_id: dict, w: dict, chain: list[dict], run_dir: Path, *, live: bool,
           over: bool) -> list[dict]:
    from harness.ui import composition

    out = []
    have: set[tuple[str, str]] = set()
    trans = w["trans"]
    ld = w["last_decision"]
    comp = composition.read(run_dir, chain[-1]["raw"]) or {}
    handed = {(h["from"], h["to"]): h for h in comp.get("handoffs") or [] if h["outcome"] == "handed"}
    for h in handed.values():
        if h.get("candidate_id"):
            # On the edge, in the words it has room for: the candidate and its
            # commit (the whole hand-off is its tooltip).
            h.update(label=h["candidate_id"] + (f" ({h['commit'][:7]})" if h.get("commit") else ""))
    for e in pg["edges"]:
        e = copy.deepcopy(e)
        a, z = by_id.get(e["from"]), by_id.get(e["to"])
        if a is None or z is None:
            continue
        pa, pz = e["from"].split(":"), e["to"].split(":")
        n = 0
        if pa[0] == "state" and pz[0] == "state" and pa[1] == pz[1] and len(pa) == 3 and len(pz) == 3:
            n = len(trans.get((pa[1], pa[2], pz[2]), []))
            have.add((e["from"], e["to"]))
        elif pa[0] == "state" and pz[0] == "state" and pa[1] != pz[1]:
            # A hand-off from one loop to the next.
            h = handed.get((pa[1], pz[1]))
            n = 1 if h or _did(z) else 0
            if h:
                e["label"] = h["label"] or e.get("label", "")
                e["title"] = h["words"]
                e["handed"] = {"label": h["label"], "taken_up_from": short(h["taken_up_from"])
                               if h.get("taken_up_from") else "", "run": short(h.get("run") or "")}
        elif pz[0] == "io":
            # Into a later loop's input card: handed (what, from which run),
            # or that loop started with it.
            h = handed.get((pa[1], pz[1])) if pa[0] == "state" else None
            h = h or next((x for (f, t), x in handed.items() if t == pz[1]), None)
            started = any(b == pz[1] and st.get("visits") for (b, _x), st in w["states"].items())
            n = 1 if (h or started) else 0
            if n:
                z["state"], z["planned"] = "completed", False
            if h:
                z["line"] = h["label"] or z.get("line") or ""
                z["detail"] = h["words"] or z.get("detail")
                e["title"] = h["words"]
                e["handed"] = {"label": h["label"], "taken_up_from": short(h["taken_up_from"])
                               if h.get("taken_up_from") else "", "run": short(h.get("run") or "")}
        elif pa[0] == "io":
            n = 1 if _did(a) and z.get("visits") else 0
        elif len(pz) == 4 and pz[3] == "documentation":
            n = int(z.get("visits") or 0) if _did(z) else 0
        elif len(pa) == 4 and pa[3] == "documentation":
            n = int(a.get("visits") or 0) if _did(a) else 0
        else:
            n = 1 if _did(a) and _did(z) else 0
            if e["to"].startswith("state:") and not _did(z) and z.get("visits"):
                n = 1
            if pz[0] == "state" and pa[0] != "state":
                # Into a loop from Research and preparation (or the task).
                bp = pz[1]
                h = next((x for (f, t), x in handed.items() if t == bp), None)
                if h:
                    e["label"] = h["label"] or e.get("label", "")
                    e["title"] = h["words"]
                    e["handed"] = {"label": h["label"], "taken_up_from": short(h["taken_up_from"])
                                   if h.get("taken_up_from") else "", "run": short(h.get("run") or "")}
                n = 1 if int(z.get("visits") or 0) else 0
        if n:
            e["state"] = "done"
            e["taken"] = n
            if n > 1:
                e["label"] = (f"{e.get('label')} ×{n}" if e.get("label") else f"×{n}")
            if live and ld and e["from"] == f"state:{ld[0]}:{ld[1]}" and e["to"] == f"state:{ld[0]}:{ld[2]}" \
                    and z.get("state") == "working":
                e["state"] = "active"
        else:
            e["state"] = "untaken" if (over or _did(a) or a.get("visits")) else "planned"
        out.append(e)
    # A later run going on from an ending (or a state) by a move the plan does
    # not draw (a Haskap defect fixed, more bounds you allowed): a resumption.
    for (bp, f, t), runs in trans.items():
        frm, to = f"state:{bp}:{f}", f"state:{bp}:{t}"
        if (frm, to) in have or frm not in by_id or to not in by_id:
            continue
        guard_runs = sorted(set(runs))
        words = ", ".join(f"run {chain[r]['short']}" for r in guard_runs)
        out.append({"id": f"resume:{frm}->{to}", "from": frm, "to": to, "kind": "resume",
                    "state": "done", "taken": len(runs), "conditional": False,
                    "label": "Resumed" + (f" ×{len(runs)}" if len(runs) > 1 else ""),
                    "title": f"Resumed in {words}: a later run went on from here."})
    return out


# Returns the plan's workflows as groups (loop_graph.groups with this run's phases,
# endings and the highest iteration per loop).
def _groups(pg: dict, nodes: list[dict], w: dict, comp: dict | None, *, over: bool) -> list[dict]:
    from harness.ui import loop_graph

    its: dict[str, int] = {}
    for (bp, _s_), stat in w["states"].items():
        for x in stat.get("exits") or []:
            its[bp] = max(its.get(bp, 0), int(x.get("iteration") or 0))
    return loop_graph.groups(pg, nodes, preview=False, phases=(comp or {}).get("phases"),
                             ended=w["ended"], iterations=its, over=over)
