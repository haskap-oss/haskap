# harness/host/estimate.py
# Purpose: Cost estimates before a host run starts, inferred from real usage: how many model
#   requests (and, on a connection billed per token, how many dollars) each step usually
#   takes, from the person's own past runs of the same entry, entry point and model (else
#   model family), else from what Haskap's own tests measured (the manifest's ``usage``),
#   with Haskap's own requests added (the commands' safety model is part of each step's
#   count; the review of a result by another model family is its own line; the quote and
#   file checks need no model). Also the actual usage of a finished run, for "estimated
#   against actual" on its page.
# Used by: harness.ui.run_help (the start forms and the run page), harness.ui.step_details, harness.host.cli
#   (`harness host estimate`, and the line `harness host run` prints), tests/host.
#
# A past run is read from its folder: its adapter_started events (which step ran which entry
#   point on which model, and its grant), and proxy.jsonl (every request, by the grant and the
#   admitted call it was made on: an entry's own requests and its safety checks share its
#   call). Only steps that completed count. A review's requests are those of the calls the
#   check node admitted (call ids "review-<node>-…"). Nothing here calls a model or the
#   network; folders are read only, in Rust, which holds what each used while its records stay as they are
#   (harness/platform/shared/native/src/host/estimate.rs).

from __future__ import annotations

import statistics
from pathlib import Path

from harness.host import workflow as hw
from harness.platform import native

_native = native.part("estimate")
# The newest past runs read for an estimate.
MAX_RUNS = 300
# What a result's review usually takes when no past review is known (Haskap's live checks:
# one request each, 2026-11-14).
REVIEW_FROM_TESTS = (1, 2)


# Returns: The lines of record ``path`` as data, from byte ``start`` on; ``events``: only those of these events.
def _jsonl(path: Path, start: int = 0, events=()) -> list[dict]:
    return _native.lines(path, start, list(events))


# Returns: {record: how much of it, in bytes, run folder ``folder`` took over from the run it went back in
#   (harness.host.go_back)}: work of that run, which counts it itself; {} for any other run.
def carried(folder: Path) -> dict[str, int]:
    return _native.carried(folder)


# Returns: The dollars of those of proxy rows ``rows`` that are a request Haskap sent: answered, or failed
#   upstream (one the proxy refused before sending is not); None when none had a price.
def spent(rows: list[dict]) -> float | None:
    return _native.spent(rows)


# Returns: {name: {"requests", "usd" (None when no request had a price)}} for each of ``grants`` ({name: the grants its
#   entry runs were given}): the requests run ``folder`` sent on the calls of those grants.
def spent_on(folder: Path, grants: dict[str, list[str]]) -> dict[str, dict]:
    used = _native.spent_on(folder / "proxy.jsonl", list(grants.values()))
    return {name: {"requests": n, "usd": usd} for name, (n, usd) in zip(grants, used, strict=True)}


# Returns: What run folder ``folder`` used: {"steps": [{"node", "entry", "entry_point",
#   "model", "requests", "usd" (None when no request had a price), "review": bool (a code
#   change's reviewing turn)}], "reviews": [{"node", "requests"}], "explanations" (requests of
#   Explain this), "requests", "usd"}. ``own``: only what it did itself, not what it took over from the
#   run it went back in (carried).
def usage_of(folder: Path, own: bool = False) -> dict:
    return _native.usage(folder, own, hw.TRIES)


# Returns: The run folders under ``roots`` (host runs), newest first, at most MAX_RUNS, leaving
#   out ``skip`` (the run being estimated).
def past_runs(roots, skip: str = "") -> list[Path]:
    return _native.past(list(roots or ()), skip, MAX_RUNS)


# Returns: (fewest, median, most) of ``values``: the 10th and 90th percentiles from ten
#   values on, the least and most below that.
def spread(values: list[float]) -> tuple[float, float, float]:
    v = sorted(values)
    if len(v) >= 10:
        q = statistics.quantiles(v, n=10)
        return q[0], statistics.median(v), q[-1]
    return v[0], statistics.median(v), v[-1]


def _family(model: str) -> str:
    from harness.review.families import model_family

    return model_family(model)


