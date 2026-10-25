# harness/record/resume_preview.py
# Purpose: Says what `harness resume RUN_ID` would do, before anything starts.
# Used by: harness.cli (`harness resume-preview`), harness.record.{resume_needs,work_plan}.
# Reads the run's records, the runtimes' own session records, the ticket file and the
# working copy's state. No run or agent is started, no provider is asked, and nothing is
# written to the run (a temporary directory is created and removed to load the
# configuration); git may run to verify the working copy's branches
# (harness.runtime.workcopy_state.status). It answers: whether the resume would start at
# all (outcome, saved workflow and agent profiles, price table, ticket, working copy,
# earlier build, earlier resume) with the reasons when not; for each recorded model call,
# taken up as finished, recovered from its runtime's record, or asked again and why
# (harness.subscription.runtime_records); whether the research call is still the same call
# to the current code; which agents need a usable connection; the work plan and request
# limit; and where the resumed run continues.

from __future__ import annotations

import contextlib
import json
from pathlib import Path


# Returns: "<n> <word>", with "s" added to word unless n is 1.
def _counted(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# Returns: The run's audit records, or [] when they cannot be read.
def _audit(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return list(read_jsonl(run_dir / "audit.jsonl"))
    except Exception:  # noqa: BLE001 - unreadable: said by the caller
        return []


# Builds the preview of resuming run_dir.
# Inputs: config_path is the configuration to validate against; state_dir overrides where
#   runtime records are read; ticket overrides the recorded ticket path (check_ticket=False
#   skips it); request_limit is a limit the person chose.
# Returns: A dict with run_id, starts, refusals, notes, ended, workflow, ticket,
#   working_copy, calls, rule, research_identity, call_identities, evidence, at_risk,
#   finished, continues, route_needs, search, plan and request_limit. `starts` is False
#   when any refusal was found. Failures of the optional parts are suppressed or recorded
#   as a refusal, a note or {"error"} in the report rather than raised.
def preview(run_dir: Path, *, config_path: Path, state_dir: Path | None = None,
            ticket: Path | None = None, check_ticket: bool = True,
            request_limit: int | None = None) -> dict:
    from harness.record.statuses import RESUMABLE, RESUMABLE_WITH_APPROVAL
    from harness.subscription import runtime_records

    run_dir = Path(run_dir)
    audit = _audit(run_dir)
    out: dict = {"run_id": run_dir.name, "starts": True, "refusals": [], "notes": []}
    start = next((e for e in audit if e.get("event") == "run_start"), None)
    if start is None:
        out.update(starts=False, refusals=["the run has no run_start record"])
        return out
    outcomes = [e.get("status") for e in audit if e.get("event") == "ticket_outcome"]
    failed = next((e for e in reversed(audit) if e.get("event") == "run_failed"), None)
    out["ended"] = {"ticket_outcome": outcomes[-1] if outcomes else None,
                    "run_failed": (failed or {}).get("detail"),
                    "stopped_in": next((e.get("stage") for e in reversed(audit)
                                        if e.get("event") == "role_started"), None)}
    # A run an earlier build made is not resumed (harness.record.run_build).
    from harness.record import run_build

    earlier = run_build.refusal_of(run_dir)
    if earlier:
        out["refusals"].append(earlier)
    if outcomes and outcomes[-1] not in RESUMABLE | RESUMABLE_WITH_APPROVAL:
        out["refusals"].append(f"the run ended {outcomes[-1]}; only an interrupted, timed-out or "
                               "paused run is resumed")
    from harness.subscription.continuation import already_resumed

    used = already_resumed(run_dir)
    if used:
        out["refusals"].append(used)
    if not (run_dir / "conversations").is_dir():
        out["refusals"].append("the run persisted no conversations")
    out["workflow"] = _workflow(run_dir, start, audit, config_path)
    if out["workflow"].get("refusal"):
        out["refusals"].append(out["workflow"]["refusal"])
    out["ticket"] = (_ticket(start, ticket) if check_ticket else
                     {"state": "not checked (asked not to read the ticket file)"})
    if out["ticket"].get("refusal"):
        out["refusals"].append(out["ticket"]["refusal"])
    out["working_copy"] = _working_copy(run_dir)
    if out["working_copy"].get("refusal"):
        out["refusals"].append(out["working_copy"]["refusal"])
    out["calls"] = runtime_records.preview(run_dir, state_dir=state_dir)["calls"]
    # Each call's round, from the call's own record in the audit log: a
    # reviewer left without an answer is in its round, never "before the
    # rounds" (harness.record.work_plan orders the calls by it).
    rounds = {e.get("conversation_id"): e.get("round") for e in audit
              if e.get("event") == "plan_call" and e.get("conversation_id")
              and isinstance(e.get("round"), int)}
    for c in out["calls"]:
        if c.get("round") is None and rounds.get(c.get("conversation_id")) is not None:
            c["round"] = rounds[c["conversation_id"]]
    out["rule"] = runtime_records.RULE
    out["research_identity"] = _research_identity(run_dir, audit, config_path,
                                                  out["workflow"].get("_definition"))
    definition = out["workflow"].pop("_definition", None)
    # Who the calls were made by is the saved team's, whether or not it would
    # validate here: identities are read with it (a refused workflow is said
    # above, and is the reason the resume would not start).
    from harness.workflow import definition as _wf

    out.update(_identities(run_dir, audit, config_path,
                           definition if definition is not None else _wf.load_saved(run_dir)))
    lineage = out.pop("lineage", None) or []
    if lineage:
        from harness.record import resume_identity

        out["calls"] = [*resume_identity.lineage_rows(lineage, run_dir.name), *out["calls"]]
    # What the resume does with each, under the follow-up design.
    with contextlib.suppress(Exception):
        from harness.record import resume_identity

        out["calls"] = resume_identity.followups(run_dir, audit, out["calls"], definition,
                                                 state_dir=state_dir)
    # The calls the verdicts take up and then continue, as the runtime account says them.
    cont = {c.get("conversation_id"): c.get("by") for c in out.get("finished") or []
            if c.get("verdict") == "take_up_then_continue"}
    for c in out.get("calls") or []:
        if c.get("conversation_id") in cont and c.get("action") == "take_up":
            c.update(action="take_up_then_continue", detail=cont[c["conversation_id"]])
    if definition is not None:
        # This version runs the research stage for the saved plan (a plan
        # without it gives the builders the task as written instead).
        with contextlib.suppress(Exception):
            from harness.workflow import blueprint_run

            out["research_identity"]["runs_research"] = bool(blueprint_run.researched(definition))
    out["continues"] = _continues(audit, out, run_dir)
    # Which agents a resume needs a usable connection for: those that may make
    # a request; an agent whose every call is taken up needs none
    # (harness.record.resume_needs, the rule the resume's start checks apply).
    with contextlib.suppress(Exception):
        from harness.record import resume_needs

        params = ((definition or _wf.load_saved(run_dir) or {}).get("parameters") or {})
        needs = resume_needs.of_report(run_dir, out, params)
        out["route_needs"] = {**needs, "lines": resume_needs.routes_line(params, needs)}
    # The search connection the resume would use, and what the person may
    # choose instead (harness.research.search_switch); earlier changes.
    with contextlib.suppress(Exception):
        from harness.research import search_switch

        out["search"] = {**search_switch.choices(definition or _wf.load_saved(run_dir)),
                         "history": [{k: e.get(k) for k in ("run_id", "from_name", "to_name", "by",
                                                             "reason", "at", "paid")}
                                     for e in search_switch.history(run_dir)]}
    # The one work plan (harness.record.work_plan): what the resume reuses,
    # makes again and why, its estimate and its known uncertainty: the plan
    # the resumed run records and is held to.
    try:
        from harness.record import work_plan

        out["plan"] = work_plan.compute(run_dir, config_path=config_path, state_dir=state_dir,
                                        report=out)
        # Every resume has a limit (harness.subscription.request_budget): the
        # plan's upper estimate, or what is left of the task's budget when the
        # rest of the workflow runs; never none.
        from harness.subscription import request_budget

        default = request_budget.for_resume(out["plan"], run_dir, definition,
                                            _budget_config(start, config_path, definition))
        limit = request_limit or default["limit"]
        out["request_limit"] = {"limit": limit, "by": "you" if request_limit else "default",
                                "default": default["limit"], "kind": default["kind"],
                                "basis": default["basis"], "ceiling": default["ceiling"],
                                "approve_above": default.get("approve_above"),
                                "lineage_used": default["lineage_used"],
                                # What is left of the work: expected, and at most.
                                "expected": default.get("expected"),
                                "worst_case": default.get("worst_case"),
                                "larger": bool(request_limit and request_limit > default["limit"]),
                                "enforcement": default.get("enforcement") or "",
                                "line": request_budget.line(default) if not request_limit else
                                request_budget.line({**default, "limit": limit}, by="you")}
    except Exception as exc:  # noqa: BLE001 - said, not raised
        out["plan"] = {"error": str(exc)[:300]}
    out["starts"] = not out["refusals"]
    return out


# Returns: The configuration the resume's calls would run under (compiled from the saved
#   definition when given), for their request bounds; None when it cannot be made.
def _budget_config(start: dict, config_path: Path, definition: dict | None):
    try:
        config = _config(start, config_path)
        if definition is not None:
            from harness.workflow import definition as wf

            config = wf.compile_config(definition, config, config_path)
        return config
    except Exception:  # noqa: BLE001
        return None


# Returns: The configuration the resume would load, with a scratch repository path (the run's
#   own repository is not needed to validate its team).
# Errors: Through harness.config.load_config.
# Side effects: Creates and removes a temporary directory.
def _config(start: dict, config_path: Path):
    import tempfile

    from harness.config import load_config

    with tempfile.TemporaryDirectory(prefix="haskap-resume-preview-") as repo:
        return load_config(config_path, mode=start.get("mode") or None, repo_path=repo)


# Checks that the saved workflow definition is the one the run recorded (SHA-256), that its
#   pinned price table is intact, and that the definition validates and compiles on this version.
# Returns: {"state": "valid", sha256, resolved_routes, _definition}, {"state": ...} when
#   the run recorded no definition, or {"refusal": ...}.
def _workflow(run_dir: Path, start: dict, audit: list[dict], config_path: Path) -> dict:
    from harness.record import prices as prices_mod
    from harness.workflow import definition as wf

    recorded = start.get("workflow_sha256") or ""
    saved = wf.load_saved(run_dir)
    if not recorded:
        return {"state": "none recorded (the mode's settings apply)"}
    if saved is None:
        return {"refusal": f"{wf.FILE_NAME} is missing or unreadable"}
    if wf.sha256(saved) != recorded:
        return {"refusal": f"{wf.FILE_NAME} is not the definition the run recorded"}
    pins = [e for e in audit if e.get("event") == "prices_pinned"]
    snap = prices_mod.pinned(run_dir, pins[-1].get("sha256") or "") if pins else None
    if pins and snap is None:
        return {"refusal": "the run's pinned price table is missing or changed"}
    try:
        config = _config(start, config_path)
        definition = wf.validate(saved, config, config_path,
                                 prices_sha256=snap.sha256 if snap else "")
        wf.compile_config(definition, config, config_path)
    except Exception as exc:  # noqa: BLE001 - every reason it cannot run is a refusal
        return {"refusal": f"the saved workflow would not run on this version: {exc}"}
    routes = next((e.get("routes") for e in audit if e.get("event") == "resolved_routes"), None)
    return {"state": "valid", "sha256": recorded,
            "resolved_routes": [{k: r.get(k) for k in ("agent", "role", "model", "route", "position")}
                                for r in routes or []],
            "_definition": definition}


# Checks that the ticket file (`given`, else the recorded path, refused when it is in another
#   installation's data) is still the one the run started from, by its SHA-256.
# Returns: {"state": "same file", path, sha256}, a state for a run without a ticket file,
#   or {"refusal": ...}.
def _ticket(start: dict, given: Path | None = None) -> dict:
    from harness.decide.requirement_changes import ticket_sha256
    from harness.paths import recorded_file

    where = (str(given) if given else
             recorded_file(start.get("ticket_path")) if start.get("ticket_path") else None)
    if not start.get("ticket_path"):
        return {"state": "the run had no ticket file (an objective)"}
    if not given:
        from harness.runtime import own_data

        foreign = own_data.refusal(start["ticket_path"], "the ticket file")
        if foreign:
            return {"refusal": foreign, "state": "unavailable"}
    if not where or not Path(where).is_file():
        return {"refusal": f"the ticket file {start.get('ticket_path')} is not where it was recorded"}
    got = ticket_sha256(Path(where).read_bytes())
    if start.get("ticket_sha256") and got != start["ticket_sha256"]:
        return {"refusal": "the ticket file changed since the run started (sha256 differs)",
                "path": str(where)}
    return {"state": "same file", "path": str(where), "sha256": got}


# Returns: The working copy's state and path and the repository it was made from, or a
#   refusal when it is missing or cannot be verified.
def _working_copy(run_dir: Path) -> dict:
    from harness.runtime import workcopy_state

    try:
        st = workcopy_state.status(run_dir)
    except Exception as exc:  # noqa: BLE001 - unverifiable is not verified
        return {"refusal": f"the working copy could not be verified: {exc}"}
    made_from = (workcopy_state.recorded(run_dir)["copy"] or {}).get("origin") or ""
    if st.get("state") == "missing":
        return {"refusal": "the run's working copy was not found: " + str(st.get("reason") or ""),
                "can_restore": st.get("can_restore"), "repository": made_from}
    return {"state": st.get("state"), "path": st.get("path") or st.get("recorded_path") or "",
            "repository": made_from}


# Checks whether the research call the run made is, to the code as it is now, the same call:
#   its conversation key recomputed from the ticket the run recorded.
# Returns: {"state": "same call" | "different call", recorded, now, why}, or a state saying
#   there was no research call or it could not be computed.
def _research_identity(run_dir: Path, audit: list[dict], config_path: Path,
                       definition: dict | None) -> dict:
    from harness.agents import roles, sdk_stages
    from harness.agents.schemas import CompareOut
    from harness.models import Role, Ticket
    from harness.workflow import definition as wf

    call = next((e for e in audit if e.get("event") == "plan_call" and e.get("role") == "rnd_compare"),
                None)
    plan = next((e for e in audit if e.get("event") == "plan"), None)
    if call is None or plan is None or not plan.get("tickets"):
        return {"state": "no research call on record"}
    start = next(e for e in audit if e.get("event") == "run_start")
    try:
        fields = set(Ticket.__dataclass_fields__) if hasattr(Ticket, "__dataclass_fields__") \
            else set(Ticket.model_fields)
        t = plan["tickets"][0]
        ticket = Ticket(**{k: (tuple(v) if isinstance(v, list) else v) for k, v in t.items()
                           if k in fields})
        config = _config(start, config_path)
        if definition is not None:
            config = wf.compile_config(definition, config, config_path)
        message = ("Produce exactly three approaches for:\n\n"
                   f"{sdk_stages._fmt_ticket(ticket, 'researcher', config)}")
        instructions = roles.role_instructions(Role.RND_COMPARE, config, call.get("agent_id") or None)
        found = roles.origin_key(run_dir / "conversations", Role.RND_COMPARE, call["model"],
                                 CompareOut, message, instructions=instructions)
    except Exception as exc:  # noqa: BLE001 - said, not raised
        return {"state": "not computed", "why": str(exc)}
    same = found.hex == call.get("conversation_id")
    return {"state": "same call" if same else "different call",
            "recorded": call.get("conversation_id"), "now": found.hex,
            "why": "" if same else ("the current code gives the research call another identity "
                                    "(its task text or instructions changed): nothing of it would "
                                    "be found, and it would be asked again")}


# Returns: {call_identities, evidence, at_risk, finished, lineage} from
#   harness.record.resume_identity: every finished call's identity under this build
#   (including calls of earlier lineage runs this run never reached), the evidence a resume
#   keeps or computes again, and the calls that depend on it. Failures become "not
#   checked" rows.
def _identities(run_dir: Path, audit: list[dict], config_path: Path,
                definition: dict | None) -> dict:
    from harness.record import resume_identity
    from harness.workflow import definition as wf

    start = next(e for e in audit if e.get("event") == "run_start")
    try:
        config = _config(start, config_path)
        if definition is not None:
            config = wf.compile_config(definition, config, config_path)
        ids = resume_identity.calls(run_dir, audit, config)
        # Finished calls of earlier runs of the lineage this run never
        # reached: the resume takes them up from there (nearest first).
        lineage = resume_identity.lineage_calls(run_dir, config)
        ids = [*lineage, *ids]
        # A finished call the resume takes up and then continues for the
        # search its task needs (the run's own rule: evidence_gate).
        ids = resume_identity.evidence_continued(run_dir, ids, definition)
    except Exception as exc:  # noqa: BLE001 - said, not raised
        ids = [{"state": "not checked", "why": str(exc)[:200]}]
        lineage = []
    try:
        ev = resume_identity.evidence(run_dir, audit)
    except Exception as exc:  # noqa: BLE001 - said, not raised
        ev = [{"check": "all", "kept": False, "why": f"not read: {exc}"[:200], "round": None}]
    return {"call_identities": ids, "evidence": ev, "at_risk": resume_identity.at_risk(ev, ids),
            "finished": resume_identity.verdicts(ids, ev), "lineage": lineage}


# Returns: For a loop run, a sentence saying it continues from its saved state
#   (harness.loop.state) and which calls are taken up or made again; or why it cannot.
def _loop_continues(run_dir: Path, out: dict) -> str:
    from harness.loop import state as loop_state

    try:
        doc = loop_state.latest(run_dir)
    except Exception as exc:  # noqa: BLE001 - said, not raised
        return f"the loop's saved state could not be read ({exc}): it would not continue from it"
    if doc is None:
        return "the loop saved no state: it would start again from its first state"
    wf = doc.get("workflow") or {}
    finished = out.get("finished") or []
    taken = [c for c in finished if c.get("verdict") == "take_up"]
    other = [c for c in finished if c.get("verdict") != "take_up"]
    # Left unfinished: a finished call that is asked again is said above.
    made = [c for c in out.get("calls") or []
            if c.get("action") in ("ask_again", "continue", "take_up_then_continue")
            and c.get("origin_status") != "completed"]
    state_ = wf.get("state")
    said = (f"the loop continues from its saved state: {wf.get('blueprint') or 'loop'} at state "
            f"{state_}, iteration {wf.get('iteration')}; {_counted(len(taken), 'finished call')} "
            f"{'is' if len(taken) == 1 else 'are'} taken up with no request")
    if other:
        said += (f"; {_counted(len(other), 'finished call')} {'is' if len(other) == 1 else 'are'} not: "
                 + ", ".join(f"{c.get('role')} ({c.get('verdict')})" for c in other))
    if made:
        said += (f"; {_counted(len(made), 'call')} it left unfinished "
                 f"{'is' if len(made) == 1 else 'are'} made again or continued: "
                 + ", ".join(f"{c.get('role')} ({c.get('action')})" for c in made))
    return said + f"; then the {wf.get('state')} state's own calls are made"


# Returns: Where the resumed run continues, in a sentence (loop runs through _loop_continues).
def _continues(audit: list[dict], out: dict, run_dir: Path | None = None) -> str:
    if run_dir is not None and any(e.get("event") in _LOOP_EVENTS for e in audit):
        return _loop_continues(Path(run_dir), out)
    calls = out.get("calls") or []
    research = [c for c in calls if c.get("role") == "rnd_compare"]
    if (out.get("research_identity") or {}).get("runs_research") is False:
        return ("this version runs no research stage for the saved plan: a recovered research "
                "answer would not be used")
    if research and research[-1].get("action") == "recover" \
            and (out.get("research_identity") or {}).get("state") == "same call":
        return ("research is taken up from its runtime's record with no request; the run "
                "continues with ticket validation, then the test engineer and the rounds")
    if research and research[-1].get("action") == "take_up_then_continue":
        return ("research is taken up as finished, then continued in its own thread for the "
                + ("search the task needs" if "search the task needs" in str(
                    research[-1].get("detail") or "") else "delegation correction")
                + "; the run continues after it")
    if research and research[-1].get("action") == "take_up":
        return "research is taken up as finished; the run continues after it"
    if research:
        return "research is asked again (see its reason), then the run continues"
    return "the run continues from its first stage that did not finish"


# A loop run's records: a resumed one records no loop_started of its own,
# only its decisions and its outcome.
_LOOP_EVENTS = ("loop_started", "loop_decision", "loop_outcome")


# Returns: The preview report as the text `harness resume-preview` prints.
def render(report: dict) -> str:
    lines = [f"resume preview of {report['run_id']} (nothing was started or written)"]
    ended = report.get("ended") or {}
    lines.append(f"  ended: {ended.get('ticket_outcome') or 'no outcome'}; "
                 f"run_failed: {ended.get('run_failed') or '-'}; last stage: {ended.get('stopped_in')}")
    wf = report.get("workflow") or {}
    lines.append(f"  workflow: {wf.get('state') or 'REFUSED: ' + str(wf.get('refusal'))}")
    for r in wf.get("resolved_routes") or []:
        lines.append(f"    {r.get('agent')} ({r.get('role')}): {r.get('model')} on {r.get('route')}"
                     f" [{r.get('position')}]")
    tk = report.get("ticket") or {}
    lines.append(f"  ticket: {tk.get('state') or 'REFUSED: ' + str(tk.get('refusal'))}")
    wc = report.get("working_copy") or {}
    lines.append(f"  working copy: {wc.get('state') or 'REFUSED: ' + str(wc.get('refusal'))}"
                 + (f" ({wc['path']})" if wc.get("path") else ""))
    if wc.get("repository"):
        lines.append(f"  repository: {wc['repository']} (resume with --repo set to it; any other "
                     "target is refused)")
    ri = report.get("research_identity") or {}
    lines.append(f"  research call identity: {ri.get('state')}" + (f" -- {ri['why']}" if ri.get("why") else ""))
    lines.append("  finished calls (each, as the resume will treat it):")
    for c in report.get("finished") or []:
        lines.append(f"    {c.get('role')} round {c.get('round')} {c.get('conversation_id')}: "
                     f"{str(c.get('verdict')).upper()} by {c.get('by')}")
    for c in report.get("call_identities") or []:
        if c.get("state") not in ("same call", "different call"):
            lines.append(f"  call {c.get('role')} round {c.get('round')} {c.get('conversation_id')}: "
                         f"{str(c.get('state')).upper()}" + (f" -- {c['why']}" if c.get("why") else ""))
    redone = [e for e in report.get("evidence") or [] if not e.get("kept")]
    lines.append(f"  evidence: {_counted(len(report.get('evidence') or []) - len(redone), 'recorded check')} "
                 f"kept as recorded, {len(redone)} computed again")
    for e in redone:
        lines.append(f"    round {e.get('round')} {e.get('candidate_id')} {e.get('check')}: COMPUTED "
                     f"AGAIN -- {e.get('why')}")
    for c in report.get("at_risk") or []:
        lines.append(f"    at risk: {c.get('role')} round {c.get('round')} {c.get('conversation_id')} "
                     "(asked again if that reads differently)")
    lines.append("  calls:")
    for c in report.get("calls") or []:
        lines.append(f"    {c.get('role')} {c.get('conversation_id')}: {c.get('action').upper()} "
                     f"(origin {c.get('origin_status')})")
        if c.get("record_file"):
            lines.append(f"      record: {c['record_file']} sha256 {c.get('record_sha256')}")
        for t in c.get("turns") or []:
            lines.append(f"      turn {t.get('turn')} line {None if t.get('index') is None else t['index'] + 1}: "
                         f"{'complete' if t.get('complete') else 'incomplete'}, "
                         f"{t.get('chars')} chars, sha256 {t.get('sha256')}"
                         + (f", {t['problem']}" if t.get("problem") else ""))
        lines.append(f"      {c.get('detail')}")
    lines.append(f"  continues: {report.get('continues')}")
    # What the preview noted (a Haskap defect this version fixes, said in
    # plain words): in the text as in --json.
    for note in report.get("notes") or []:
        lines.append(f"  note: {note}")
    for line in (report.get("route_needs") or {}).get("lines") or []:
        lines.append(f"  {line}")
    sr = report.get("search") or {}
    if sr.get("current"):
        lines.append(f"  search connection: {sr['current']['name']}")
        for h in sr.get("history") or []:
            lines.append(f"    changed in {h.get('run_id')} by {h.get('by')}: {h.get('from_name')} -> "
                         f"{h.get('to_name')}" + (f" ({h['reason']})" if h.get("reason") else ""))
        if sr.get("blocked"):
            lines.append(f"    it cannot be changed: {sr['blocked']}")
        else:
            ok = [c for c in sr.get("choices") or [] if c.get("eligible")]
            lines.append("    may be changed on resume (--search-connection) to: "
                         + (", ".join(c["connection"] + (" (paid: needs --search-approve-usd)"
                                                         if c.get("paid") else "") for c in ok)
                            or "none now"))
    plan = report.get("plan") or {}
    if plan.get("items") is not None:
        from harness.record import work_plan

        lines += ["  " + x for x in work_plan.render(
            plan, report.get("request_limit") or None)]
    elif plan.get("error"):
        lines.append(f"  work plan: not computed ({plan['error']})")
    if report.get("refusals"):
        lines.append("  WOULD NOT START: " + "; ".join(report["refusals"]))
    else:
        lines.append("  would start")
    return "\n".join(lines)


# Prints the preview (JSON with as_json); a broken pipe is ignored.
# Returns: Exit status 0 when the resume would start, else 3.
def main(run_dir: Path, config_path: Path, as_json: bool = False,
         state_dir: Path | None = None, ticket: Path | None = None,
         check_ticket: bool = True, request_limit: int | None = None) -> int:
    report = preview(run_dir, config_path=config_path, state_dir=state_dir, ticket=ticket,
                     check_ticket=check_ticket, request_limit=request_limit)
    with contextlib.suppress(BrokenPipeError):
        print(json.dumps(report, indent=1, default=str) if as_json else render(report))
    return 0 if report.get("starts") else 3
