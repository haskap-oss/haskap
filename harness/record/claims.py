# harness/record/claims.py
# Purpose: Checks the run page's structured claims against the run's structured records.
# Used by: harness.record.truthful (unbacked).
# harness.record.truthful reads the words the pages say, and words drift. This compares
# the structure each view carries beside its words (the value the words were made from)
# with the run's own records, field by field: candidate identity (a check result's
# revision and candidate are its record's; a candidate's shown commit is the one its
# reviews examined; the candidate offered for approval has the identity the final checks
# judged); each check result's status, read under the current rules
# (harness.record.reassess), and each gate finding's status; browser-check counts,
# recounted from the record's assertions and the replay files; the run's status and the
# final checks' card; approval and publication shown only as recorded; a card shows the
# latest result of its check in its round; provenance (made here or taken up from the
# run this one resumed, the replays an assertion cites, and a comparison with the
# original code, which is never the candidate's result); the dependency check's status
# on each candidate, card and gate; and the candidate's standing (harness.ui.standing):
# no success mark while it does not pass now or cannot be approved.
# Text is still read where no structure exists (harness.record.truthful).

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

# A check result's status, as recorded (harness.specialists.runners).
CHECK_STATUSES = ("passed", "failed", "incomplete", "inconclusive", "reported", "not_run")
# A gate finding's status: decide.gate writes "<name>: <word>", then, when
# there is a reason, an em dash (U+2014) between spaces and the reason.
GATE_WORDS = {"passed": "passed", "failed": "failed", "incomplete": "incomplete",
              "not applicable": "not_applicable"}


# Returns: The timestamp text with a trailing "Z" written as "+00:00", so record and view
#   timestamps of one moment compare equal.
def _ts(v) -> str:
    # The record's "...Z" and the view's isoformat "+00:00" name one moment.
    ts = str(v or "")
    return ts[:-1] + "+00:00" if ts.endswith("Z") else ts


# Returns: A role's value (an enum's .value, or the text itself), "" for none.
def _role(v) -> str:
    return str(getattr(v, "value", v) or "")


# Returns: The key a check result is matched on between records and views: (timestamp, role, round).
def _key(r: Mapping) -> tuple:
    return (_ts(r.get("ts") or r.get("at")), _role(r.get("role")), int(r.get("round") or 0))


# Returns: A run id without its "run-" prefix, first 6 characters (how cards name a run).
def _short(run_id: str) -> str:
    return str(run_id or "").removeprefix("run-")[:6]


# Returns: A gate finding's status from its recorded detail ("<name>: <word>", optionally
#   followed by a U+2014 dash and a reason): passed, failed, incomplete or not_applicable;
#   from its `passed` flag when the word is not one of those.
def gate_status(finding: Mapping) -> str:
    detail = str(finding.get("detail") or "")
    head = detail.split(" — ", 1)[0]
    word = head.split(": ", 1)[1].strip() if ": " in head else ""
    if word in GATE_WORDS:
        return GATE_WORDS[word]
    return "passed" if finding.get("passed") else "failed"


# Recounts a browser check's result from its assertions.
# Returns: {"counted" (all but withdrawn), "withdrawn", "held" (held in the session and in
#   its replay), "session_only" (held in the session, not in Haskap's replay),
#   "no_result", "failed", "corrected" (corrections whose replay ran)}.
def recount(assertions: Sequence[Mapping], corrections: Sequence[Mapping] = ()) -> dict:
    rows = [a for a in assertions if isinstance(a, Mapping)]
    counted = [a for a in rows if not a.get("withdrawn")]
    n = {"counted": len(counted), "withdrawn": len(rows) - len(counted), "held": 0,
         "session_only": 0, "no_result": 0, "failed": 0}
    for a in counted:
        rp = a.get("replay")
        if a.get("passed") is True:
            n["session_only" if isinstance(rp, Mapping) and rp.get("passed") is not True
              else "held"] += 1
        elif a.get("passed") is None and "passed" in a:
            n["no_result"] += 1
        else:
            n["failed"] += 1
    n["corrected"] = sum(1 for c in corrections if isinstance(c, Mapping)
                         and c.get("result") in ("passed", "failed", "not_rerun"))
    return n


