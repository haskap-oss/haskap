# harness/record/truthful.py
# Purpose: Checks that every claim a run's pages make is backed by the run's records.
# Used by: harness.ui.{reader,run_graph,story} (approval_before_run), harness.record.claims
#   (approved, published); unbacked and replay_claims are called by tests (tests/review_gate,
#   tests/journeys, tests/ui, tests/loops), not by production code.
# Words chosen from a flag rather than from the records can claim what did not happen.
# harness.specialists.selector_fix.unbacked_claims guards the correction turn; this
# guards the rest of what the run page, its graph and its header say, read the way the
# page reads them (harness.ui.reader.live_view, harness.ui.run_graph.build), against the
# audit log and the publication record: a finished run shows no step planned or running
# (a paused run none running); a skipped step has its recorded reason, a completed agent
# its recorded end, a completed check its recorded result; "Final checks: passed" needs a
# gate that failed on nothing but human approval; "Approved" needs an approval on record
# (given before the run, the publisher's `approved` record, or a commit prepared under a
# recorded authorization), never only a configuration that did not ask; "Published" or
# "the draft PR is open" needs the publisher's `pr_opened` ("Pushed to branch" its
# `pushed`); the run's state is its recorded outcome; "reused its answer"
# needs a replayed end; and a browser acceptance pass needs Haskap's own replays to have
# failed nothing the model's session passed (replay_claims).
# Whether a provider was a stand-in is not in any run record: the demo labels it with a
# server-wide "Simulated" banner, and nothing here can check a report.

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

# The gate's human-approval finding, as decide/gate.py words it.
APPROVAL_RECORDED = "human approval recorded"
APPROVAL_NOT_REQUIRED = "human approval not required by config"


