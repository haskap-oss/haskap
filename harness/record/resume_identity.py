# harness/record/resume_identity.py
# Purpose: For `harness resume-preview`: whether each finished call of a run is still the same call to this build.
# Used by: harness.record.resume_preview.
# Also whether the evidence its later calls were given would be kept or computed again,
# by the same rules the resume applies (harness.record.taken_up,
# harness.agents.roles.origin_key). A call's key is content-addressed on what it is asked
# and what it is told. What it is told (its instructions) is checked here exactly: the
# task as the run recorded it (spans.jsonl), under this build's instructions and every
# earlier text a resume tries. What it is asked can change only through what the resume
# computes again instead of keeping (a check, a browser role's result); every such input
# is listed with the calls after it that would be asked again. This module predicts; it
# enforces nothing. Read only.

from __future__ import annotations

import json
from pathlib import Path

_SCHEMAS = {"rnd_compare": "CompareOut", "test_engineer": "AcceptanceTestsOut",
            "builder": "BuilderOut", "security_reviewer": "VerdictOut",
            "architecture_reviewer": "VerdictOut", "synthesizer": "SynthesisOut",
            "browser_acceptance": "BrowserAcceptanceOut",
            "visual_inspector": "VisualInspectionOut",
            "dependency_check": "DependencyOut", "escalation": "EscalationOut",
            "documentation": "DocumentationOut"}
# How a call is found again, said on its row (``by``) and its verdict.
BY_TEXT = "its text"
BY_DELEGATION = "its delegation record"
BY_JOURNAL = "its loop journal entry"


# Returns: The run's root spans that carry a prompt (its finished calls); lines that are
#   not JSON are skipped; [] when spans.jsonl cannot be read.
def _spans(run_dir: Path) -> list[dict]:
    try:
        lines = (run_dir / "spans.jsonl").read_text().splitlines()
    except OSError:
        return []
    out = []
    for x in lines:
        try:
            s = json.loads(x)
        except ValueError:
            continue
        if s.get("prompt") and s.get("parent_span_id") is None:
            out.append(s)
    return out


# Composes the identity the run gave this call from its recorded task, as the stage
#   composes it (harness.agents.sdk_stages and the runners), per role.
# Returns: The identity, or None when this role's composition is not known here or a
#   needed part (a builder's base, a reviewer's sections, a browser call's revision) is missing.
def _identity(span: dict, audit: list[dict], identity_of) -> str | None:
    from harness.agents.sdk_stages import _TEST_DURATION

    role, msg, rnd = span.get("role"), span["prompt"], span.get("round")
    if role == "builder":
        b = next((e for e in audit if e.get("event") == "build" and e.get("round") == rnd
                  and e.get("candidate_id") == span.get("candidate_id")), None)
        base = (b or {}).get("parent_ref") or (b or {}).get("base_ref")
        return identity_of(f"{msg}\nBASE {base}") if base else None
    if role in ("security_reviewer", "architecture_reviewer"):
        if "TEST RESULTS: " not in msg or "DIFF UNDER REVIEW" not in msg:
            return None
        i, j = msg.index("TEST RESULTS: "), msg.index("DIFF UNDER REVIEW")
        return identity_of(msg[:i] + _TEST_DURATION.sub(" in <duration>", msg[i:j]) + msg[j:]
                           + f"\nROUND {rnd}")
    if role == "browser_acceptance":
        rev = next((e.get("revision") for e in audit if e.get("event") == "specialist_checked"
                    and e.get("role") == role and e.get("round") == rnd
                    and e.get("candidate_id") == span.get("candidate_id")), None)
        return identity_of(f"{msg}\nROUND {rnd}\nREVISION {rev}") if rev else None
    if role in ("rnd_compare",):
        return msg
    if role == "dependency_check":
        # check_dependencies: its message with the evidence's random fence
        # marker made constant (dependency_search.stable), as the call is keyed.
        from harness.research import dependency_search

        return dependency_search.stable(msg)
    if role in ("test_engineer", "synthesizer", "escalation", "documentation"):
        # The Documentation role's task names what it is given by digest
        # (harness.specialists.documentation.message): the message is its identity.
        return identity_of(msg)
    return None