# ------------------------------------------------------------------ records
# Collects what the records say, keyed the way the views name it.
# Returns: A dict with run_id, checks (each `specialist_checked` result by _key, with its
#   status under the current rules, assertions marked from replay files, whether a call
#   of it was made in this run and where it was taken up from), gates by round, the
#   reassessment, the last ticket_outcome status, earlier runs (lineage plus every run the
#   records name as an origin), the last postrun_result state and gated candidate, the
#   commits reviews examined (scrub_verified), and the dependency check records and skips.
# Errors: Through harness.record.reassess and the replay file readers.
def facts(run_dir: Path, rows: Sequence[Mapping]) -> dict:
    from harness.record import reassess
    from harness.specialists import replay_agreement as ra

    run_dir = Path(run_dir)
    now = reassess.of_run(run_dir, rows)
    changed = {c["row"]: c for c in now["checks"]}
    checks: dict[tuple, dict] = {}
    called = {(_role(r.get("role")), int(r.get("round") or 0), str(r.get("candidate_id") or ""))
              for r in rows if r.get("event") == "role_started"}
    took = {(_role(r.get("agent_role")), int(r.get("round") or 0),
             str(r.get("candidate_id") or "")): str(r.get("origin_run_id") or "")
            for r in rows if r.get("event") == "resume_take_up" and r.get("kind") == "check"}
    for i, r in enumerate(rows):
        if r.get("event") != "specialist_checked":
            continue
        n = changed.get(i)
        assertions = [dict(a) for a in (n["assertions"] if n else r.get("assertions") or [])
                      if isinstance(a, Mapping)]
        if n is None and r.get("artifacts"):
            ra.mark_from_files(assertions, run_dir / str(r["artifacts"]))
        ident = (_role(r.get("role")), int(r.get("round") or 0), str(r.get("candidate_id") or ""))
        checks[_key(r)] = {
            "row": i, "role": ident[0], "round": ident[1], "candidate_id": ident[2],
            "revision": str(r.get("revision") or ""), "status": n["outcome"] if n else
            str(r.get("outcome") or ""), "recorded": str(r.get("outcome") or ""),
            "assertions": assertions, "corrections": list(r.get("corrections") or []),
            "artifacts": str(r.get("artifacts") or ""), "baseline": dict(r.get("baseline") or {}),
            "made_here": ident in called, "taken_up_from": took.get(ident, "")}
    gates: dict[int, Mapping] = {}
    for r in rows:
        if r.get("event") == "gate":
            gates[int(r.get("round") or 0)] = r
    outs = [r for r in rows if r.get("event") == "ticket_outcome"]
    # The runs of its lineage (harness.record.lineage), and every run its
    # records name as where something was taken up from.
    from harness.record import lineage as runs

    lineage = {d.name for d in runs.before(run_dir)}
    origins = {str(r.get(k) or "") for r in rows
               for k in ("origin_run_id", "taken_up_from", "from_run") if isinstance(r.get(k), str)}
    post = [r for r in rows if r.get("event") == "postrun_result"]
    return {"run_id": run_dir.name, "checks": checks, "gates": gates, "reassessed": now,
            "status": str(outs[-1].get("status") or "") if outs else "",
            "earlier_runs": {x for x in lineage | origins if x},
            "integrity": str(post[-1].get("state") or "") if post else "",
            "gated": dict(post[-1].get("gated_candidate") or {}) if post else {},
            "reviewed": {(int(r.get("round") or 0), str(r.get("candidate_id") or "")):
                         str(r.get("commit") or "") for r in rows
                         if r.get("event") == "scrub_verified" and r.get("commit")},
            "dependency": [r for r in rows if r.get("event") == "dependency_check"],
            "dependency_skips": [r for r in rows if r.get("event") == "stage_skipped"
                                 and r.get("stage") == "dependency_check"]}


