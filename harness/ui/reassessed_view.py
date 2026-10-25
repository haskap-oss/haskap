# harness/ui/reassessed_view.py
# Purpose: Marks the run page and Graph where the current rules read a recorded result differently.
# Used by: harness.record.claims, harness.record.truthful, harness.ui.reader, harness.ui.run_graph.
#
# What the pages show of a recorded result the current rules read differently
# (harness.record.reassess). A result recorded as a pass can, under the current rules,
# be a browser acceptance that could not complete. The page says what the current rules
# read beside what was recorded, never silently in its place: each changed result
# carries "reassessed" ("Re-assessed under current rules: ... (recorded at the time as:
# ...)"), and so do the final checks, the run (view["reassessed"]), the Graph's cards
# and the approval, which is not offered (reader.eligibility's "reassessed" state, from
# reader.code_checks). apply_view marks the run page's view, apply_graph the run's
# graph, and claims lists what harness.record.truthful checks of both.

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

MARK = "Re-assessed"
# A recorded pass whose evidence files are gone (``reassess``'s ``unverifiable``).
UNVERIFIABLE_WORD = "Cannot be established"


# Returns (time, role, round) of a record row or view entry, the key that matches a
# re-assessed record row to the view's specialist entry ("...Z" times are read as "+00:00").
def _key(r: Mapping) -> tuple:
    # The record's "...Z" and the view's isoformat "+00:00" name one moment.
    ts = str(r.get("ts") or "")
    role = r.get("role")
    return (ts[:-1] + "+00:00" if ts.endswith("Z") else ts,
            str(getattr(role, "value", role) or ""), r.get("round"))


# Returns rows as a list, or when rows is None the run's rows as reassess reads them
# (the list its checks[].row indexes, through the private reassess._rows).
def _row_ts(run_dir: Path, rows: Sequence[Mapping] | None) -> list[Mapping]:
    if rows is not None:
        return list(rows)
    from harness.record import reassess

    return reassess._rows(run_dir)


# Rewrites one specialist entry x of the view as the current rules read it (n is a
# reassess check): outcome, classification, blocking, summary, uncertainty, assertions,
# evidence and correction history, state/word, count and withdrawn notes, with what was
# recorded kept under x["reassessed"].
# Side effects: Changes x in place.
def _now_view(x: dict, n: Mapping) -> None:
    from harness.ui.check_words import browser_count
    from harness.ui.correction_view import split
    from harness.ui.evidence_text import plain
    from harness.ui.execution import specialist_state

    x["reassessed"] = {"words": n["words"], "why": n["why"], "recorded": dict(n["recorded"]),
                       "outcome_changed": bool(n.get("outcome_changed"))}
    for k in ("outcome", "classification", "blocking", "summary", "uncertainty", "assertions"):
        x[k] = n[k]
    x["evidence"], x["correction_history"] = map(plain, split(
        list(n.get("evidence") or x.get("evidence") or []), x.get("corrections") or [],
        n["assertions"]))
    x["state"], x["word"] = specialist_state(n["outcome"], bool(n["blocking"]),
                                             str(x.get("authority") or ""))
    x["count"] = browser_count(n["outcome"], x["word"], n["assertions"], x.get("corrections") or [])
    from harness.ui.check_words import withdrawn_note

    # A withdrawal the rules do not allow is not one: its row says its result.
    x["withdrawn"] = {str(a.get("id")): withdrawn_note(a) for a in n["assertions"]
                      if isinstance(a, Mapping) and a.get("withdrawn")}