# A loop run's calls as its resume takes them up: from the lineage's journal
# (harness.loop.journal) by the operation's place, before any request, never by the
# call's text. Each finished root span is matched to the journal `call` operation whose
# result names its conversation; a journal written before results named it is an earlier
# build's and nothing in it is matched by time. Read only.
class _LoopCalls:
    # Reads the journal's started and finished `call` operations.
    def __init__(self, run_dir: Path):
        from datetime import datetime

        from harness.host import journal

        # Returns: A journal line's `at` time as a POSIX timestamp, or None.
        def at(line: dict) -> float | None:
            try:
                return datetime.fromisoformat(str(line["at"])).timestamp()
            except (KeyError, TypeError, ValueError):
                return None

        lines = journal._read(Path(run_dir) / journal.FILE)
        finished = {x["op_id"]: x for x in lines if x.get("event") == "finished" and x.get("op_id")}
        self.ops = []
        for x in lines:
            if x.get("event") != "started" or x.get("kind") != "call" or not x.get("op_id"):
                continue
            done = finished.get(x["op_id"])
            result = (done or {}).get("result")
            self.ops.append({"op_id": x["op_id"], "state": x.get("state"), "agent": x.get("agent"),
                             "start": at(x), "end": at(done) if done else None,
                             "result": result if isinstance(result, dict) else None,
                             "finished": done is not None})
        self.taken: set[str] = set()

    # Returns: The preview row for a finished root span: "same call" (by its journal entry) when
    #   a finished operation's result names its conversation and has an output; else
    #   "not checked" with why.
    # Side effects: Adds the matched operation to `taken`.
    def row(self, span: dict, model: str) -> dict:
        conv = str(span.get("conversation_id") or "")
        named = [o for o in self.ops if o["finished"] and (o["result"] or {}).get("conversation_id") == conv]
        if not named:
            return {"state": "not checked", "why": "no finished loop journal entry is this call: "
                                                   "the resume makes it again at its place"}
        op = named[0]
        self.taken.add(op["op_id"])
        if (op["result"] or {}).get("output") is None:
            return {"state": "not checked", "op_id": op["op_id"], "why": (
                f"its loop journal entry ({op['state']}) finished with no answer: taken up as that, "
                "which is not completed work")}
        return {"state": "same call", "by": BY_JOURNAL, "op_id": op["op_id"],
                "detail": (f"the loop's {op['state']} operation {op['op_id'][:12]} finished with "
                           "this answer: the resume takes it up from the journal before any "
                           "request")}


# Returns: The preview row for a helper's call, found by the delegation tree's record of it
#   (harness.delegation), never by its conversation key: "same call" when exactly one
#   record names it, it was recorded by this build, and it finished with a result (it is
#   replayed to the agent that asked, a builder helper with its diff); otherwise
#   "not checked" with why.
def _helper_row(span: dict, records: list[dict]) -> dict:
    from harness.delegation import FINISHED

    call_id = str((span.get("attributes") or {}).get("harness.plan.call_id") or "")
    found = [r for r in records if call_id and call_id in (r.get("call_ids") or [])]
    if not found:
        found = [r for r in records if r.get("builder_id") and r.get("builder_id")
                 == span.get("builder_id") and r.get("round") == span.get("round")]
    if len(found) != 1:
        return {"state": "not checked", "why": (
            "no delegation record names this helper's call" if not found else
            f"{len(found)} delegation records could be this helper's call: ambiguous")}
    rec = found[0]
    nid, status = str(rec.get("id") or ""), str(rec.get("status") or "")
    if "parent_role" not in rec:
        return {"state": "not checked", "node": nid, "why": (
            f"helper {nid} was recorded by an unsupported development version (the tree does "
            "not say where it works): it is not taken up")}
    if status not in FINISHED or not isinstance(rec.get("result"), dict):
        return {"state": "not checked", "node": nid, "why": (
            f"helper {nid}'s delegation record is {status or 'without a status'}"
            + ("" if isinstance(rec.get("result"), dict) else ", with no result")
            + ": it runs again when its agent asks for it")}
    return {"state": "same call", "by": BY_DELEGATION, "node": nid,
            "detail": (f"helper {nid} of {rec.get('parent') or 'its agent'} finished with its "
                       "result" + (" and diff" if rec.get("permissions") == "builder" else "")
                       + ": the resume replays it to that agent from the record, with no request")}