# Returns: The run's audit records, or [] when they cannot be read (then nothing backs anything).
def _rows(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return list(read_jsonl(Path(run_dir) / "audit.jsonl"))
    except Exception:  # noqa: BLE001 - nothing readable: nothing backs anything
        return []


# Classifies what the run's last gate recorded of human approval.
# Returns: "recorded" (given before the run), "not_required" (the configuration did not ask:
#   nobody approved anything), "required" (asked for and not given), "undetermined" (a pass
#   in other words, from an earlier build, never read as an approval), or "" (no gate).
def approval_before_run(rows: Sequence[Mapping]) -> str:
    gates = [r for r in rows if r.get("event") == "gate"]
    if not gates:
        return ""
    f = next((f for f in gates[-1].get("findings") or () if isinstance(f, Mapping)
              and f.get("check") == "human_approval"), None)
    if f is None:
        return "required" if "human_approval" in (gates[-1].get("failures") or ()) else ""
    detail = str(f.get("detail") or "")
    if f.get("passed") and detail == APPROVAL_RECORDED:
        return "recorded"
    if f.get("passed") and detail == APPROVAL_NOT_REQUIRED:
        return "not_required"
    return "undetermined" if f.get("passed") else "required"


# Returns: True when a person's approval is on record: the gate's finding says "recorded",
#   or the publication record has an `approved` event or an `approved_locally` one (no GitHub
#   origin, nothing published), or a `commit_prepared` made under one of its `authorized`
#   records (prepare_commit records no `approved`).
def approved(rows: Sequence[Mapping], publication: Sequence[Mapping] = ()) -> bool:
    auths = {r.get("auth_id") for r in publication if r.get("event") == "authorized"}
    return (approval_before_run(rows) == "recorded"
            or any(r.get("event") in ("approved", "approved_locally") for r in publication)
            or any(r.get("event") == "commit_prepared" and r.get("auth_id") in auths
                   for r in publication))


# Returns: True when the publication record holds a `pr_opened` event.
def published(publication: Sequence[Mapping]) -> bool:
    return any(r.get("event") == "pr_opened" for r in publication)


# Returns: The run's publication records (harness.github.record.read_publication), or []
#   when they cannot be read.
def _publication(run_dir: Path) -> list[dict]:
    from harness.github.record import read_publication

    try:
        return list(read_publication(Path(run_dir).name))
    except (OSError, ValueError):
        return []


_ENDED_OK = ("ok", "replayed", "handed_off")
# Roles whose start and end records name no round or candidate (the
# dependency check: its answer record does, and the page places it by that).
_UNROUNDED_ENDS = ("dependency_check",)
_PASSED_CHECK = ("passed", "ok", "exempted", "not_required", "skipped")
# How a pushed branch's label begins (harness.github.record.state_words).
_PUSHED = "Pushed to branch"


# Returns: True when the recorded outcome is a pause (harness.ui.pause_words.PAUSED) that
#   the person has not ended at its latest checkpoint ("Keep it stopped").
def _paused(run_dir: Path, status: str) -> bool:
    from harness.record import checkpoints
    from harness.ui import pause_words

    if status not in pause_words.PAUSED:
        return False
    try:
        cp = checkpoints.latest(run_dir) or {}
        state = (checkpoints.state_of(run_dir, cp["checkpoint_id"]) or {}).get("state") \
            if cp.get("checkpoint_id") else ""
    except (OSError, ValueError):
        state = ""
    return state != "ended"


# Lists each claim of the run page, its graph and its header that the run's records do not back.
# Inputs: view and graph as the page reads them, built here when not given; destination is
#   the run's GitHub repository (None for none).
# Returns: One line per unbacked claim, including those of view_claims, replay_claims,
#   harness.record.claims.structured, harness.record.pause_claims.unbacked,
#   harness.ui.reassessed_view.claims and the correction-turn check; [] when every claim
#   agrees, or when the directory cannot be opened as a run.
# Errors: Through harness.ui.run_graph.build and the other readers (UnreadableRun from
#   live_view is caught).
def unbacked(run_dir: Path, *, view: Mapping | None = None, graph: Mapping | None = None,
             destination: object = None) -> list[str]:
    from harness.ui import reader, run_graph

    run_dir = Path(run_dir)
    rows = _rows(run_dir)
    pub = _publication(run_dir)
    if view is None:
        try:
            view = reader.live_view(run_dir, destination=destination)
        except reader.UnreadableRun:
            return []                      # not opened as a run: it claims nothing
    if graph is None:
        graph = run_graph.build(run_dir, destination=destination)
    out: list[str] = []
    outcomes = [r for r in rows if r.get("event") == "ticket_outcome"]
    status = str(outcomes[-1].get("status") or "") if outcomes else ""
    gates = [r for r in rows if r.get("event") == "gate"]
    gate_passed = bool(gates) and not (set(gates[-1].get("failures") or ()) - {"human_approval"})
    terminal = not view.get("running")
    # Paused (at a limit, before a call outside its plan, at a checkpoint):
    # nothing runs, and the work still to do is planned, not finished.
    paused = terminal and _paused(run_dir, status)
    on_run = "a paused run" if paused else "a finished run"
    did_approve, did_publish = approved(rows, pub), published(pub)

    # Succeeded vs failed: the run's state is its recorded outcome.
    ex = view.get("execution") or {}
    run = ex.get("run") or {}
    if terminal and status and run.get("status") not in (None, status):
        out.append(f"execution: the run is shown as {run.get('status')!r}; it recorded {status!r}")
    if terminal and status and not run.get("fault") and run.get("stopped_because") and \
            run["stopped_because"] != reader.status_label(status, rows):
        out.append(f"execution: the run is said to have ended {run['stopped_because']!r}; its "
                   f"recorded outcome {status!r} reads {reader.status_label(status, rows)!r}")

    # Approved vs awaiting, published vs accepted: the milestones.
    for m in view.get("milestones") or ():
        mid, state = m.get("id"), m.get("state")
        if mid == "approval" and state == "passed" and not did_approve and \
                (view.get("publication") or {}).get("state") != "in_progress":
            out.append("milestones: 'Your approval' is shown passed; no approval is recorded "
                       f"(the gate recorded {approval_before_run(rows) or 'none'!r}, the "
                       "publisher no 'approved')")
        # A pushed branch or a local commit is backed by its own record; a pull request by
        # pr_opened.
        label = str(m.get("label") or "")
        backed = did_publish or (label.startswith(_PUSHED) and any(
            r.get("event") == "pushed" for r in pub)) or (
            label == "Commit prepared locally" and did_approve and any(
                r.get("event") == "commit_prepared" for r in pub))
        if mid == "publish" and state == "passed" and not backed:
            out.append(f"milestones: {label!r} is shown passed; no "
                       + ("pr_opened" if "pull request" in label.lower() or not label else
                          "record of it") + " is recorded")
        if mid == "checks" and state == "passed" and not gate_passed:
            out.append("milestones: 'Final checks' is shown passed; the recorded gate "
                       + ("failed on " + ", ".join(sorted(set(gates[-1].get("failures") or ())
                                                          - {"human_approval"}))
                          if gates else "is missing"))
    phase = view.get("phase") or {}
    if "Approved before it ran" in str(phase.get("next") or "") and \
            approval_before_run(rows) != "recorded":
        out.append("header: says the run was approved before it ran; the gate recorded "
                   f"{approval_before_run(rows) or 'no approval'!r}")
    if "draft PR is open" in str(phase.get("next") or "") and not did_publish:
        out.append("header: says the draft PR is open; no pr_opened is recorded")
    comp = view.get("completeness") or {}
    done = [r for r in rows if r.get("event") == "completeness"]
    if comp.get("complete") and done and (done[-1].get("incomplete") or []):
        out.append("completeness: shown complete; the recorded completeness leaves "
                   + ", ".join(map(str, done[-1]["incomplete"])) + " open")

    # Completed vs planned, executed vs skipped: the shared execution model.
    skipped = {(int(r.get("round") or 0), str(r.get("stage") or "")) for r in rows
               if r.get("event") == "stage_skipped"}
    ended = {}
    for r in rows:
        if r.get("event") == "role_ended":
            ended[(str(r.get("role") or ""), str(r.get("builder_id") or ""),
                   str(r.get("candidate_id") or ""), int(r.get("round") or 0))] = r
    checks_ended = {(str(r.get("check") or ""), int(r.get("round") or 0),
                     str(r.get("candidate_id") or "")) for r in rows
                    if r.get("event") == "check_ended"}
    verdicts = {(int(r.get("round") or 0), str(r.get("candidate_id") or ""),
                 str(r.get("role") or "")): r.get("verdict") for r in rows
                if r.get("event") == "verdict"}
    specialist = {(int(r.get("round") or 0), str(r.get("candidate_id") or ""),
                   str(r.get("role") or "")): r for r in rows
                  if r.get("event") == "specialist_checked"}
    for x in ex.get("executions") or ():
        st, kind = x.get("state"), x.get("kind")
        what = f"execution {x.get('id')}"
        if terminal and (st == "running" or (st == "planned" and not paused)):
            out.append(f"{what}: shown {st} on {on_run}")
        if kind == "agent" and st == "completed":
            e = ended.get((str(x.get("role") or ""), str(x.get("builder_id") or ""),
                           str(x.get("candidate_id") or ""), int(x.get("round") or 0)))
            if e is None and x.get("role") in _UNROUNDED_ENDS:
                e = ended.get((str(x.get("role")), str(x.get("builder_id") or ""), "", 0))
            if e is None or e.get("outcome") not in _ENDED_OK:
                out.append(f"{what}: shown completed; no successful end is recorded")
        if kind == "agent" and x.get("outcome") in ("passed", "blocked") and \
                x.get("role") in ("security_reviewer", "architecture_reviewer"):
            v = verdicts.get((int(x.get("round") or 0), str(x.get("candidate_id") or ""),
                              str(x.get("role"))))
            if v != ("block" if x["outcome"] == "blocked" else "pass"):
                out.append(f"{what}: review shown {x['outcome']}; its recorded verdict is {v!r}")
        sp = x.get("specialist") or {}
        if sp and sp.get("outcome") == "passed":
            r = specialist.get((int(x.get("round") or 0), str(x.get("candidate_id") or ""),
                                str(x.get("role") or "")))
            if r is None or r.get("outcome") != "passed":
                out.append(f"{what}: check shown passed; its recorded result is "
                           f"{(r or {}).get('outcome')!r}")
        if kind == "check" and st == "completed" and terminal and \
                (str(x.get("check") or ""), int(x.get("round") or 0),
                 str(x.get("candidate_id") or "")) not in checks_ended:
            out.append(f"{what}: check shown completed; no result is recorded")
    for key, s in (ex.get("stages") or {}).items():
        if terminal and (s.get("state") == "running" or (s.get("state") == "planned"
                                                          and not paused)):
            out.append(f"stage {key}: shown {s['state']} on {on_run}")
        if s.get("state") == "skipped" and (int(s.get("round") or 0), str(s.get("step") or "")) \
                not in skipped and not s.get("reason"):
            out.append(f"stage {key}: shown skipped with no recorded reason")
        if s.get("state") == "completed" and not s.get("executions"):
            out.append(f"stage {key}: shown completed; nothing it ran is recorded")

    # The graph.
    for n in graph.get("nodes") or ():
        st, nid = n.get("state"), str(n.get("id") or "")
        if terminal and (st in ("running", "active") or (st == "planned" and not paused)):
            out.append(f"graph {nid}: shown {st} on {on_run}")
        if st == "skipped" and not (n.get("detail") or n.get("line")):
            out.append(f"graph {nid}: shown skipped with no reason")
        res = str(n.get("result") or "")
        if nid == "step:approve":
            if res == "Approved" and not did_approve:
                out.append("graph step:approve: shown 'Approved'; no approval is recorded "
                           f"(the gate recorded {approval_before_run(rows) or 'none'!r})")
            if res == "Published" and not did_publish:
                out.append("graph step:approve: shown 'Published'; no pr_opened is recorded")
        if nid == "step:gate" and res == "Passed" and not gate_passed:
            out.append("graph step:gate: shown 'Passed'; the recorded gate did not pass")
    glabel = str((graph.get("run") or {}).get("label") or "")
    pushed = any(r.get("event") == "pushed" for r in pub)
    if glabel.startswith(("Published", "Pushed")) and not did_publish and not (
            glabel.startswith(_PUSHED) and pushed):
        out.append(f"graph run: labelled {glabel!r}; no pr_opened is recorded")

    # Made vs taken up: the activity's words and the correction turns.
    replayed = {(str(r.get("role") or ""), int(r.get("round") or 0)) for r in rows
                if r.get("event") == "role_ended" and r.get("outcome") == "replayed"}
    for a in view.get("activity") or ():
        what = str(a.get("what") or "")
        if a.get("event") == "role_ended" and "reused its answer" in what and not any(
                rnd == int(a.get("round") or 0) for _role, rnd in replayed):
            out.append(f"activity {a.get('ts')}: says an answer was reused; no replayed end "
                       "is recorded")
    from harness.specialists import selector_fix

    out += [f"correction turn: {x}" for x in selector_fix.unbacked_claims(rows)]
    out += replay_claims(run_dir, rows)
    out += view_claims(run_dir, rows, view, graph)
    # The structure beside the words, against the records.
    from harness.record import claims

    out += claims.structured(run_dir, rows, view, graph, pub)
    # A pause said as a pause, at its cause, its cut-short checks not failed.
    from harness.record import pause_claims

    out += pause_claims.unbacked(run_dir, rows, view)
    # A recorded result the current rules read differently: shown so.
    from harness.ui import reassessed_view

    out += [f"re-assessed: {x}" for x in reassessed_view.claims(run_dir, view, graph)]
    return out


# A count said beside "passed", and corrections said of a result.
_FAILED_COUNT = re.compile(r"\b(\d+) of \d+ failed\b")
_CORRECTED = re.compile(r"\b(\d+) (?:selectors?|expected values?) corrected\b")
_WITHDRAWN = re.compile(r"\b(\d+) assertions? withdrawn\b")
# A criterion's test line and who it says wrote the test (harness.ui.completeness_view).
_TEST_ORIGIN = re.compile(r"Test (\S+) .*?\((written by the test engineer before building|"
                          r"one of the task's protected files)")
_REVIEWS = re.compile(r"\b(\d+) of (\d+) reviews?(?:\(s\))? recorded and approved\b")


# Reads the words of the views against the records.
# Returns: Lines for: "passed" said beside a failed count, or more corrections, withdrawals
#   or failures said than recorded; a step shown "not reached" while a record of it in
#   that round exists; an ending said as a refusal when every check the gate failed on
#   could not complete; a final checks card drawn failed in that case; a call shown as
#   "taken up" that this run continued with its own requests; a criterion's review count
#   that is not the number of recorded verdicts; and a criterion's test said written by
#   the test engineer, or protected, where the records do not say so.
def view_claims(run_dir: Path, rows: Sequence[Mapping], view: Mapping,
                graph: Mapping) -> list[str]:
    from harness.ui import check_words, execution

    out: list[str] = []
    for x in view.get("specialists") or ():
        said = str((x.get("count") or {}).get("word") or "")
        where = f"specialist {x.get('label') or x.get('role')} (round {x.get('round')})"
        m = _FAILED_COUNT.search(said)
        if m and int(m.group(1)) and re.search(r"\bpassed\b", said):
            out.append(f"{where}: says passed beside {m.group(0)}: {said!r}")
        corr = [c for c in x.get("corrections") or () if isinstance(c, Mapping)]
        done = sum(1 for c in corr if c.get("result") in ("passed", "failed", "not_rerun"))
        gone = sum(1 for a in x.get("assertions") or () if isinstance(a, Mapping)
                   and a.get("withdrawn"))
        n = sum(int(k.group(1)) for k in _CORRECTED.finditer(said))
        if n > done:
            out.append(f"{where}: says {n} corrected; {done} correction(s) are recorded "
                       f"as replayed: {said!r}")
        k = _WITHDRAWN.search(said)
        if (int(k.group(1)) if k else 0) != gone:
            out.append(f"{where}: says {k.group(0) if k else 'nothing withdrawn'}; {gone} "
                       "assertion(s) are recorded as withdrawn")
        failed = sum(1 for a in x.get("assertions") or () if isinstance(a, Mapping)
                     and not a.get("passed") and not a.get("withdrawn"))
        if (int(m.group(1)) if m else 0) != failed:
            out.append(f"{where}: says {m.group(0) if m else 'none failed'}; {failed} counted "
                       "assertion(s) failed in its record")

    # Executed vs not reached: a step with a record of that round.
    had: dict[str, set[int]] = {}
    by_step: dict[str, set[int]] = {}
    for r in rows:
        ev, rnd = r.get("event"), int(r.get("round") or 0)
        role = {"dependency_check": "dependency_check"}.get(str(ev), "")
        if ev in ("verdict", "specialist_checked"):
            role = str(r.get("role") or "")
        if role:
            had.setdefault(role, set()).add(rnd)
        # A dependency check between rounds (on a repair baseline) is not the
        # final checks' step: only one made at the final checks is.
        step = "gate" if ev == "gate" else "" if (
            ev == "dependency_check" and r.get("when") == "baseline") else \
            execution.ROLE_STEP.get(role, "")
        if step:
            by_step.setdefault(step, set()).add(rnd)
    ex = view.get("execution") or {}
    for key, st in (ex.get("stages") or {}).items():
        step, rnd = str(st.get("step") or ""), int(st.get("round") or 0)
        if st.get("state") == "not_reached" and step in by_step and (
                rnd in by_step[step] or step not in execution.LOOP_STEPS):
            out.append(f"stage {key}: shown not reached; the records hold its result")
    for x in ex.get("incomplete") or ():
        step, rnd = str(x.get("step") or ""), int(x.get("round") or 0)
        if step in by_step and (rnd in by_step[step] or step not in execution.LOOP_STEPS):
            out.append(f"not reached: {x.get('label')} is said not reached; the records hold "
                       "its result")
    for n in graph.get("nodes") or ():
        role = str(n.get("role") or "")
        for rnd, v in (n.get("rounds_view") or {}).items():
            if v.get("state") == "not_reached" and int(rnd) in had.get(role, set()):
                out.append(f"graph {n.get('id')} round {rnd}: shown not reached; the records "
                           "hold its result in that round")

    # Refused vs could not complete: the ending's words.
    gate = check_words.last_gate(rows)
    outcomes = [r for r in rows if r.get("event") == "ticket_outcome"]
    if gate is not None and outcomes and outcomes[-1].get("status") == "escalated_gate":
        kinds = check_words.gate_kinds(gate.get("findings") or [], gate.get("failures") or [])
        if kinds["incomplete"] and not kinds["failed"]:
            phase = view.get("phase") or {}
            said = {"header": " ".join(str(phase.get(k) or "") for k in ("label", "next")),
                    "execution": str((ex.get("run") or {}).get("stopped_because") or ""),
                    "graph": str((graph.get("run") or {}).get("label") or ""),
                    "outcome": str((view.get("outcome") or {}).get("meaning") or "")}
            for a in view.get("timeline") or ():
                if a.get("event") == "outcome":
                    from harness.ui import reader

                    said["activity"] = str(a.get("said") or reader.STATUS_LABEL.get(
                        str(a.get("status") or ""), ""))
            for where, words in said.items():
                # "No check refused the change" and "not a refusal" say the opposite.
                words = re.sub(r"\b(?:no check|nothing|did not) refuse[ds]?\b|\bnot a refusal\b",
                               "", words, flags=re.IGNORECASE)
                if re.search(r"\brefus", words, re.IGNORECASE):
                    out.append(f"{where}: says the change was refused ({words[:120]!r}); the "
                               "gate failed only on checks that could not complete: "
                               + ", ".join(kinds["incomplete"]))

    # Failed vs could not complete: the final checks' card, by round.
    for n in graph.get("nodes") or ():
        if n.get("step") != "gate":
            continue
        shown = [(int(n.get("round") or 0), n.get("state"))] + [
            (int(r), v.get("state")) for r, v in (n.get("rounds_view") or {}).items()
            if str(r).isdigit() and isinstance(v, Mapping)]
        for rnd, state in shown:
            g = check_words.last_gate([r for r in rows if r.get("event") == "gate"
                                       and int(r.get("round") or 0) == rnd])
            if state != "failed" or g is None:
                continue
            kinds = check_words.gate_kinds(g.get("findings") or [], g.get("failures") or [])
            if kinds["incomplete"] and not kinds["failed"]:
                out.append(f"graph {n.get('id')} round {rnd}: drawn failed; every check the final "
                           "checks failed on could not complete: " + ", ".join(kinds["incomplete"]))

    # Taken up vs continued: a call this run took up and then went on with in
    # its own thread (its own requests) is this run's work, never "taken up".
    from harness.ui.process_graph import continued_requests

    asked: dict[str, int] = {}
    for r in rows:
        if r.get("event") == "resume_take_up" and r.get("kind") in ("answer", "check"):
            k = continued_requests(list(rows), dict(r))
            if k:
                asked[str(r.get("agent_role") or "")] = k
    for n in graph.get("nodes") or ():
        role = str(n.get("role") or "")
        line = str(n.get("line") or "")
        if role in asked and not n.get("in_run") and (
                re.match(r"(?i)taken up\b", line) or (n.get("taken_up") and not
                                                       (n.get("taken_up") or {}).get("continued"))):
            out.append(f"graph {n.get('id')}: says taken up ({line!r}); this run continued the "
                       f"call in its own thread ({asked[role]} request(s))")

    # The reviews counted for a criterion.
    from harness.ui import completeness_view

    comp = completeness_view.of(run_dir) or {}
    done_rec = [r for r in rows if r.get("event") == "completeness"]
    if comp and done_rec:
        rec = done_rec[-1]
        verdicts = {str(r.get("role")) for r in rows if r.get("event") == "verdict"
                    and int(r.get("round") or 0) == int(rec.get("round") or 0)
                    and str(r.get("candidate_id") or "") == str(rec.get("candidate_id") or "")}
        for c in comp.get("criteria") or ():
            for line in c.get("evidence") or ():
                m = _REVIEWS.search(str(line))
                if m and "milestone" not in str(line) and int(m.group(2)) != len(verdicts):
                    out.append(f"criterion {c.get('id')}: says {m.group(0)!r}; "
                               f"{len(verdicts)} review{' is' if len(verdicts) == 1 else 's are'} "
                               "recorded for the candidate")
    # Who wrote a criterion's test: the test engineer only where its accepted
    # tests (or correction) hold the file; the task's protected files only
    # where the task names it so.
    if comp:
        wrote = {str(f) for r in rows if r.get("event") in ("acceptance_tests",
                                                            "acceptance_tests_repaired")
                 and not r.get("rejected") for f in r.get("files") or ()}
        kept = {str(f) for r in rows if r.get("event") == "plan" for t in r.get("tickets") or ()
                if isinstance(t, Mapping) for f in t.get("protected_files") or ()}
        for c in comp.get("criteria") or ():
            for line in c.get("evidence") or ():
                m = _TEST_ORIGIN.match(str(line))
                if not m:
                    continue
                rel = m.group(1).split("::", 1)[0]
                if m.group(2).startswith("written by the test engineer") and rel not in wrote:
                    out.append(f"criterion {c.get('id')}: says {rel} was written by the test "
                               "engineer; no test engineer's tests holding it are recorded")
                elif m.group(2).startswith("one of the task's protected") and rel not in kept:
                    out.append(f"criterion {c.get('id')}: says {rel} is one of the task's "
                               "protected files; the task does not name it")
    return out


# Lists each browser acceptance record whose words its run's replays do not back: passed,
#   "All N assertions held" or "failed the same way" while Haskap's replay of the same
#   steps failed (or recorded nothing for) an assertion that held in the model's session
#   (harness.specialists.replay_agreement), and an "awaiting approval" outcome that rests
#   on such a pass.
# Inputs: rows default to the run's audit records.
# Returns: One line per unbacked claim.
def replay_claims(run_dir: Path, rows: Sequence[Mapping] | None = None) -> list[str]:
    from harness.specialists import replay_agreement as ra

    run_dir = Path(run_dir)
    rows = _rows(run_dir) if rows is None else rows
    out: list[str] = []
    passed_on_disagreement = False
    for i, r in enumerate(rows):
        if r.get("event") != "specialist_checked" or r.get("role") != "browser_acceptance":
            continue
        dis = ra.recorded_disagreements(r.get("assertions") or [], run_dir / str(r.get("artifacts") or "-"))
        if not dis:
            continue
        ids = ", ".join(d["id"] for d in dis[:8])
        where = (f"browser acceptance (row {i}, round {r.get('round')}, "
                 f"{r.get('candidate_id') or 'base'})")
        said = " ".join([str(r.get("summary") or ""), *map(str, r.get("evidence") or ())])
        if r.get("outcome") == "passed":
            passed_on_disagreement = True
            out.append(f"{where}: recorded passed; Haskap's replay without the model did not pass "
                       f"{ids}, which held in the model's session")
        elif re.search(r"\bAll \d+ assertions held\b|\bThe one assertion held\b",
                       str(r.get("summary") or "")):
            out.append(f"{where}: says every assertion held; Haskap's replay did not pass {ids}")
        if ra.SAME_WAY in said:
            out.append(f"{where}: says the replay \"failed the same way\"; it also failed {ids}, "
                       "which held in the model's session")
    outcomes = [r for r in rows if r.get("event") == "ticket_outcome"]
    if passed_on_disagreement and outcomes and outcomes[-1].get("status") == "awaiting_approval":
        out.append("outcome: 'awaiting approval' rests on a browser acceptance pass that "
                   "Haskap's own replay did not confirm")
    return out


__all__ = ("APPROVAL_NOT_REQUIRED", "APPROVAL_RECORDED", "approval_before_run", "approved",
           "published", "replay_claims", "unbacked", "view_claims")
