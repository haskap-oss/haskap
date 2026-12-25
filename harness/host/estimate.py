# harness/host/estimate.py
# Purpose: Cost estimates before a host run starts, inferred from real usage: how many model
#   requests (and, on a connection billed per token, how many dollars) each step usually
#   takes, from the person's own past runs of the same entry, entry point and model (else
#   model family), else from what Haskap's own tests measured (the manifest's ``usage``),
#   with Haskap's own requests added (the commands' safety model is part of each step's
#   count; the review of a result by another model family is its own line; the quote and
#   file checks need no model). Also the actual usage of a finished run, for "estimated
#   against actual" on its page.
# Used by: harness.ui.run_help (the start forms and the run page), harness.host.cli
#   (`harness host estimate`, and the line `harness host run` prints), tests/host.
#
# A past run is read from its folder: its adapter_started events (which step ran which entry
#   point on which model, and its grant), and proxy.jsonl (every request, by the grant and the
#   admitted call it was made on: an entry's own requests and its safety checks share its
#   call). Only steps that completed count. A review's requests are those of the calls the
#   check node admitted (call ids "review-<node>-…"). Nothing here calls a model or the
#   network; folders are read only.

from __future__ import annotations

import json
import statistics
from pathlib import Path

# The newest past runs read for an estimate, and each one's cache.
MAX_RUNS = 300
_CACHE: dict[str, tuple[tuple, dict]] = {}
# What a result's review usually takes when no past review is known (Haskap's live checks:
# one request each, 2026-11-14).
REVIEW_FROM_TESTS = (1, 2)


# Returns: The lines of record ``path`` as data, from byte ``start`` on.
def _jsonl(path: Path, start: int = 0) -> list[dict]:
    out = []
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    out.append(r)
    except OSError:
        return []
    return out


# Returns: {record: how much of it, in bytes, run folder ``folder`` took over from the run it went back in
#   (harness.host.go_back)}: work of that run, which counts it itself; {} for any other run.
def carried(folder: Path) -> dict[str, int]:
    try:
        doc = json.loads((Path(folder) / "host" / "run.json").read_text(encoding="utf-8"))
        return {str(k): int(v) for k, v in doc["went_back"]["records"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


# Returns: Whether a proxy row is a request Haskap sent: answered, or failed upstream (one
#   the proxy refused before sending is not).
def _sent(status) -> bool:
    return status == 200 or (isinstance(status, int) and not isinstance(status, bool)
                             and status >= 500)


# Returns: What run folder ``folder`` used: {"steps": [{"node", "entry", "entry_point",
#   "model", "requests", "usd" (None when no request had a price), "review": bool (a code
#   change's reviewing turn)}], "reviews": [{"node", "requests"}], "explanations" (requests of
#   Explain this), "requests", "usd"}. ``own``: only what it did itself, not what it took over from the
#   run it went back in (carried). Cached by its records' sizes and times.
def usage_of(folder: Path, own: bool = False) -> dict:
    folder = Path(folder)
    before = carried(folder) if own else {}
    key = [own and bool(before)]
    for name in ("audit.jsonl", "proxy.jsonl"):
        try:
            st = (folder / name).stat()
            key.append((st.st_size, st.st_mtime_ns))
        except OSError:
            key.append(None)
    name = f"{folder}{' (own)' if key[0] else ''}"
    hit = _CACHE.get(name)
    if hit is not None and hit[0] == tuple(key):
        return hit[1]
    audit = _jsonl(folder / "audit.jsonl", before.get("audit.jsonl", 0))
    rows = [r for r in _jsonl(folder / "proxy.jsonl", before.get("proxy.jsonl", 0)) if _sent(r.get("status"))]
    by_grant = {str(r.get("grant_id") or ""): str(r.get("call_id") or "") for r in rows}
    by_call: dict[str, list[dict]] = {}
    for r in rows:
        by_call.setdefault(str(r.get("call_id") or ""), []).append(r)
    from harness.host import workflow as hw

    try:
        wf = json.loads((folder / "host" / "workflow.json").read_text(encoding="utf-8"))
        nodes = {str(n.get("id")) for n in wf.get("nodes") or () if isinstance(n, dict)} | set(hw.attempts(wf))
    except (OSError, ValueError, AttributeError):
        nodes = set()
    finished = {(str(e.get("state") or ""), str(e.get("entry_id") or ""))
                for e in audit if e.get("event") == "adapter_finished"
                and e.get("status") == "completed"}
    steps = []
    for e in audit:
        if e.get("event") != "adapter_started":
            continue
        node, entry = str(e.get("state") or ""), str(e.get("entry_id") or "")
        if (node, entry) not in finished:
            continue
        call = by_grant.get(str(e.get("grant_id") or ""), "")
        mine = by_call.get(call, []) if call else []
        steps.append({"node": node, "entry": entry, "entry_point": str(e.get("entry_point") or ""),
                      "model": str(e.get("model") or ""), "requests": len(mine),
                      "usd": _usd(mine), "review": bool(nodes) and node not in nodes})
    reviews: dict[str, int] = {}
    for call, mine in by_call.items():
        if call.startswith("review-"):
            node = call[len("review-"):].rsplit("-", 1)[0]
            reviews[node] = reviews.get(node, 0) + len(mine)
    explained = sum(len(m) for c, m in by_call.items() if c.startswith("explain-"))
    out = {"steps": steps, "reviews": [{"node": n, "requests": k} for n, k in reviews.items()],
           "explanations": explained, "requests": len(rows), "usd": _usd(rows)}
    _CACHE[name] = (tuple(key), out)
    return out


def _usd(rows: list[dict]) -> float | None:
    priced = [float(r["calculated_usd"]) for r in rows
              if isinstance(r.get("calculated_usd"), int | float)]
    return round(sum(priced), 6) if priced else None


# Returns: The run folders under ``roots`` (host runs), newest first, at most MAX_RUNS, leaving
#   out ``skip`` (the run being estimated).
def past_runs(roots, skip: str = "") -> list[Path]:
    found = []
    for root in roots or ():
        try:
            for d in Path(root).iterdir():
                if d.is_dir() and not d.is_symlink() and d.name != skip \
                        and (d / "proxy.jsonl").is_file():
                    found.append(d)
        except OSError:
            continue
    found.sort(key=lambda d: (d / "proxy.jsonl").stat().st_mtime, reverse=True)
    return found[:MAX_RUNS]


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

    if m is not None and m.models is not None and not calls_model(m, entry_point):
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
    from harness.host import workflow as hw

    runs = [usage_of(d, own=True) for d in past_runs(roots, skip)] if basis == "runs" else []
    nodes = [n for n in (data or {}).get("nodes") or () if isinstance(n, dict)]
    steps, checks = [], []
    code_nodes, check_nodes = set(), set()
    for n in nodes:
        kind = n.get("type")
        if kind not in ("entry", "agent", "extracted"):
            continue
        s = None
        for x in hw.doers(n):
            entry = str(x.get("entry") or x.get("agent") or "") if x.get("type") != "agent" \
                else str(x.get("agent") or "claude-code")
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