# Returns: Which finished call at its place this call was (the n-th the run finished there,
#   harness.agents.resume_notes), as the resume's place rule takes it when no text finds
#   it; None when the run's record does not make it one.
def _at_place(span: dict, places: dict, model: str) -> int | None:
    from harness.agents import resume_notes

    place = resume_notes._place(span.get("stage"), span.get("role"), span.get("round"),
                                span.get("candidate_id"), span.get("builder_id"))
    for i, c in enumerate(places.get(place) or ()):
        if c.get("conversation_id") == span.get("conversation_id") and c.get("model") == model:
            return i
    return None


# Classifies each finished call the run recorded a task for.
# Inputs: audit is the run's records; config is the run's configuration (its worktree
#   root is moved to the run's working copy when one is recorded).
# Returns: One row per finished call (outcome ok or replayed, with a stored conversation):
#   role, round, conversation_id, at_place when known, and state "same call" (by its text,
#   delegation record or journal entry), "different call" (with why, or a foreign record),
#   or "not checked" (with why). Rows may carry "unsettled" or "unreadable". Errors while
#   composing an identity are reported on the row, not raised.
def calls(run_dir: Path, audit: list[dict], config) -> list[dict]:
    from harness.agents import roles
    from harness.agents import schemas as S
    from harness.agents.sdk_stages import call_identity
    from harness.models import Role

    start = next((e for e in audit if e.get("event") == "run_start"), {})
    copy = next((e.get("path") for e in audit if e.get("event") == "working_copy"), None)
    if copy:
        config = config.model_copy(update={"worktree_root": Path(copy) / ".haskap-worktrees"})
    ticket = next((e.get("ticket_id") for e in audit if e.get("ticket_id")), "T-1")
    from harness.agents.sdk_stages import resume_lineage

    lineage = resume_lineage(config.model_copy(update={"runs_root": run_dir.parent}),
                             start.get("resumed_from") or "")
    identity_of = call_identity(config, ticket, (start.get("run_id") or run_dir.name,
                                                 *(d.name for d in lineage)))
    by_conv = {e.get("conversation_id"): e for e in audit
               if e.get("event") == "plan_call" and e.get("conversation_id")}
    store = run_dir / "conversations"
    from harness.agents import resume_notes
    from harness.delegation import durable

    # Each call by the path its resume takes it up on: a helper by its
    # delegation record, a loop's call by its journal entry, every other by
    # its text, else by its place (``verdicts``).
    loop = _LoopCalls(run_dir) if any(e.get("event") == "loop_started" for e in audit) else None
    helpers = durable.load_nodes(run_dir)[1]
    places = resume_notes.finished_at(run_dir)
    out = []
    for s in _spans(run_dir):
        conv = s.get("conversation_id")
        row = {"role": s.get("role"), "round": s.get("round"), "conversation_id": conv}
        schema = getattr(S, _SCHEMAS.get(str(s.get("role")), ""), None)
        call = by_conv.get(conv) or {}
        model = call.get("model") or s.get("model")
        if s.get("outcome") not in ("ok", "replayed") or not (store / str(conv)).is_dir():
            continue
        if s.get("role") == "helper":
            out.append({**row, **_helper_row(s, helpers)})
            continue
        at = _at_place(s, places, model) if model else None
        if at is not None:
            row["at_place"] = at
        # A browser call whose record holds another call's answer: never taken
        # up, by any path (harness.specialists.selector_fix.foreign_turn_record).
        from harness.specialists import selector_fix

        foreign = selector_fix.foreign_turn_record(run_dir, str(conv))
        if foreign:
            out.append({**row, "state": "different call", "unreadable": foreign})
            continue
        if loop is not None and s.get("role") != "builder":
            out.append({**row, **loop.row(s, str(model or ""))})
            continue
        try:
            identity = _identity(s, audit, identity_of) if schema else None
            if identity is None or not model:
                out.append({**row, "state": "not checked",
                            "why": "how this call's identity is composed is not known here"})
                continue
            role = Role(s["role"])
            told = roles.role_instructions(role, config, call.get("agent_id") or None)
            found = roles.origin_key(store, role, model, schema, identity, instructions=told)
        except Exception as exc:  # noqa: BLE001 - said, not raised
            out.append({**row, "state": "not checked", "why": str(exc)[:200]})
            continue
        same = found.hex == conv
        from harness.agents import resume_lineage

        why = resume_lineage.unreadable(store, conv, schema)
        # An answer that could not complete is never taken up by its place,
        # nor carried on from a copy taken so (resume_lineage.not_settled).
        unsettled = resume_lineage.not_settled(store / conv, schema, by_place=not same)
        if unsettled and (not same or why):
            row["unsettled"] = resume_lineage.unsettled_words(unsettled)
            why = ""
        if why:
            row["unreadable"] = why
        out.append({**row, "state": "same call" if same else "different call",
                    **({"by": BY_TEXT} if same else {}),
                    **({} if same else {"why": "under this build's instructions (and every earlier "
                                               "text a resume tries) it is another call: it would be "
                                               "asked again"})})
    return out