# Returns: The final checks of one round as passed, failed or incomplete (every failure
#   other than human_approval could not complete), taking the current rules' reading of
#   that round into account.
def _gate_status(g: Mapping, reassessed: Mapping | None) -> str:
    rest = [x for x in g.get("failures") or () if x != "human_approval"]
    now = reassessed if reassessed and reassessed.get("round") == g.get("round") else None
    if not rest and not now:
        return "passed"
    failed = any(gate_status(_finding(g, x)) == "failed" for x in rest) or bool(
        now and any(c.get("outcome") == "failed" for c in now.get("changed") or ()))
    return "failed" if failed else "incomplete"


# Returns: The gate's finding for a check name, or {}.
def _finding(g: Mapping, check: str) -> Mapping:
    return next((f for f in g.get("findings") or () if isinstance(f, Mapping)
                 and f.get("check") == check), {})


# ------------------------------------------------------------------ claims
# Lists each structured claim of the run page and its graph that the records do not back.
# Inputs: rows are the run's audit records; view and graph are the page payloads;
#   publication is the publication record.
# Returns: One line per unbacked claim; [] when all agree.
def structured(run_dir: Path, rows: Sequence[Mapping], view: Mapping, graph: Mapping,
               publication: Sequence[Mapping] = ()) -> list[str]:
    f = facts(run_dir, rows)
    out: list[str] = []
    out += _checks(f, view, graph, Path(run_dir))
    out += _gates(f, view, graph)
    out += _identity(f, view)
    out += _verdict(f, view, graph, rows, publication)
    out += _provenance(f, graph)
    out += _dependency(f, view, graph)
    out += _standing(f, view, graph)
    out += _baseline(f, view, graph, Path(run_dir))
    return out


# Returns: Lines for a Graph card whose comparison-with-the-original-code line differs from
#   the one kept on disk with its result, and for approval offered while a final-round
#   check that has such a comparison did not pass (the base never stands in for the candidate).
def _baseline(f: dict, view: Mapping, graph: Mapping, run_dir: Path) -> list[str]:
    from harness.specialists import baseline as bl

    out: list[str] = []
    for n in graph.get("nodes") or ():
        views = [(f"graph {n.get('id')}", n)] + [
            (f"graph {n.get('id')} round {k}", v) for k, v in (n.get("rounds_view") or {}).items()
            if isinstance(v, Mapping)]
        for where, v in views:
            cl, said = v.get("claim") or {}, str(v.get("baseline") or "")
            if not said or not isinstance(cl, Mapping):
                continue
            rec = f["checks"].get(_key(cl)) if cl.get("kind") == "check" else None
            if rec is None:
                out.append(f"{where}: shows a comparison with the original code for no "
                           "recorded check")
                continue
            disk = bl.on_disk(run_dir / rec["artifacts"]) if rec["artifacts"] else {}
            if said != bl.line(disk):
                out.append(f"{where}: says {said!r}; the comparison kept with its result says "
                           f"{bl.line(disk)!r}")
    if (view.get("eligibility") or {}).get("state") == "eligible" and f["gates"]:
        last = max(f["gates"])
        for rec in f["checks"].values():
            if rec["round"] == last and rec["baseline"] and rec["status"] != "passed":
                out.append(f"approval: offered while its {rec['role']} check of round {last} is "
                           f"{rec['status']!r}; a comparison with the original code is not a pass")
    return out


# Returns: Every graph card's claim and each round view's claim, as (where, claim).
def _cards(graph: Mapping) -> list[tuple[str, Mapping]]:
    got = []
    for n in graph.get("nodes") or ():
        if isinstance(n.get("claim"), Mapping) and n["claim"]:
            got.append((f"graph {n.get('id')}", n["claim"]))
        for rnd, v in (n.get("rounds_view") or {}).items():
            if isinstance(v, Mapping) and isinstance(v.get("claim"), Mapping) and v["claim"]:
                got.append((f"graph {n.get('id')} round {rnd}", v["claim"]))
    return got


