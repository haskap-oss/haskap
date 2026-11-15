# harness/ui/approval_mode.py
# Purpose: Applies the owner's approval mode (Settings, Approval) to a run once its checks have
#   finished, records what it decided in the run's audit log, and says it for the run page.
# Used by: harness.ui.server (the run page's /live read, and the run-control scan when a run
#   this window started ends).
#
# The decision itself is harness.runtime.approval_settings.decide: ask every time (the
# default), approve when every one of Haskap's checks passed, or full auto; risk tier R3
# always asks. The mode is the one in force when the run's checks finished (its outcome's
# time), never one chosen later. A run is decided once: under an automatic mode the decision
# is recorded as approval_mode_applied (harness.record.events.ApprovalModeApplied) and read
# back from there; under Ask every time nothing is recorded, as before modes existed, and the
# run simply waits for the person.
# Approving for the person goes through exactly the path the Approve button takes
# (UIState.git_approve_local: harness.github.stages.approve_local), so every refusal that path
# makes (a failed acceptance criterion, a changed candidate, a decision already made) still
# holds: such a run is left for the person, with Haskap's reason. A project with a GitHub
# origin is never published automatically: publishing stays the person's.
# This module writes no file itself: the audit line is appended by
# harness.runtime.run_control.append_event, the approval by harness.github.stages. A run's
# risk tier is harness.entries.tiers' (moved there for the host's approvals; re-exported here).

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path

from harness.entries.tiers import _TIERS, risk_of, risk_tier  # noqa: F401 - re-exported

# One settle at a time in this process; decisions already recorded, by run id.
_LOCK = threading.Lock()
_SETTLED: dict[str, dict] = {}
# Runs not finished yet, by id: their audit log's (size, modification time) when last read, so
# the run page's frequent reads do not read a long log again until it changes.
_UNFINISHED: dict[str, tuple[int, int]] = {}