# Returns: What the connection of ``model`` bills: "plan" (a subscription plan: no price per
#   request), "api" (per token), or "" when it cannot be told.
def billing_of(model: str) -> str:
    try:
        from harness.catalog import capabilities

        b = capabilities.billing_of(model.split("/", 1)[0])
    except Exception:  # noqa: BLE001 - an unknown connection: no billing said
        return ""
    return "plan" if b == capabilities.SUBSCRIPTION else "api" if b else ""


# Estimates one step: ``entry``'s ``entry_point`` on ``model``.
# Inputs: runs, the past runs' usage (usage_of each); basis, "runs" (your runs first) or
#   "tests" (Haskap's tests only).
# Returns: {"entry", "entry_point", "model", "calls_model", "requests" ({"low", "median",
#   "high"} or None when unknown), "usd" (the same for dollars, or None), "basis" ("your
#   runs", "your runs on other <family> models", "your runs on other models", "Haskap's
#   tests", "calls no model", "unknown"), "runs" (how many runs it is based on), "measured"
#   (for Haskap's tests: when and how)}.
def step(entry: str, entry_point: str, model: str, runs: list[dict],
         basis: str = "runs") -> dict:
    from harness.entries import registry

    out = {"entry": entry, "entry_point": entry_point, "model": model, "calls_model": True,
           "requests": None, "usd": None, "basis": "unknown", "runs": 0, "measured": ""}
    try:
        e = registry.get(entry)
    except ValueError:
        e = None
    m = e.manifest if e is not None else None
    from harness.entries.manifest import calls_model

    if m is not None and not calls_model(m, entry_point):
        return {**out, "calls_model": False, "requests": {"low": 0, "median": 0, "high": 0},
                "basis": "calls no model"}
    if basis == "runs":
        mine = [s for r in runs for s in r["steps"] if not s["review"]
                and s["entry"] == entry and s["entry_point"] == entry_point]
        fam = _family(model)
        for label, pick in (("your runs", [s for s in mine if s["model"] == model]),
                            (f"your runs on other {fam} models",
                             [s for s in mine if _family(s["model"]) == fam]),
                            ("your runs on other models", mine)):
            if pick:
                lo, mid, hi = spread([s["requests"] for s in pick])
                usd = [s["usd"] for s in pick if s["usd"] is not None]
                return {**out, "requests": _r(lo, mid, hi), "basis": label, "runs": len(pick),
                        "usd": (_r(*spread(usd), digits=4) if usd and label == "your runs"
                                else None)}
    if m is not None:
        fam = _family(model)
        tests = [u for u in m.usage if u.entry_point == entry_point]
        exact = [u for u in tests if u.model == model] or [
            u for u in tests if _family(u.model) == fam] or tests
        if exact:
            lo = min(u.requests[0] for u in exact)
            hi = max(u.requests[1] for u in exact)
            mid = statistics.median([sum(u.requests) / 2 for u in exact])
            return {**out, "requests": _r(lo, mid, hi), "basis": "Haskap's tests",
                    "runs": sum(u.runs for u in exact),
                    "measured": "; ".join(f"{u.model}: {u.measured}" for u in exact)}
    return out


# Returns: The estimate of a step two agents try at the same time: what ``a`` and ``b`` take together.
def _both(a: dict, b: dict) -> dict:
    def added(k: str, digits: int):
        return None if a[k] is None or b[k] is None else _r(
            *(a[k][x] + b[k][x] for x in ("low", "median", "high")), digits=digits)

    return {**a, "requests": added("requests", 0), "usd": added("usd", 4),
            "calls_model": a["calls_model"] or b["calls_model"], "runs": min(a["runs"], b["runs"])}


def _r(lo, mid, hi, digits: int = 0) -> dict:
    if digits:
        return {"low": round(lo, digits), "median": round(mid, digits), "high": round(hi, digits)}
    return {"low": round(lo), "median": round(mid), "high": round(hi)}


# Estimates the review by another model family of one check of results that are not a code
#   change: from your past reviews (basis runs), else Haskap's tests (REVIEW_FROM_TESTS).
def review(runs: list[dict], basis: str = "runs") -> dict:
    past = [v["requests"] for r in runs for v in r["reviews"]] if basis == "runs" else []
    if past:
        return {"requests": _r(*spread(past)), "basis": "your runs", "runs": len(past)}
    lo, hi = REVIEW_FROM_TESTS
    return {"requests": _r(lo, (lo + hi) / 2, hi), "basis": "Haskap's tests", "runs": 2}