# Returns: Lines for check results whose shown revision, candidate, status, drawn state,
#   counts, cited replays or comparison with the original code differ from the records,
#   for cards that show a result recorded nowhere or superseded by a later revision in
#   their round, and for execution entries whose check status no record has.
def _checks(f: dict, view: Mapping, graph: Mapping, run_dir: Path) -> list[str]:
    from harness.specialists import baseline as bl
    from harness.specialists import replay_agreement as ra
    from harness.ui.execution import specialist_state

    out: list[str] = []
    checks = f["checks"]
    for x in view.get("specialists") or ():
        where = f"specialist {x.get('label') or x.get('role')} (round {x.get('round')})"
        rec = checks.get(_key(x))
        if rec is None:
            out.append(f"{where}: shown; no record of it")
            continue
        # Identity: the revision and candidate it names are its record's.
        if str(x.get("revision") or "") != rec["revision"]:
            out.append(f"{where}: names revision {str(x.get('revision'))[:12]!r}; its record is "
                       f"of {rec['revision'][:12]!r}")
        if str(x.get("candidate_id") or "") != rec["candidate_id"]:
            out.append(f"{where}: names candidate {x.get('candidate_id')!r}; its record is of "
                       f"{rec['candidate_id']!r}")
        # Status, and the state and word the page draws from it.
        if x.get("outcome") != rec["status"]:
            out.append(f"{where}: shown {x.get('outcome')!r}; its record reads {rec['status']!r}"
                       + (f" (recorded {rec['recorded']!r})" if rec["recorded"] != rec["status"]
                          else ""))
        elif (x.get("state"), x.get("word")) != (_unverifiable(f, rec) or specialist_state(
                rec["status"], bool(x.get("blocking")), str(x.get("authority") or ""))):
            out.append(f"{where}: drawn {x.get('state')!r} ({x.get('word')!r}) for a "
                       f"{rec['status']!r} result")
        # Counts.
        if rec["role"] == "browser_acceptance" and rec["assertions"]:
            got, want = x.get("count") or {}, recount(rec["assertions"], rec["corrections"])
            for k, v in want.items():
                if k in got and int(got.get(k) or 0) != v:
                    out.append(f"{where}: counts {k} {got.get(k)}; its record and replays give {v}")
            head = str(got.get("head") or "")
            said = (f"{want['failed']} of {want['counted']} failed" if want["failed"] else
                    f"{want['held']} of {want['counted']} held")
            if head and said not in head:
                out.append(f"{where}: says {head!r}; its count is {said!r}")
        # Provenance of the replays an assertion's result cites.
        art = run_dir / rec["artifacts"] if rec["artifacts"] else None
        sources = set(ra.on_disk(art)) if art is not None else set()
        for a in x.get("assertions") or ():
            rp = a.get("replay") if isinstance(a, Mapping) else None
            if isinstance(rp, Mapping) and rp.get("by") and rp["by"] not in sources and not (
                    rp["by"] == "replay" and any(s.startswith(ra.EARLIER_PREFIX) for s in sources)):
                out.append(f"{where}: assertion {a.get('id')} cites Haskap's {rp['by']!r} replay; "
                           "no such replay is kept with its result")
        # A comparison with the original code: its own record, never the result.
        b = x.get("baseline") or {}
        if b or rec["baseline"]:
            disk = bl.on_disk(art) if art is not None else {}
            if not disk:
                out.append(f"{where}: shows a comparison with the original code; none is kept "
                           "with its result")
            else:
                if [(i.get("id"), i.get("classification")) for i in b.get("items") or ()] != \
                        [(i.get("id"), i.get("classification")) for i in disk.get("items") or ()]:
                    out.append(f"{where}: its comparison with the original code is not the one "
                               "kept with its result")
                if str(disk.get("candidate_revision") or "") != rec["revision"]:
                    out.append(f"{where}: its comparison with the original code was made for "
                               f"revision {str(disk.get('candidate_revision'))[:12]!r}, not "
                               f"{rec['revision'][:12]!r}")
                if disk.get("by") != bl.BY or disk.get("model_requests"):
                    out.append(f"{where}: its comparison with the original code is not "
                               "Haskap's own replay")
                if rec["status"] == "passed" and any(
                        any(c.get("passed") is False for c in i.get("candidate") or ())
                        for i in disk.get("items") or ()):
                    out.append(f"{where}: shown passed; the candidate failed what its "
                               "comparison with the original code replayed")
    # The cards: the record each names, of the latest result of its round.
    latest: dict[tuple, dict] = {}
    for rec in checks.values():
        k = (rec["role"], rec["round"], rec["candidate_id"])
        if k not in latest or rec["row"] > latest[k]["row"]:
            latest[k] = rec
    for where, cl in _cards(graph):
        if cl.get("kind") != "check":
            continue
        rec = checks.get(_key(cl))
        if rec is None:
            out.append(f"{where}: shows a {cl.get('role')} result recorded nowhere")
            continue
        if cl.get("status") != rec["status"]:
            out.append(f"{where}: shown {cl.get('status')!r}; its record reads {rec['status']!r}")
        if cl.get("revision") != rec["revision"] or cl.get("candidate_id") != rec["candidate_id"]:
            out.append(f"{where}: names {cl.get('candidate_id')!r} at "
                       f"{str(cl.get('revision'))[:12]!r}; its record is of "
                       f"{rec['candidate_id']!r} at {rec['revision'][:12]!r}")
        new = latest.get((rec["role"], rec["round"], rec["candidate_id"]))
        if new is not None and new["row"] != rec["row"] and new["revision"] != rec["revision"]:
            out.append(f"{where}: shows the result of revision {rec['revision'][:12]!r}; a later "
                       f"result of round {rec['round']} is of {new['revision'][:12]!r}")
    for x in ((view.get("execution") or {}).get("executions") or ()):
        sp = x.get("specialist") or {}
        if not sp.get("outcome"):
            continue
        mine = {r["status"] for r in checks.values() if r["role"] == _role(x.get("role"))
                and r["round"] == int(x.get("round") or 0)
                and r["candidate_id"] == str(x.get("candidate_id") or "")}
        if mine and sp["outcome"] not in mine:
            out.append(f"execution {x.get('id')}: check shown {sp['outcome']!r}; its records "
                       f"read {', '.join(sorted(mine))}")
    return out