# Lists the finished calls of the runs before run_dir (nearest first, the stores
#   harness.agents.resume_lineage.older_stores names) that the resume would take up from
#   there: the same call to this build, found by its text or journal entry, under a key no
#   nearer run's store holds, at a place no nearer run reached.
# Returns: Rows as from `calls`, each with from_run and its plan_call record there. An
#   unreadable older run contributes nothing.
def lineage_calls(run_dir: Path, config) -> list[dict]:
    from harness.agents import resume_lineage
    from harness.record.jsonl import read_jsonl

    # Returns: Each finished call's conversation id mapped to its place (role, round, candidate).
    def places(run: Path) -> dict:
        return {s.get("conversation_id"): (s.get("role"), s.get("round"), s.get("candidate_id"))
                for s in _spans(run)}

    nearer = [Path(run_dir) / "conversations"]
    # A place a nearer run reached is that run's: the resume makes ITS call
    # there (an older run's call at that place was superseded, not missed).
    reached = set(places(Path(run_dir)).values())
    out: list[dict] = []
    for store in resume_lineage.older_stores(Path(run_dir) / "conversations"):
        older = store.parent
        if not store.is_dir():
            continue
        try:
            audit = list(read_jsonl(older / "audit.jsonl"))
            rows = calls(older, audit, config)
        except Exception:  # noqa: BLE001 - an unreadable run gives nothing to take up
            audit, rows = [], []
        by_conv = {e.get("conversation_id"): e for e in audit
                   if e.get("event") == "plan_call" and e.get("conversation_id")}
        at = places(older)
        for r in rows:
            conv = str(r.get("conversation_id") or "")
            # By its text (``roles.origin_key`` reads the older stores) or its
            # journal entry (the loop reads its lineage's journals); an older
            # run's helper is the delegation tree's, not claimed here.
            if r.get("state") != "same call" or r.get("unreadable") \
                    or r.get("by") not in (BY_TEXT, BY_JOURNAL) \
                    or any((s / conv).exists() for s in nearer) \
                    or any(o.get("conversation_id") == conv for o in out):
                continue
            if at.get(conv) in reached:
                continue
            out.append({**r, "from_run": older.name, "plan_call": by_conv.get(conv) or {}})
        nearer.append(store)
        reached |= set(at.values())
    return out


# Returns: lineage_calls results as rows of the preview's account of calls (action "take_up").
def lineage_rows(found: list[dict], run_name: str) -> list[dict]:
    return [{"conversation_id": c["conversation_id"], "role": c.get("role"),
             "origin_status": "completed", "action": "take_up", "from_run": c["from_run"],
             "plan_call": c.get("plan_call") or {},
             "detail": (f"finished in {c['from_run']}, an earlier run of this lineage ({run_name} "
                        "never reached it): taken up from there, with no request")}
            for c in found]