# Marks every re-assessed result in a reader.live_view view: specialist and execution
# entries, the round's final checks, the checks milestone, outcome["reassessed"] and
# view["reassessed"]. A pass whose evidence files are gone is marked unverifiable.
# Returns: the same view, changed in place; unchanged when reassess finds nothing.
def apply_view(view: dict, run_dir: Path) -> dict:
    from harness.record import reassess

    got = reassess.of_run(run_dir)
    if not got["checks"] and not got["gate"]:
        return view
    rows = _row_ts(run_dir, None)
    by_key = {_key(rows[c["row"]]): c for c in got["checks"] if c["row"] < len(rows)}
    for x in view.get("specialists") or ():
        n = by_key.get(_key(x))
        if n is not None:
            _now_view(x, n)
    gate = got["gate"]
    if gate is not None:
        changed = {c["check"]: c for c in gate["changed"]}
        for c in view.get("candidates") or ():
            g = c.get("gate") or {}
            if c.get("round") != gate["round"] or not g:
                continue
            g["findings"] = [({**f, "passed": False, "reassessed": True,
                               "detail": changed[f["check"]]["words"]}
                              if isinstance(f, Mapping) and f.get("check") in changed else f)
                             for f in g.get("findings") or ()]
            g["failures"] = list(dict.fromkeys([*(g.get("failures") or ()), *changed]))
            g["passed"] = False
            g["reassessed"] = [c2["words"] for c2 in gate["changed"]]
        for c2 in gate["changed"]:
            if not c2.get("missing"):
                continue
            # A pass whose evidence files are gone: shown as recorded, said
            # to be beyond checking now, never drawn as a pass.
            for x in view.get("specialists") or ():
                if x.get("role") == c2["role"] and x.get("round") == gate["round"] \
                        and not x.get("reassessed"):
                    x["reassessed"] = {"words": c2["words"], "why": c2["why"],
                                       "recorded": {"outcome": x.get("outcome"),
                                                    "summary": x.get("summary") or ""},
                                       "outcome_changed": False, "unverifiable": True}
                    x["state"], x["word"] = "warning", UNVERIFIABLE_WORD
        for m in view.get("milestones") or ():
            if m.get("id") == "checks" and m.get("state") == "passed":
                m["state"] = "failed"
                m["detail"] = "; ".join(c2["words"] for c2 in gate["changed"])
                m["reassessed"] = True
    for x in ((view.get("execution") or {}).get("executions") or ()):
        sp = x.get("specialist")
        role = getattr(x.get("role"), "value", x.get("role"))
        n = next((c for c in got["checks"] if c["round"] == x.get("round")
                  and c["role"] == role), None) if sp else None
        if n is not None:
            from harness.ui.execution import specialist_state

            sp["outcome"], sp["summary"] = n["outcome"], n["summary"][:400]
            sp["state"], sp["word"] = specialist_state(n["outcome"], bool(n["blocking"]),
                                                       str(sp.get("authority") or ""))
            sp["reassessed"] = n["words"]
            if x.get("outcome") == "passed":
                x["outcome"] = n["outcome"]
    if got["outcome"] is not None:
        (view.setdefault("outcome", {}))["reassessed"] = got["outcome"]
    view["reassessed"] = {"words": got["words"], "outcome": got["outcome"],
                          "short": (got["outcome"] or {}).get("short", ""),
                          "gate": [c["words"] for c in (gate or {}).get("changed") or ()],
                          "checks": len(got["checks"])}
    return view


# Returns a card's short mark: "Re-assessed: <outcome>" or "Re-assessed: still <outcome>".
def _short(n: Mapping) -> str:
    from harness.record import reassess

    return (f"{MARK}: {reassess.word(n['outcome'])}" if n.get("outcome_changed")
            else f"{MARK}: still {reassess.word(n['outcome'])}")


# Marks the re-assessed check cards, the gate, the approval, the loop's final state and
# the run in a run_graph.build graph, and adds the mark to each marked card's line.
# Returns: the same graph, changed in place; unchanged when reassess finds nothing.
def apply_graph(graph: dict, run_dir: Path) -> dict:
    from harness.record import reassess
    from harness.ui.execution import specialist_state

    got = reassess.of_run(run_dir)
    if not got["checks"] and not got["gate"]:
        return graph
    for n in graph.get("nodes") or ():
        role = str(n.get("role") or "")
        mine = [c for c in got["checks"] if c["role"] == role]
        if mine and n.get("kind") == "agent":
            c = next((c for c in mine if c["round"] == n.get("round")), mine[-1])
            n["reassessed"] = c["words"]
            n["result"] = f"{_short(c)}: {c['summary'][:240]}"
            if c.get("outcome_changed"):
                n["state"] = specialist_state(c["outcome"], bool(c["blocking"]), "")[0]
            _claim_now(n, c)
            for rnd, v in (n.get("rounds_view") or {}).items():
                hit = next((c2 for c2 in mine if str(c2["round"]) == str(rnd)), None)
                if hit is not None and isinstance(v, dict):
                    v["reassessed"] = hit["words"]
                    if hit.get("outcome_changed"):
                        v["state"] = specialist_state(hit["outcome"], bool(hit["blocking"]), "")[0]
                    _claim_now(v, hit)
    gate = got["gate"]
    if gate is not None:
        said = "; ".join(c["words"] for c in gate["changed"])
        bad = any(c["outcome"] == "failed" for c in gate["changed"])
        unknown = all(c["outcome"] == "unverifiable" for c in gate["changed"])
        for n in graph.get("nodes") or ():
            nid = str(n.get("id") or "")
            if n.get("step") == "gate" or nid == "step:gate":
                n["reassessed"] = said
                n["result"] = f"{MARK}: " + ("failed" if bad else "cannot be established" if unknown
                                             else "could not complete")
                n["state"] = "failed" if bad else "warning"
                n["claim"] = {**(n.get("claim") or {}), "gate": "failed" if bad else "incomplete",
                              "reassessed": True}
                for rnd, v in (n.get("rounds_view") or {}).items():
                    if str(rnd) == str(gate["round"]) and isinstance(v, dict):
                        v["state"], v["reassessed"] = n["state"], said
            elif got["outcome"] is not None and nid == "step:approve":
                n["reassessed"] = got["outcome"]["words"]
                n["result"] = f"{MARK}: not approvable under current rules" + (
                    f" ({n['result']})" if n.get("result") else "")
            elif nid.startswith("state:") and nid.endswith(":final") and n.get("line") == "This run":
                # The loop's final verification, which read the gate as passed.
                n["reassessed"] = said
                n["result"] = f"{MARK}: its final checks no longer pass" + (
                    f" ({n['result']})" if n.get("result") else "")
                n["state"] = "failed" if bad else "warning"
    for n in graph.get("nodes") or ():
        if n.get("reassessed") and MARK not in str(n.get("line") or ""):
            n["line"] = f"{n['line']} · {MARK}" if n.get("line") else MARK
    run = graph.get("run")
    if isinstance(run, dict) and got["words"]:
        run["reassessed"] = got["words"]
    return graph