# Estimates a code change's reviewing turn (a host agent's turn on another family's model):
#   from your past reviewing turns, else unknown.
def code_review(runs: list[dict], basis: str = "runs") -> dict:
    past = [s["requests"] for r in runs for s in r["steps"] if s["review"]] \
        if basis == "runs" else []
    if past:
        return {"requests": _r(*spread(past)), "basis": "your runs", "runs": len(past)}
    return {"requests": None, "basis": "unknown", "runs": 0}


# Estimates a host workflow (its data, haskap-host/1) run on ``model``: each entry, agent and
#   extracted node once (asking for changes runs steps again), and Haskap's own requests for
#   each check node (a review of results that are not a code change; a code change's
#   reviewing turn).
# Inputs: roots, where past host runs are kept; basis as step; skip, a run id to leave out.
# Returns: {"steps": [step()…, each with "node" and "label"], "checks": [{"node", "what",
#   "requests", "basis", "runs"}], "total": {"requests", "usd", "unknown" (steps with no
#   measure), "billing": "plan" | "api" | "mixed" | ""}, "words" (one or two sentences),
#   "basis"}.
def workflow(data: dict, model: str, *, roots=(), basis: str = "runs", skip: str = "",
             second_model: str = "") -> dict:
    nodes = [n for n in (data or {}).get("nodes") or () if isinstance(n, dict)]
    # (What each past run did itself, of the entries it runs: as one run's.)
    entries = {_entry_of(x) for n in nodes if n.get("type") in ("entry", "agent", "extracted") for x in hw.doers(n)}
    runs = [_native.past_usage(list(roots or ()), skip, MAX_RUNS, entries, hw.TRIES)] if basis == "runs" else []
    steps, checks = [], []
    code_nodes, check_nodes = set(), set()
    for n in nodes:
        kind = n.get("type")
        if kind not in ("entry", "agent", "extracted"):
            continue
        s = None
        for x in hw.doers(n):
            entry = _entry_of(x)
            point = str(x.get("entry_point") or "")
            if x.get("type") == "extracted" or not point:
                point = _point_of(entry, x)
            one = step(entry, point, str(x.get("model") or model), runs, basis)
            s = one if s is None else _both(s, one)
        if n.get("race") is not None:
            # (By how it works, not measured: none when the checks tell them apart, else one, or its second try.)
            checks.append({"node": str(n.get("id")), "what": "the comparison of the two attempts at a step",
                           "requests": _r(0, 1, 2), "basis": "how it works", "runs": 0})
        s.update(node=str(n.get("id") or ""), label=str(n.get("label") or ""))
        steps.append(s)
        if _makes_code(entry, point) and n.get("workspace") != "own":
            code_nodes.add(s["node"])
        if n.get("check") is not None:
            # An entry run as a check is a check, never a result to review.
            check_nodes.add(s["node"])
    for n in nodes:
        if n.get("type") != "check":
            continue
        of = [str(x) for x in n.get("of") or ()]
        if any(x in code_nodes for x in of):
            c = code_review(runs, basis)
            checks.append({"node": str(n.get("id")), "what": "a reviewing turn of the change "
                           "by another model family", **c})
        others = [x for x in of if x not in code_nodes and x not in check_nodes]
        if others:
            c = review(runs, basis)
            checks.append({"node": str(n.get("id")), "what": "a review of the result by "
                           "another model family", **c})
    known = [s for s in steps if s["requests"] is not None] + [
        c for c in checks if c["requests"] is not None]
    unknown = [s["node"] for s in steps if s["requests"] is None] + [
        c["node"] for c in checks if c["requests"] is None]
    total = {k: sum(x["requests"][k] for x in known) for k in ("low", "median", "high")}
    usd_rows = [s["usd"] for s in steps if s["usd"] is not None]
    usd = ({k: round(sum(u[k] for u in usd_rows), 4) for k in ("low", "median", "high")}
           if usd_rows else None)
    bills = {billing_of(s["model"]) for s in steps if s["calls_model"]}
    billing = "" if not bills else bills.pop() if len(bills) == 1 else "mixed"
    out = {"steps": steps, "checks": checks,
           "total": {"requests": total, "usd": usd, "unknown": unknown, "billing": billing},
           "basis": basis}
    out["words"] = words(out, model)
    out["plan_window"] = plan_window(model) if billing == "plan" else ""
    return out


