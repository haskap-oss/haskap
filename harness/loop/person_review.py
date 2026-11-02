# harness/loop/person_review.py
# Purpose: Durable mid-workflow Person review states: pause without a process wait, then apply the recorded decision on resume.
# Used by: harness.loop.engine and harness.ui.server.

from __future__ import annotations

from harness.loop.engine import LoopEnd
from harness.record import annotations, person_review


def request_id(engine, name: str) -> str:
    return f"{engine.root_run_id}:phase-{engine.phase.index}:{name}:visit-{engine._visit(name)}"


def act(engine, name: str, st) -> LoopEnd | None:
    rid = request_id(engine, name)
    latest = person_review.latest(engine.run_dir)
    if latest.get("request_id") != rid or latest.get("state") == "pending":
        person_review.pending(engine.run_dir, rid)
        engine._write("person_review", checkpoint="person")
        return LoopEnd(kind="", status="awaiting_review",
                       detail="Review the artifacts in Preview, then approve them or send them back.",
                       iterations=engine.iteration, paused=True)
    accepted = latest["state"] == "approved"
    verdict = "accept" if accepted else "revise"
    wanted = set(latest.get("notes") or [])
    notes = [n for n in annotations.listing(engine.run_dir) if n["id"] in wanted]
    engine.facts["review"] = {"verdict": verdict, "by": "person", "notes": notes}
    of = str(st.of_ or "")
    if of:
        engine.facts.setdefault("review_for", {})[of] = {
            "by": "person", "verdict": verdict,
            "change_requests": notes, "findings": [], "revision": latest.get("revision", "")}
    return None