# Returns: The run's audit records as dicts ([] when unreadable).
def _raw(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return [r for r in read_jsonl(Path(run_dir) / "audit.jsonl") if isinstance(r, dict)]
    except (OSError, ValueError):
        return []


# Returns: The page's words for a recorded approval_mode_applied record.
def _view_of(rec: dict) -> dict:
    from harness.runtime import approval_settings

    mode = rec.get("mode") if rec.get("mode") in approval_settings.MODES else "ask"
    return {"state": rec.get("decision") or "asked", "mode": mode,
            "mode_name": approval_settings.MODES[mode][0],
            "risk_tier": rec.get("risk_tier") or "R0",
            "checks_passed": bool(rec.get("checks_passed")),
            "why": str(rec.get("reason") or ""), "at": str(rec.get("ts") or ""),
            "recorded": True}


# Returns: (whether every one of Haskap's checks on candidate c passed, why not in words). The
#   gate passed (c is the gated candidate), no acceptance criterion failed or was left
#   unverified, and every catalog entry that ran finished with no problem in its outputs.
def checks_of(c, raw: list[dict]) -> tuple[bool, str]:
    from harness.github.publish import failed_criteria

    failed = failed_criteria(c)
    if failed:
        return False, f"acceptance criteria failed: {', '.join(failed)}"
    if c.incomplete:
        return False, f"acceptance criteria not verified: {', '.join(c.incomplete)}"
    for r in raw:
        if r.get("event") == "adapter_finished" and (r.get("status") != "completed"
                                                     or r.get("problems")):
            return False, f"{r.get('entry_id')}'s results did not pass their checks"
    return True, ""


# Returns: The time (seconds since the epoch) of the run's last ticket outcome, or None.
def _ended_at(raw: list[dict]) -> float | None:
    outs = [r for r in raw if r.get("event") == "ticket_outcome"]
    if not outs:
        return None
    try:
        return datetime.fromisoformat(str(outs[-1].get("ts"))).timestamp()
    except ValueError:
        return None


# Returns: The page's view of the mode for a run nothing was decided for yet ("none"): the mode
#   in force now and why nothing applies.
def _nothing(why: str) -> dict:
    from harness.runtime import approval_settings

    now = approval_settings.current()["mode"]
    return {"state": "none", "mode": now, "mode_name": approval_settings.MODES[now][0],
            "why": why, "recorded": False}


# Applies the approval mode to run_id once its checks have finished, at most once per run.
# Inputs: state is the UIState (its git_status, git_approve_local, config, tickets_root and
#   github_git are used); run_dir is the run's directory.
# Returns: For the run page: {"state": "approved" | "asked" (decided; recorded unless the mode
#   is Ask every time) | "none"
#   (nothing to decide: not finished, nothing to approve, or the person already decided),
#   "mode", "mode_name", "why", "recorded", and when decided "risk_tier", "checks_passed",
#   "at"}.
# Side effects: For a run waiting for approval and not yet decided: may approve its candidate
#   (stages.approve_local through UIState.git_approve_local) and appends approval_mode_applied
#   to its audit log. Never raises: an error leaves the run to the person and is said.
def settle(state, run_id: str, run_dir: Path) -> dict:
    try:
        with _LOCK:
            if run_id in _SETTLED:
                return _SETTLED[run_id]
            out = _settle(state, run_id, Path(run_dir))
            if out.get("recorded") or out.get("decided"):
                _SETTLED[run_id] = out
            return out
    except Exception as exc:  # noqa: BLE001 - the person still decides; the page says why
        return _nothing(f"Haskap could not apply your approval mode ({type(exc).__name__}), "
                        "so it asks you.")


# settle under its lock.
def _settle(state, run_id: str, run_dir: Path) -> dict:
    from harness.github.publish import Locations, PublishRefused, gated_candidate
    from harness.github.remote import GITHUB_WEB, repo_of
    from harness.record import events
    from harness.record.statuses import PUBLISHABLE
    from harness.runtime import approval_settings, run_control

    waiting = "Applies once the run's checks have finished with a result to approve."
    try:
        st = (run_dir / "audit.jsonl").stat()
        sig = (st.st_size, st.st_mtime_ns)
    except OSError:
        return _nothing(waiting)
    if _UNFINISHED.get(run_id) == sig:
        return _nothing(waiting)
    raw = _raw(run_dir)
    done = [r for r in raw if r.get("event") == "approval_mode_applied"]
    if done:
        return _view_of(done[-1])
    outs = [r for r in raw if r.get("event") == "ticket_outcome"]
    if not outs or outs[-1].get("status") not in PUBLISHABLE:
        if len(_UNFINISHED) > 512:
            _UNFINISHED.clear()
        _UNFINISHED[run_id] = sig
        return _nothing(waiting)
    _UNFINISHED.pop(run_id, None)
    _status, git = state.git_status(run_id, live=False)
    ap = (git or {}).get("approval") or {}
    if ap.get("state") != "awaiting_approval":
        return _nothing("You already decided on this run.")
    if not (ap.get("can") or {}).get("approve"):
        return _nothing("This run cannot be approved now"
                        + (f": {ap['words']}" if ap.get("words") else "."))
    where = Locations.of(state.config, tickets_root=state.tickets_root)
    try:
        c = gated_candidate(run_dir, where)
    except PublishRefused as exc:
        return _nothing(f"Nothing here can be approved: {exc}")
    ended = _ended_at(raw)
    mode = approval_settings.mode_at(ended) if ended is not None else approval_settings.DEFAULT
    risk, _entries = risk_of(raw)
    passed, failing = checks_of(c, raw)
    d = approval_settings.decide(mode, checks_passed=passed, risk=risk)
    if mode == "ask":
        # Ask every time decides nothing for the person: the run waits as it always has, and
        # its audit log is left as it is.
        return {"state": "asked", "mode": mode, "mode_name": approval_settings.MODES[mode][0],
                "risk_tier": risk, "checks_passed": passed, "why": d["why"],
                "recorded": False, "decided": True}
    why = d["why"] if passed or not failing else f"{d['why']} ({failing})"
    decision = "approved" if d["approve"] else "asked"
    if d["approve"]:
        git_base = getattr(state, "github_git", None) or GITHUB_WEB
        if repo_of(c.origin_path, base=git_base):
            decision = "asked"
            why = ("Your approval mode would approve this, but this project publishes to GitHub, "
                   "and Haskap never publishes for you: approve it yourself.")
        else:
            body = {"candidate_id": c.candidate_id, "candidate_commit": c.commit,
                    "candidate_tree": c.tree, "request_id": f"approval-mode-{run_id}"[:128],
                    # Full auto accepts criteria left unverified; a failed one is still refused.
                    "accept_incomplete": ",".join(c.incomplete) if mode == "full_auto" else ""}
            _code, res = state.git_approve_local(run_id, body)
            if not (isinstance(res, dict) and res.get("ok")):
                decision = "asked"
                why = ("Haskap's check did not let it be approved for you: "
                       f"{(res or {}).get('error') or 'no reason given'}. Approve it yourself "
                       "if you still want it.")
    run_control.append_event(run_dir, run_id, events.ApprovalModeApplied(
        mode=mode, decision=decision, risk_tier=risk, checks_passed=passed,
        reason=why[:1000], candidate_commit=c.commit or ""), process_gone=False)
    return {"state": decision, "mode": mode, "mode_name": approval_settings.MODES[mode][0],
            "risk_tier": risk, "checks_passed": passed, "why": why, "recorded": True,
            "at": datetime.now().astimezone().isoformat()}


# Applies settle in a background thread (the run-control scan must not wait for it).
def settle_later(state, run_id: str, run_dir: Path) -> None:
    threading.Thread(target=settle, args=(state, run_id, run_dir),
                     name=f"approval-mode-{run_id}", daemon=True).start()