# Returns: Lines for each shown gate finding whose status differs from the gate's record
#   (or is shown re-assessed when the current rules read it as recorded), and for final
#   checks cards that differ from the records.
def _gates(f: dict, view: Mapping, graph: Mapping) -> list[str]:
    out: list[str] = []
    re_gate = (f["reassessed"] or {}).get("gate") or {}
    changed = {c["check"] for c in re_gate.get("changed") or ()}
    shown = [(f"final checks of {c.get('candidate_id')} (round {c.get('round')})",
              int(c.get("round") or 0), (c.get("gate") or {}).get("findings") or ())
             for c in view.get("candidates") or () if c.get("gate")]
    last = max(f["gates"]) if f["gates"] else None
    if last is not None:
        shown.append(("outcome", last, (view.get("outcome") or {}).get("findings") or ()))
    for where, rnd, findings in shown:
        g = f["gates"].get(rnd)
        if g is None:
            continue
        for x in findings:
            if not isinstance(x, Mapping):
                continue
            rec = _finding(g, str(x.get("check") or ""))
            if not rec:
                out.append(f"{where}: shows {x.get('check')!r}; the gate recorded no such check")
                continue
            if x.get("reassessed"):
                if x.get("check") not in changed or rnd != re_gate.get("round"):
                    out.append(f"{where}: {x.get('check')!r} shown re-assessed; the current rules "
                               "read it as recorded")
                continue
            if x.get("check") in changed and rnd == re_gate.get("round") and x.get("passed"):
                continue        # reassessed_view.claims says this one
            if bool(x.get("passed")) != bool(rec.get("passed")) or \
                    gate_status(x) != gate_status(rec):
                out.append(f"{where}: {x.get('check')!r} shown {gate_status(x)}; the gate "
                           f"recorded {gate_status(rec)}")
    for where, cl in _cards(graph):
        if cl.get("kind") != "gate":
            continue
        g = f["gates"].get(int(cl.get("round") or 0))
        if g is None:
            out.append(f"{where}: shows final checks of round {cl.get('round')}; none is recorded")
            continue
        want = _gate_status(g, re_gate or None)
        if cl.get("gate") != want:
            out.append(f"{where}: final checks shown {cl.get('gate')!r}; the records read {want!r}")
    return out