# Lists each check and browser-role result of each candidate build the run recorded and
#   whether a resume keeps it (harness.record.taken_up.Origin, the rules the resume
#   applies) or computes it again.
# Returns: Rows {round, candidate_id, check, kept, why}.
def evidence(run_dir: Path, audit: list[dict]) -> list[dict]:
    from harness.checks import efficacy as efficacy_mod
    from harness.record import taken_up

    origin = taken_up.Origin(run_dir)
    tests_kept = bool([e for e in audit if e.get("event") == "acceptance_tests"
                       and e.get("commit") and not e.get("rejected")])
    out = []
    for b in [e for e in audit if e.get("event") == "build"]:
        rnd, cid = b.get("round"), b.get("candidate_id")
        tree = origin.trees.get((rnd, cid), "")
        revision = next((e.get("revision") for e in audit
                         if e.get("event") in ("acceptance_tests_run", "specialist_checked",
                                               "app_launch")
                         and e.get("round") == rnd and e.get("candidate_id") == cid), "")

        # Appends one evidence row.
        def row(check, kept, why="", rnd=rnd, cid=cid):
            out.append({"round": rnd, "candidate_id": cid, "check": check,
                        "kept": kept, "why": why})

        if ("tests", rnd, cid, None) in origin.ended:
            row("tests", origin.suite(rnd, cid, tree, "") is not None,
                "" if origin.suite(rnd, cid, tree, "") is not None else
                "its recorded summary may be cut, or the failure names no test: run again")
        if ("efficacy", rnd, cid, None) in origin.ended:
            # The resume decides with the run's own task and test command, so only the rule's
            # version can differ from what was recorded.
            rule = origin.efficacy_rule(rnd, cid)
            kept = origin.efficacy(rnd, cid, tree, rule=rule if efficacy_mod.current(rule)
                                   else "") is not None
            row("efficacy", kept, "" if kept else "run again")
        for (r, c, role), v in origin.verdicts.items():
            if (r, c) == (rnd, cid) and (r, c, role) in origin.reruns:
                kept = origin.witness(rnd, cid, role, tree, v.get("evidence") or None) is not None
                row(f"evidence_rerun:{role}", kept, "" if kept else "re-run")
        if (rnd, cid) in origin.test_runs:
            kept = tests_kept and origin.acceptance_tests(rnd, cid, revision) is not None
            row("acceptance_tests", kept, "" if kept else "run again")
        started = {e.get("role") for e in audit if e.get("event") == "role_started"
                   and e.get("round") == rnd and e.get("candidate_id") == cid
                   and e.get("role") in ("browser_acceptance", "visual_inspector")}
        recorded = origin.specialists(rnd, cid, revision)
        for role in sorted(started):
            kept = started <= set(recorded)
            row(role, kept, "" if kept else (
                "no finished result on record for this revision: the check runs again, and "
                "what it finds is what this round's reviews and coordinator and the next "
                "round's builders are given"))
    return out


# Returns: The finished calls that would be asked again if an input computed again reads
#   differently: from the first round with one, that round's reviews and coordinator and
#   every later round's calls; [] when every input is kept.
def at_risk(evidence_rows: list[dict], identities: list[dict]) -> list[dict]:
    first = min((e["round"] for e in evidence_rows if not e["kept"] and e["round"] is not None),
                default=None)
    if first is None:
        return []
    return [{**c, "why": f"round {first} has an input computed again on a resume "
                         "(see evidence); this call was given it"}
            for c in identities if c.get("round") is not None and (
                c["round"] > first or (c["round"] == first and c.get("role") in (
                    "security_reviewer", "architecture_reviewer", "synthesizer")))]


# The stages whose taken-up answer the resume checks again (the delegated
# research lead's): a build's check is not made on a replay (sdk_stages,
# ``on_replay``), so a taken-up build is taken up as it is.
_FOLLOWED = {"rnd_compare": "compare"}


