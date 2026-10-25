# harness/record/calls.py
# Purpose: Finds the calls a run dispatched and never charged, and what each is counted at.
# Used by: harness.cli, harness.ui.reader.
# A call (one role's conversation) is on the record from `call_dispatched`, written
# before its first request, until `call_charged`. A run killed in between leaves the
# call unresolved: the run's own accounting does not say what the provider charged.
# The egress proxy writes each request to requests.jsonl before forwarding it (with
# the worst case it reserved) and each answer to proxy.jsonl (token counts and
# calculated cost). An unresolved call is counted from that evidence; without any
# proxy record it is counted at its hold. Deterministic: reads run files only and
# imports nothing that calls a model.

from __future__ import annotations

from pathlib import Path

from harness.record.jsonl import read_jsonl

REQUESTS = "requests.jsonl"


# Reads a JSONL file's records.
# Returns: The records, or [] when the file is missing, unreadable or not valid JSONL.
def _read(path: Path) -> list[dict]:
    try:
        return read_jsonl(path)
    except (OSError, ValueError):
        return []


# Lists the calls this run dispatched (`call_dispatched`) and never charged (`call_charged`).
# Inputs: run_dir is the run directory holding audit.jsonl, requests.jsonl and proxy.jsonl.
# Returns: One dict per open call: call_id, stage, role, model, builder_id, round,
#   hold_usd, counted_usd, basis (the evidence, as text), requests, answered and
#   estimated. Counting rule: with no requests.jsonl, the call's hold; with
#   requests.jsonl but no request for the call, 0.0; otherwise each answered request
#   at its calculated_usd, an answer without usage at its reserved_usd, and an
#   unanswered request at its bound_usd (estimate_usd for records without one).
#   Refused requests are not counted. Returns [] when no call is open.
# Side effects: None. Unreadable files count as empty.
def unresolved(run_dir: Path) -> list[dict]:
    run_dir = Path(run_dir)
    audit = _read(run_dir / "audit.jsonl")
    dispatched = {e["call_id"]: e for e in audit
                  if e.get("event") == "call_dispatched" and e.get("call_id")}
    charged = {e.get("call_id") for e in audit if e.get("event") == "call_charged"}
    open_calls = {c: d for c, d in dispatched.items() if c not in charged}
    if not open_calls:
        return []
    metered = (run_dir / REQUESTS).exists()
    sent: dict[str, list[dict]] = {}
    for r in _read(run_dir / REQUESTS):
        if r.get("call_id") in open_calls and not r.get("refused"):
            sent.setdefault(r["call_id"], []).append(r)
    answered: dict[str, dict] = {}
    for r in _read(run_dir / "proxy.jsonl"):
        if r.get("call_id") in open_calls and r.get("request_id"):
            answered[r["request_id"]] = r
    out = []
    for cid, d in open_calls.items():
        hold = float(d.get("hold_usd") or 0.0)
        rows = sent.get(cid, [])
        done = [answered[r["request_id"]] for r in rows if r.get("request_id") in answered]
        missing = [r for r in rows if r.get("request_id") not in answered]
        unknown: list[dict] = []
        if not metered:
            amount, basis = hold, "its hold: no proxy record of its requests"
        elif not rows:
            amount, basis = 0.0, "the proxy recorded no request for it"
        else:
            # An answer whose usage is unknown counts at its reservation, as
            # an unanswered request does (harness.runtime.proxy.NOT_PROCESSED).
            unknown = [r for r in done if r.get("usage_unknown")]
            amount = (sum(float(r.get("calculated_usd") or 0.0) for r in done
                          if not r.get("usage_unknown"))
                      + sum(float(r.get("reserved_usd") or 0.0) for r in unknown)
                      + sum(float(r.get("bound_usd") if r.get("bound_usd") is not None
                                  else r.get("estimate_usd") or 0.0) for r in missing))
            basis = (f"the proxy's record of its {len(rows)} request(s)"
                     + (f", {len(missing)} without an answer at its reservation" if missing else "")
                     + (f", {len(unknown)} answered without usage at its reservation"
                        if unknown else ""))
        out.append({"call_id": cid, "stage": d.get("stage"), "role": d.get("role"),
                    "model": d.get("model"), "builder_id": d.get("builder_id"),
                    "round": d.get("round"), "hold_usd": hold,
                    "counted_usd": round(amount, 6), "basis": basis,
                    "requests": len(rows), "answered": len(done),
                    "estimated": bool(missing) or bool(unknown) or not metered})
    return out