# Returns: Lines for a candidate shown at a commit other than the one its reviews examined,
#   and for an approval that offers a candidate whose identity fields
#   (harness.record.taken_up_candidate.BOUND) differ from the candidate the final checks judged.
def _identity(f: dict, view: Mapping) -> list[str]:
    out: list[str] = []
    for c in view.get("candidates") or ():
        commit = str(c.get("commit") or "")
        seen = f["reviewed"].get((int(c.get("round") or 0), str(c.get("candidate_id") or "")))
        if commit and seen and commit != seen:
            out.append(f"candidate {c.get('candidate_id')} (round {c.get('round')}): shown at "
                       f"commit {commit[:12]}; its reviews examined {seen[:12]}")
    shown = ((view.get("integrity") or {}).get("candidate") or {})
    gated = f["gated"]
    from harness.record.taken_up_candidate import BOUND

    for k in BOUND:
        if shown.get(k) and gated.get(k) and shown[k] != gated[k]:
            out.append(f"approval: offers the candidate with {k} {str(shown[k])[:16]!r}; the "
                       f"final checks judged {str(gated[k])[:16]!r}")
    return out


# Returns: Lines for a finished run shown with another status than it recorded; for
#   approval offered while its final checks did not pass, the current rules make it not
#   approvable, or the integrity check did not record "passed"; and for an approval card
#   shown approved or published without the record of it.
def _verdict(f: dict, view: Mapping, graph: Mapping, rows: Sequence[Mapping],
             publication: Sequence[Mapping]) -> list[str]:
    from harness.record import truthful

    out: list[str] = []
    status = f["status"]
    terminal = not view.get("running")
    shown = {"outcome": (view.get("outcome") or {}).get("status"),
             "graph run": (graph.get("run") or {}).get("status")}
    for where, s in shown.items():
        if terminal and status and s not in (None, "", status):
            out.append(f"{where}: the run is shown as {s!r}; it recorded {status!r}")
    el = view.get("eligibility") or {}
    if el.get("state") == "eligible" and f["gates"]:
        g = f["gates"][max(f["gates"])]
        why = ("its final checks did not pass" if _gate_status(
                   g, (f["reassessed"] or {}).get("gate")) != "passed" else
               "it is not approvable under the current rules"
               if (f["reassessed"] or {}).get("outcome") else
               f"its integrity check recorded {f['integrity'] or 'nothing'!r}"
               if f["integrity"] != "passed" else "")
        if why:
            out.append(f"approval: offered; {why}")
    did_approve = truthful.approved(rows, publication)
    did_publish = truthful.published(publication)
    for where, cl in _cards(graph):
        if cl.get("kind") != "approval":
            continue
        if cl.get("approval") == "approved" and not did_approve:
            out.append(f"{where}: shown approved; no approval is recorded (the gate recorded "
                       f"{truthful.approval_before_run(rows) or 'none'!r})")
        if cl.get("approval") == "published" and not did_publish:
            out.append(f"{where}: shown published; no pr_opened is recorded")
    return out


# Returns: ("warning", the unverifiable word) for a recorded pass whose evidence files are
#   gone under the current rules (reassess's "unverifiable"), else None.
def _unverifiable(f: dict, rec: Mapping) -> tuple[str, str] | None:
    from harness.ui.reassessed_view import UNVERIFIABLE_WORD

    gate = (f["reassessed"] or {}).get("gate") or {}
    hit = any(c.get("outcome") == "unverifiable" and c.get("role") == rec["role"]
              for c in gate.get("changed") or ()) and gate.get("round") == rec["round"]
    return ("warning", UNVERIFIABLE_WORD) if hit and rec["status"] == "passed" else None