# Sets a card's structured check claim (run_graph's "claim") to the re-assessed status
# when the claim is for the same round as check c.
# Side effects: Changes n's claim in place.
def _claim_now(n: dict, c: Mapping) -> None:
    cl = n.get("claim")
    if isinstance(cl, dict) and cl.get("kind") == "check" and cl.get("round") == c.get("round"):
        cl.update(status=c["outcome"], reassessed=True)


# Lists each place the view or graph still shows a re-assessed result as recorded,
# without the changed assessment (harness.record.truthful reports them).
# Returns: one line per disagreement; [] when view and graph agree with reassess.
def claims(run_dir: Path, view: Mapping, graph: Mapping) -> list[str]:
    from harness.record import reassess

    got = reassess.of_run(run_dir)
    out: list[str] = []
    rows = _row_ts(run_dir, None)
    shown = {_key(x): x for x in view.get("specialists") or ()}
    for c in got["checks"]:
        x = shown.get(_key(rows[c["row"]])) if c["row"] < len(rows) else None
        where = f"specialist {c['label']} (round {c['round']})"
        if x is None:
            out.append(f"{where}: re-assessed {c['outcome']}; the page shows no such result")
            continue
        if not x.get("reassessed"):
            out.append(f"{where}: shown as recorded ({c['recorded']['outcome']}); the current rules "
                       f"read it {c['outcome']} and the page does not say so")
        elif x.get("outcome") != c["outcome"]:
            out.append(f"{where}: shown {x.get('outcome')}; re-assessed {c['outcome']}")
        if c.get("outcome_changed"):
            for n in graph.get("nodes") or ():
                if n.get("kind") == "agent" and n.get("role") == c["role"] and \
                        n.get("round") == c["round"] and (n.get("state") == "completed"
                                                          or not n.get("reassessed")):
                    out.append(f"graph {n.get('id')}: shown {n.get('state')} "
                               f"({str(n.get('result') or '')[:60]!r}) without the re-assessment")
    gate = got["gate"]
    if gate is not None:
        el = view.get("eligibility") or {}
        if el.get("state") == "eligible" or (view.get("phase") or {}).get("action") == "approve":
            out.append("approval: offered; under the current rules the final checks did not pass: "
                       + "; ".join(c["check"] for c in gate["changed"]))
        for c in view.get("candidates") or ():
            g = c.get("gate") or {}
            if c.get("round") == gate["round"] and any(
                    isinstance(f, Mapping) and f.get("check") in {x["check"] for x in gate["changed"]}
                    and f.get("passed") for f in g.get("findings") or ()):
                out.append(f"final checks (round {gate['round']}): a re-assessed check is shown passed")
        for n in graph.get("nodes") or ():
            if n.get("id") == "step:gate" and (n.get("result") == "Passed" or not n.get("reassessed")):
                out.append(f"graph step:gate: shown {n.get('result')!r} without the re-assessment")
            if n.get("id") == "step:approve" and got["outcome"] is not None and (
                    n.get("result") in ("Approved", "Waiting for your approval")
                    or not n.get("reassessed")):
                out.append(f"graph step:approve: shown {n.get('result')!r}; not approvable under "
                           "the current rules")
    if got["words"] and not (view.get("reassessed") or {}).get("words"):
        out.append("header: the run's re-assessment is not shown")
    return out


__all__ = ("MARK", "UNVERIFIABLE_WORD", "apply_graph", "apply_view", "claims")