# Returns: The entry that node ``n`` runs.
def _entry_of(n: dict) -> str:
    if n.get("type") == "agent":
        return str(n.get("agent") or "claude-code")
    return str(n.get("entry") or n.get("agent") or "")


def _point_of(entry: str, n: dict) -> str:
    if n.get("type") == "extracted":
        try:
            from harness.host import extracted as hx

            return hx.find(entry, str(n.get("agent") or "")).entry_point
        except (ValueError, OSError):
            return ""
    try:
        from harness.entries import registry

        e = registry.get(entry)
    except ValueError:
        return ""
    return e.manifest.entry_points[0].id if e is not None and e.manifest.entry_points else ""


def _makes_code(entry: str, point: str) -> bool:
    try:
        from harness.entries import registry

        e = registry.get(entry)
    except ValueError:
        return False
    p = next((x for x in e.manifest.entry_points if x.id == point), None) if e else None
    return p is not None and any(o.kind in ("files", "candidate") for o in p.outputs)


def _range_words(r: dict, unit: str) -> str:
    if r["low"] == r["high"]:
        return f"{r['median']} {unit}{'' if r['median'] == 1 else 's'}"
    return f"{r['low']}–{r['high']} {unit}s"


# Returns: The estimate in one or two plain sentences, as the start forms show it: the
#   steps' requests (and dollars, billed per token), then Haskap's own, then what is not
#   counted.
def words(est: dict, model: str) -> str:
    steps, total = est["steps"], est["total"]
    calling = [s for s in steps if s["calls_model"]]
    known = [s for s in calling if s["requests"] is not None]
    extra = [c for c in est["checks"] if c["requests"] is not None]
    own = "; ".join(f"{_range_words(c['requests'], 'request')} for {c['what']}"
                    for c in extra)
    tail = (" The quote and file checks need no model." if est["checks"] else "") + (
        " Not counted, with no measure yet: " + ", ".join(total["unknown"]) + "."
        if total["unknown"] else "")
    if not calling:
        return ("It calls no model" + (f"; Haskap's own: {own}." if own else ".") + tail)
    if not known:
        return ("No estimate yet: you have no runs of it, and Haskap's tests have not "
                "measured it." + (f" Haskap's own: {own}." if own else ""))
    part = {k: sum(s["requests"][k] for s in known) for k in ("low", "median", "high")}
    runs = sum(s["runs"] for s in known)
    bases = ", ".join(sorted({s["basis"] for s in known}))
    on = sorted({s["model"].split("/", 1)[-1] for s in known})
    text = (f"Usually {_range_words(part, 'request')} on {', '.join(on)}"
            + (f", about ${total['usd']['low']:.2f}–${total['usd']['high']:.2f}"
               if total["usd"] and total["billing"] == "api" else "")
            + f" (median {part['median']}, from {runs} run{'s' if runs != 1 else ''}: {bases})")
    text += (f", plus Haskap's own: {own}." if own else ".")
    if total["billing"] == "plan":
        text += " Plans have no price per request."
    return text + tail


# Returns: What the plan of ``model``'s connection last reported of its usage windows, as a
#   sentence ("" when it reported none, or the reading is stale).
def plan_window(model: str) -> str:
    try:
        from harness.providers import usage_windows

        rep = usage_windows.reported(model.split("/", 1)[0])
    except Exception:  # noqa: BLE001 - nothing known: nothing said
        return ""
    if rep.get("source") != "provider" or rep.get("stale"):
        return ""
    parts = [f"{w.get('name')} {round(float(w['used_percent']))}% used"
             for w in rep.get("windows") or ()
             if isinstance(w.get("used_percent"), int | float)]
    return (f"{rep.get('by')} last reported: " + ", ".join(parts) + ".") if parts else ""


# Returns: A finished (or running) run's actual usage against its estimate: {"requests",
#   "usd", "haskap" (its reviews' and explanations' requests), "steps": [{"node", "entry", "requests", "usd"}]}.
def actual(folder: Path) -> dict:
    u = usage_of(folder)
    own = sum(v["requests"] for v in u["reviews"]) + sum(
        s["requests"] for s in u["steps"] if s["review"]) + u.get("explanations", 0)
    return {"requests": u["requests"], "usd": u["usd"], "haskap": own,
            "steps": [{k: s[k] for k in ("node", "entry", "requests", "usd")}
                      for s in u["steps"] if not s["review"]]}