# Returns: Lines where the candidate's standing (harness.ui.standing) disagrees with the
#   records: recorded status, current assessment, approval state, eligibility, historical
#   record, success marks and badges, the graph's standing, and graph steps drawn
#   completed while approval or assessment says otherwise.
def _standing(f: dict, view: Mapping, graph: Mapping) -> list[str]:
    from harness.ui import standing

    out: list[str] = []
    sd = view.get("standing")
    status = f["status"]
    if status not in standing.RECORDED:
        if sd:
            out.append(f"standing: shown for a run that recorded {status!r}")
        return out
    if not sd:
        return ["standing: not shown for a candidate recorded as passing"]
    if (sd.get("recorded") or {}).get("status") != status:
        out.append(f"standing: recorded status shown {(sd.get('recorded') or {}).get('status')!r}; "
                   f"it recorded {status!r}")
    changed = list(((f["reassessed"] or {}).get("gate") or {}).get("changed") or ())
    g = f["gates"][max(f["gates"])] if f["gates"] else {}
    failed = [x for x in g.get("failures") or () if x != "human_approval"]
    want = ("unverifiable" if changed and all(c.get("outcome") == "unverifiable" for c in changed)
            else "not_passing" if changed or failed else "passed")
    now = (sd.get("assessment") or {}).get("state")
    appr = (sd.get("approval") or {}).get("state")
    if now != want:
        out.append(f"standing: assessment shown {now!r}; the records under the current rules "
                   f"read {want!r}")
    if want != "passed" and appr in ("eligible", "waiting", "unavailable"):
        out.append(f"standing: approval shown {appr!r}; the assessment is {want!r}")
    if appr == "eligible" and (view.get("eligibility") or {}).get("state") != "eligible":
        out.append("standing: approval shown eligible; the page's eligibility is "
                   f"{(view.get('eligibility') or {}).get('state')!r}")
    record = (view.get("phase") or {}).get("phase") == "record"
    if record != (appr == "historical") and appr != "published":
        out.append(f"standing: approval shown {appr!r} on a run whose page is "
                   + ("a historical record" if record else "not a historical record"))
    ok = want == "passed" and appr in standing.SUCCESS_APPROVAL
    if not ok and (sd.get("tone") == "ok" or sd.get("icon") == "completed"):
        out.append(f"standing: drawn as a success ({sd.get('icon')}, {sd.get('tone')!r}) while the "
                   f"assessment is {want!r} and the approval {appr!r}")
    if appr == "historical" and sd.get("icon") != "record":
        out.append(f"standing: a historical record drawn {sd.get('icon')!r}, not as a record")
    if want != "passed" and not (sd.get("badge") or {}).get("label"):
        out.append(f"standing: the assessment {want!r} has no badge")
    gs = graph.get("standing")
    if gs is not None and ((gs.get("assessment") or {}).get("state"),
                           (gs.get("approval") or {}).get("state")) != (now, appr):
        out.append("graph: the candidate's standing differs from the run page's")
    for n in graph.get("nodes") or ():
        if ok:
            break
        nid = str(n.get("id") or "")
        if nid == "step:approve" and n.get("state") == "completed" and appr != "published":
            out.append(f"graph {nid}: drawn completed; the approval is {appr!r}")
        if nid == "step:gate" and changed and n.get("state") == "completed":
            out.append(f"graph {nid}: drawn completed; the assessment is {want!r}")
    return out