# Applies the follow-up design to `rows` (harness.subscription.runtime_records' account
#   of each recorded call): when the workflow requires helpers of a lead (the research
#   lead) and the run recorded fewer helper contributions than required, the lead's first
#   taken-up call becomes "take_up_then_continue" in its own thread. Other calls at the same
#   place keep their own action.
# Inputs: definition is the saved workflow definition; state_dir overrides where runtime
#   records are looked for.
# Returns: `rows`, updated in place (unchanged when the plan requires no helpers).
def followups(run_dir: Path, audit: list[dict], rows: list[dict],
              definition: dict | None, state_dir: Path | None = None) -> list[dict]:
    from harness.subscription import runtime_records

    plan = ((definition or {}).get("stack") or {}).get("plan") if isinstance(definition, dict) \
        else None
    required = (plan or {}).get("delegation_required") if isinstance(plan, dict) else None
    if not isinstance(required, dict):
        return rows
    from harness.workflow import blueprint_run

    by_conv = {r.get("conversation_id"): r for r in rows}
    tree = None
    for role, stage in _FOLLOWED.items():
        req = required.get(role)
        if not req:
            continue
        # Its own calls, after any an earlier run of the lineage finished that
        # this run never reached (lineage_rows: the resume takes those up).
        carried = [r["plan_call"] for r in rows if r.get("from_run") and r.get("plan_call")]
        place = [e for e in (*carried, *audit) if e.get("event") == "plan_call" and e.get("role") == role
                 and e.get("stage") == stage and e.get("conversation_id") in by_conv]
        first = next((e for e in place if by_conv[e["conversation_id"]].get("action") == "take_up"),
                     None)
        if first is None:
            continue
        # The resume's own rule on the tree it starts from: a helper this run
        # finished or replayed from its own origin counts as it did here
        # (blueprint_run.shortfall; not the audit's fresh delegations alone).
        if tree is None:
            tree = blueprint_run.recorded_tree(run_dir)
        helped, short = blueprint_run.shortfall(req, tree, role, stage=stage)
        found = len(helped)
        need = int(req.get("min") or 1)
        row = by_conv[first["conversation_id"]]
        if short:
            thread = first.get("thread_id") or ""
            where = f"{first.get('route') or first.get('provider')} ({first.get('model')})"
            tok = runtime_records.STATE_DIR.set(Path(state_dir) if state_dir else None)
            try:
                reopens = runtime_records.locate(str(first.get("provider") or ""), thread) \
                    if thread else None
            finally:
                runtime_records.STATE_DIR.reset(tok)
            row.update(action="take_up_then_continue", thread_id=thread, detail=(
                f"taken up as finished, then continued in its own thread {thread or '(none)'} "
                f"for the delegation correction: {req.get('name') or 'the workflow'} requires "
                f"{need} helper contribution(s) and the run recorded {found}. That turn may make "
                f"requests on {where}"
                + ("." if reopens else "; the runtime's record of that thread is not on this "
                   "computer, so it goes on as a new thread with a handoff of the answer.")))
    return rows


_REVIEWS = ("security_reviewer", "architecture_reviewer", "synthesizer")


# Marks each finished call the resume takes up and then continues in its own thread for
#   the search its task needs (`continued`), by the rule the run applies
#   (harness.research.evidence_gate.continues_on_take_up: held to evidence, and no run of
#   the lineage has a search by it with results), so the preview does not promise that the
#   later calls are taken up.
# Returns: `identities`, updated in place (unchanged without a definition).
def evidence_continued(run_dir: Path, identities: list[dict],
                       definition: dict | None) -> list[dict]:
    from harness.providers.search import routes
    from harness.research import evidence_gate
    from harness.research import run as research_run

    if not isinstance(definition, dict):
        return identities
    selection = routes.selection(definition.get("parameters") or {})
    roles_web = research_run.web_tools_by_role(definition)
    for c in identities:
        role = str(c.get("role") or "")
        if role and role != "helper" and c.get("round") is None and not c.get("unsettled") \
                and not c.get("unreadable") and evidence_gate.continues_on_take_up(
                    Path(run_dir), role, selection=selection, roles=roles_web, role=role):
            c["continued"] = (
                "taken up as finished, then continued in its own thread for the search the "
                "task needs: this task requires web search and no run of this lineage has a "
                f"search by {role} that returned results. That turn makes requests on its route")
    return identities