# Returns: Lines for a card that names an origin run outside the lineage, or says a check
#   was made in this run (or another) when the records say otherwise.
def _provenance(f: dict, graph: Mapping) -> list[str]:
    out: list[str] = []
    earlier = {_short(x): x for x in f["earlier_runs"]}
    for n in graph.get("nodes") or ():
        tu = n.get("taken_up") if isinstance(n.get("taken_up"), Mapping) else None
        if tu and tu.get("from") and str(tu["from"]) not in earlier:
            out.append(f"graph {n.get('id')}: says taken up from {tu['from']!r}; no run of its "
                       "lineage by that name is recorded")
    for where, cl in _cards(graph):
        if cl.get("kind") != "check":
            continue
        rec = f["checks"].get(_key(cl))
        if rec is None:
            continue
        made = str(cl.get("run") or "")
        if made == f["run_id"] and not rec["made_here"]:
            out.append(f"{where}: shown as this run's work; no call of it is recorded here"
                       + (f" (kept from {rec['taken_up_from']})" if rec["taken_up_from"] else ""))
        elif made and made != f["run_id"] and (rec["made_here"] or made != (
                rec["taken_up_from"] or made)):
            out.append(f"{where}: shown as made in {made}; the records "
                       + ("show a call of it in this run" if rec["made_here"] else
                          f"keep it from {rec['taken_up_from']}"))
    return out


# Returns: The dependency status a view shows: its own `status`, else the status its
#   `outcome` maps to, else "not checked" (not reached) or "not applicable".
def _dependency_status_shown(dep: Mapping) -> str:
    from harness.decide.checks import dependency_status as ds

    if dep.get("status"):
        return str(dep["status"])
    if dep.get("outcome") in ds.OF_OUTCOME:
        return ds.OF_OUTCOME[dep["outcome"]]
    return ds.NOT_CHECKED if dep.get("state") == "not_reached" else ds.INAPPLICABLE


# Returns: Lines where the dependency check's status on a candidate, a card or the gate
#   differs from the dependency_check record of that round.
def _dependency(f: dict, view: Mapping, graph: Mapping) -> list[str]:
    from harness.decide.checks import dependency_status as ds

    out: list[str] = []
    recs = f["dependency"]

    # Returns: The last dependency check record of a round for the candidate (or for all
    #   candidates), or None.
    def of(rnd: int, cand: str) -> Mapping | None:
        mine = [r for r in recs if int(r.get("round") or 0) == rnd
                and str(r.get("candidate_id") or "") in ("", cand)]
        return mine[-1] if mine else None

    for c in view.get("candidates") or ():
        dep = c.get("dependency")
        if not isinstance(dep, Mapping):
            continue
        rnd, cand = int(dep.get("round") or c.get("round") or 0), str(c.get("candidate_id") or "")
        where = f"candidate {cand} (round {c.get('round')}): dependency check"
        said, rec = _dependency_status_shown(dep), of(rnd, cand)
        if dep.get("applies") in ("here", "earlier"):
            if rec is None:
                out.append(f"{where}: shown {said}; no dependency check of round {rnd} is recorded")
            elif said != ds.of_record(rec):
                out.append(f"{where}: shown {said}; its record reads {ds.of_record(rec)}")
        elif rec is not None and int(c.get("round") or 0) == rnd:
            out.append(f"{where}: shown {said}; the records hold a dependency check of round {rnd}"
                       f" ({ds.of_record(rec)})")
    for where, cl in _cards(graph):
        if cl.get("kind") != "dependency":
            continue
        rec = of(int(cl.get("round") or 0), str(cl.get("candidate_id") or ""))
        if rec is None or cl.get("dependency_status") != ds.of_record(rec):
            out.append(f"{where}: dependency check shown {cl.get('dependency_status')!r}; its "
                       f"record reads {ds.of_record(rec) if rec is not None else 'nothing'!r}")
    # The gate and the check use one vocabulary.
    for rnd, g in f["gates"].items():
        fd = _finding(g, "required_check:dependency_scan")
        rec = of(rnd, str(next((r.get("candidate_id") for r in recs
                                if int(r.get("round") or 0) == rnd), "")))
        if not fd or rec is None:
            continue
        want = ds.GATE_VALUE[ds.of_record(rec)]
        got = ds.GATE_VALUE.get(ds.of_gate_finding(fd))
        if want is not got:
            out.append(f"final checks (round {rnd}): the dependency check counted "
                       f"{ds.of_gate_finding(fd)}; its record of that round reads "
                       f"{ds.of_record(rec)}")
    return out


__all__ = ("CHECK_STATUSES", "facts", "gate_status", "recount", "structured")