# Decides, for every finished call in order, what the resume will do by the rule it applies
#   to that call: a helper by its delegation record and a loop call by its journal entry;
#   any other call by its text (roles.origin_key); else by its place, only when the run's
#   record makes it the call finished there and every input before it is the origin's;
#   else asked again, naming the input that was not. An input stops being the origin's
#   once a call before it (a helper's excepted) is asked again or not checked, a check its
#   round's reviews and coordinator were given is computed again, or a call before it is
#   continued in its own thread.
# Returns: Rows {role, round, conversation_id, from_run (when set), verdict, by} with
#   verdict take_up, take_up_then_continue, ask_again or not_checked. A call none of
#   these settles is not_checked with its reason, never counted as taken up or asked again.
def verdicts(identities: list[dict], evidence_rows: list[dict]) -> list[dict]:
    redone = sorted((e for e in evidence_rows if not e.get("kept") and e.get("round") is not None),
                    key=lambda e: e["round"])
    first = redone[0] if redone else None
    why = continued = ""
    out = []
    # A call taken up and then continued (evidence_continued, a research call
    # before every round): what follows it (every round's calls, wherever
    # the lineage lists them) has an input that may differ, as the run's
    # record says it (resume_notes.Watch: "was continued in its thread").
    ahead = next((c for c in identities if c.get("continued") and (
        c.get("state") == "same call" or c.get("at_place") is not None)), None)
    for i, c in enumerate(identities):
        rnd = c.get("round")
        if ahead is not None and c is not ahead and not continued and (
                rnd is not None or i > identities.index(ahead)):
            continued = f"{ahead.get('role')} is continued in its own thread"
            why = why or continued
        if not why and first is not None and rnd is not None and (
                rnd > first["round"] or (rnd == first["round"] and c.get("role") in _REVIEWS)):
            why = (f"the {first['check']} check of round {first['round']} "
                   f"{first.get('candidate_id') or ''} is computed again".replace("  ", " "))
        # A helper is the delegation tree's: whatever it is, the place rule
        # does not apply to it and it changes no input of another call.
        helper = c.get("role") == "helper"
        place = c.get("at_place") is not None and not helper and c.get("by") != BY_JOURNAL
        unknown = c.get("state") == "not checked"
        if c.get("unsettled") and (c.get("state") == "same call" or (place and not why)):
            # Asked again; what follows stays the run's own unless its new
            # answer is used where the old one was not (resume_notes.hold).
            v = {"verdict": "ask_again", "by": c["unsettled"]}
            out.append({**{k: c.get(k) for k in ("role", "round", "conversation_id", "from_run")
                           if k != "from_run" or c.get(k)}, **v})
            continue
        if c.get("unreadable"):
            v = {"verdict": "ask_again", "by": f"its recorded answer: {c['unreadable']}"}
        elif c is ahead and (c.get("state") == "same call" or (place and not why)):
            # Taken up, then gone on with in its thread (evidence_continued).
            out.append({**{k: c.get(k) for k in ("role", "round", "conversation_id", "from_run")
                           if k != "from_run" or c.get(k)},
                        "verdict": "take_up_then_continue", "by": c["continued"]})
            continue
        elif continued and c.get("state") == "same call":
            # Its text is composed from the answer the continuation may change.
            v = {"verdict": "ask_again", "by": (
                f"its text is composed after {continued}: asked again unless the continued "
                "answer leaves it as it was (counted here as asked again)")}
        elif c.get("state") == "same call":
            v = {"verdict": "take_up", "by": c.get("by") or BY_TEXT}
        elif helper or (unknown and not place):
            v = {"verdict": "not_checked", "by": c.get("why") or "not checked"}
        elif not why and place:
            v = {"verdict": "take_up", "by": (
                "its place (the call the run finished there"
                + (f", the {c['at_place'] + 1}. one" if c["at_place"] else "") + "): "
                + ("its identity is not composed here" if unknown else "its text now differs")
                + ", and every input before it is the run's own")}
        elif unknown:
            v = {"verdict": "not_checked", "by": (f"{c.get('why') or 'not checked'}; and not by its "
                                                  f"place: an input before it is not the run's "
                                                  f"own: {why}")}
        else:
            v = {"verdict": "ask_again", "by": (
                f"its text differs and an input before it is not the run's own: {why}" if why else
                "its text differs, and the run's record does not make it the call finished at "
                "its place")}
        if v["verdict"] != "take_up" and not why and not helper:
            why = f"{c.get('role')} of round {rnd} is " + (
                "asked again" if v["verdict"] == "ask_again" else "not checked")
        if c.get("from_run") and v["verdict"] == "take_up":
            v["by"] += f", from {c['from_run']} (an earlier run of this lineage)"
        out.append({**{k: c.get(k) for k in ("role", "round", "conversation_id", "from_run")
                       if k != "from_run" or c.get(k)}, **v})
    return out
