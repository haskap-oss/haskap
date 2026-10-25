# harness/agents/resume_notes.py
# Purpose: A resumed run's record of each earlier call: taken up or asked again, and why.
# Used by: harness.agents.sdk_stages, harness.loop.judge, harness.pipeline,
#   harness.record.checks, harness.record.resume_identity, harness.specialists.engine,
#   harness.specialists.selector_fix.
#
# For each call the run it resumes had finished, a resumed run records on its own
# audit log (events.ResumeTakeUp) whether it was taken up (and under which earlier
# text or answer shape, when not the current one) or asked again, and why. A
# finished call that no longer matches (reworded instructions, a recomputed input)
# is made again: a request, a cost and possibly another answer; the record is
# written before the request when that is known in advance. A "place" is the
# call's stage, role, round, candidate and builder; the n-th call a resumed run
# makes at a place corresponds to the n-th call the origin finished there
# (role_ended with outcome ok or replayed). Helpers are left to the delegation
# tree, which resumes them itself. The module-level maps are process-wide and
# guarded by _LOCK; a resumed run is one process.

from __future__ import annotations

import contextlib
import threading
from pathlib import Path

from harness.agents import resume_lineage
from harness.models import Role
from harness.record import events

_SEEN: dict[tuple, int] = {}
_FINISHED: dict[str, dict[tuple, list[dict]]] = {}
_LOCK = threading.Lock()
# Per resumed run (its audit folder): what it did not take up from the run
# it resumes (a call asked again, a check computed again), in order. Until
# the first, everything it has is the origin's, so a finished call at the
# same place is the origin's call whatever its current text (``position``).
_DIVERGED: dict[str, list[str]] = {}


# Records that this run's inputs are no longer all the origin's, with why (kept once).
# Does nothing without an audit. After the first, no call is taken up by its place.
def diverge(audit, why: str) -> None:
    if audit is None:
        return
    with _LOCK:
        got = _DIVERGED.setdefault(str(getattr(audit, "dir", audit)), [])
        if why not in got:
            got.append(why)


# Returns the reasons recorded by diverge for this run's audit folder, in order.
def diverged(audit) -> list[str]:
    with _LOCK:
        return list(_DIVERGED.get(str(getattr(audit, "dir", audit)), ()))


# Per resumed run: calls asked again only because the answer taken up would
# not have been settled (resume_lineage.not_settled), by role -> how it reads. The
# inputs after such a call are still the origin's until its new answer is
# used where the old one was not (``release``): an answer that could not
# complete reaches nothing but the gate, so a build taken up after it stays
# taken up unless the new answer, a refusal, goes to its builders.
_HELD: dict[str, dict[str, str]] = {}


# Marks role's call as asked again only because its answer was not settled; what follows
# stays the origin's until release. Does nothing without an audit.
def hold(audit, role: str, why: str) -> None:
    if audit is None:
        return
    with _LOCK:
        _HELD.setdefault(str(getattr(audit, "dir", audit)), {})[role] = why


# Records that the answer of a held call (hold) is used (what), so what follows is no
# longer all the origin's (diverge). Does nothing when role was not held.
def release(audit, role: str, what: str) -> None:
    if audit is None:
        return
    with _LOCK:
        why = _HELD.get(str(getattr(audit, "dir", audit)), {}).pop(role, None)
    if why is not None:
        diverge(audit, f"{why}, and {what}")


# Records (diverge) that a check was computed again by this run rather than taken up
# (harness.record.checks).
def fresh_check(audit, check: str, ids: dict) -> None:
    where = " ".join(str(x) for x in (f"round {ids.get('round')}" if ids.get("round") else "",
                                      ids.get("candidate_id") or "") if x)
    diverge(audit, f"the {check.replace('_', ' ')} check{(' of ' + where) if where else ''} "
                   "was computed again, not taken up")


# Returns the place tuple (stage, role value, round, candidate id, builder id) of a call.
def _place(stage, role, rnd, candidate_id, builder_id) -> tuple:
    return (str(stage or ""), str(getattr(role, "value", role) or ""), rnd,
            candidate_id or None, builder_id or None)


# Returns finished_at(origin_dir), cached per origin directory for the process.
def _finished(origin_dir: Path) -> dict[tuple, list[dict]]:
    key = str(origin_dir)
    with _LOCK:
        hit = _FINISHED.get(key)
    if hit is not None:
        return hit
    out = finished_at(origin_dir)
    with _LOCK:
        _FINISHED[key] = out
    return out


# Reads each place's finished calls in the origin's audit.jsonl, in order, uncached (used
# by harness resume-preview on a run that may still be writing).
# Returns: {place: [{conversation_id, model} or {} per finished call]}; conversations come
#   from plan_call events and, for API calls without a plan record, from root spans in
#   spans.jsonl. An unreadable origin gives {}.
def finished_at(origin_dir: Path) -> dict[tuple, list[dict]]:
    from harness.record.jsonl import read_jsonl

    out: dict[tuple, list[dict]] = {}
    convs: dict[tuple, list[str]] = {}
    try:
        rows = list(read_jsonl(origin_dir / "audit.jsonl"))
    except Exception:  # noqa: BLE001 - an unreadable origin says nothing
        rows = []
    for e in rows:
        place = _place(e.get("stage"), e.get("role"), e.get("round"), e.get("candidate_id"),
                       e.get("builder_id"))
        if e.get("event") == "plan_call" and e.get("outcome") in ("ok", "replayed") \
                and e.get("conversation_id"):
            convs.setdefault(place, []).append((str(e["conversation_id"]), str(e.get("model") or "")))
        elif e.get("event") == "role_ended" and e.get("outcome") in ("ok", "replayed"):
            out.setdefault(place, []).append({})
    # A call on API keys has no plan record: its span names its conversation.
    with contextlib.suppress(Exception):
        import json as _json

        for line in (origin_dir / "spans.jsonl").read_text().splitlines():
            s = _json.loads(line)
            if (s.get("parent_span_id") is None and s.get("model") and s.get("conversation_id")
                    and s.get("outcome") in ("ok", "replayed")):
                place = _place(s.get("stage"), s.get("role"), s.get("round"),
                               s.get("candidate_id"), s.get("builder_id"))
                pair = (str(s["conversation_id"]), str(s["model"]))
                if pair[0] not in [c for c, _m in convs.get(place, [])]:
                    convs.setdefault(place, []).append(pair)
    for place, calls in out.items():
        for i, (conv, model) in enumerate(convs.get(place, ())[:len(calls)]):
            calls[i]["conversation_id"], calls[i]["model"] = conv, model
    return out


_STARTED: dict[str, set] = {}


# Returns the places a run started a call at (role_started), finished or not, cached per
# run directory.
def _started(run_dir: Path) -> set:
    key = str(run_dir)
    with _LOCK:
        hit = _STARTED.get(key)
    if hit is not None:
        return hit
    from harness.record.jsonl import read_jsonl

    out: set = set()
    with contextlib.suppress(Exception):
        for e in read_jsonl(Path(run_dir) / "audit.jsonl"):
            if e.get("event") == "role_started":
                out.add(_place(e.get("stage"), e.get("role"), e.get("round"),
                               e.get("candidate_id"), e.get("builder_id")))
    with _LOCK:
        _STARTED[key] = out
    return out


# Counts the origin's finished call at this place as taken up with no call (a browser
# session kept with its check, harness.specialists.engine): the next call this run makes
# there corresponds to the one after it. Without this, the correction turn given to a
# taken-up session could be answered by its place with that session's own answer.
def consume(run_id: str, *, stage, role, rnd, candidate_id, builder_id=None) -> None:
    place = _place(stage, role, rnd, candidate_id, builder_id)
    with _LOCK:
        _SEEN[(run_id, place)] = _SEEN.get((run_id, place), 0) + 1


# One call of a resumed run, at its place: finds the origin's finished call there and
# records, before and after the call, whether it was taken up or asked again.
class Watch:
    # Finds the origin's finished call at this place, if there is one: the n-th call at a place
    # matches the origin's n-th finished call there. When the run being resumed never started a
    # call at the place, the nearest earlier run of the lineage that finished one there is used
    # (place_dir). Nothing is looked up without an audit, for a helper, or when the origin has
    # no audit.jsonl.
    # Side effects: advances this run's call count at the place (only when it looks up).
    def __init__(self, *, audit, origin_store: Path | None, run_id: str, stage, role: Role,
                 ticket_id, rnd, candidate_id, builder_id, kwargs: dict):
        self.audit, self.kwargs = audit, kwargs
        self.origin_store = Path(origin_store) if origin_store else None
        self.origin_dir = self.origin_store.parent if self.origin_store else None
        self.ids = {"ticket_id": ticket_id, "stage": str(stage) if stage else None,
                    "agent_role": role.value, "round": rnd, "candidate_id": candidate_id,
                    "builder_id": builder_id}
        self.origin_call: dict | None = None
        # The run whose finished call is at this place: the run being resumed,
        # or an earlier run of the lineage when it never got here.
        self.place_dir = self.origin_dir
        self.said = False
        if (audit is None or self.origin_dir is None or role is Role.HELPER
                or not (self.origin_dir / "audit.jsonl").is_file()):
            return
        place = _place(stage, role, rnd, candidate_id, builder_id)
        with _LOCK:
            n = _SEEN.get((run_id, place), 0)
            _SEEN[(run_id, place)] = n + 1
        calls = _finished(self.origin_dir).get(place, [])
        if not calls and place not in _started(self.origin_dir):
            # The run being resumed never reached this place (an interrupted
            # resume): the nearest earlier run of the lineage that finished a
            # call here is the one taken up by place (harness.record.lineage).
            from harness.record import lineage

            for older in lineage.before(self.origin_dir):
                got = _finished(older).get(place, [])
                if got:
                    calls, self.place_dir = got, older
                    break
                if place in _started(older):
                    break
        if n < len(calls):
            self.origin_call = calls[n]

    # Records one ResumeTakeUp event and marks the call as said; a failure to record is
    # ignored so the record never ends the call.
    def _record(self, kind: str, detail: str, earlier_: list[str] | None = None) -> None:
        with contextlib.suppress(Exception):   # the record never ends the call
            self.audit.record(events.ResumeTakeUp(
                kind=kind, origin_run_id=self.place_dir.name, detail=detail,
                conversation_id=(self.origin_call or {}).get("conversation_id", ""),
                earlier=earlier_ or [], **self.ids))
        self.said = True

    # Before the call: records that it is asked again when it cannot be taken up, and marks
    # what follows as diverged (or held, for an unsettled answer).
    # Inputs: found is the key hex a text found, or a false value.
    def before(self, found: str | bool) -> None:
        if self.origin_call is None:
            return
        unsettled = self._unsettled(found)
        if unsettled:
            # Its earlier answer could not complete: asked again, said why.
            # Not yet a different input for what follows (``hold``).
            self._record("asked_again", "The run being resumed finished this call, but "
                         + resume_lineage.unsettled_words(unsettled) + ".")
            hold(self.audit, self.ids["agent_role"], f"{self.ids['agent_role']}"
                 + (f" of round {self.ids['round']}" if self.ids.get("round") else "")
                 + " was asked again (its earlier answer was not settled)")
            return
        if self.kwargs.get("replay_from") is None:
            self._record("asked_again", "The run being resumed finished this call; this run "
                         "does not take up its work here (the stage made it again: its "
                         "candidate, base or inputs differ), so it is asked again.")
        elif not found:
            why = diverged(self.audit)
            self._record("asked_again", "The run being resumed finished this call, but no "
                         "conversation it recorded is this call as it is now (its task or "
                         "instructions differ from every text this build knows it by)"
                         + (", and it cannot be taken up by its place because an input before "
                            "it was not the origin's: " + why[0] if why else "")
                         + ", so it is asked again.", why)
        if self.said:
            diverge(self.audit, f"{self.ids['agent_role']}"
                    + (f" of round {self.ids['round']}" if self.ids.get("round") else "")
                    + " was asked again")

    # Returns why the origin's finished call here is not taken up as settled: when found under
    # its key, a copy taken by its place that could not complete; when not found, the call its
    # place would have taken (position). "" otherwise.
    def _unsettled(self, found: str) -> str:
        schema = self.kwargs.get("response_schema")
        if schema is None or self.origin_store is None:
            return ""
        if found:
            return resume_lineage.not_settled(resume_lineage.located(self.origin_store, found), schema,
                                       by_place=False) if isinstance(found, str) else ""
        pos = self.position()
        return resume_lineage.not_settled(Path(pos["store"]) / pos["hex"], schema,
                                   by_place=True) if pos else ""

    # After the call: records how a finished call was taken up (from the origin or an older
    # run of the lineage), that it was continued in its thread, or that a found one could not
    # be read and was asked again; marks what follows as diverged where it is no longer the
    # origin's.
    def after(self, replayed: bool, found_hex: str = "") -> None:
        older = resume_lineage.taken_from(self.origin_store, found_hex) if found_hex else ""
        if self.origin_call is None and replayed and older and self.audit is not None:
            # The run being resumed never reached it; an older run of the
            # lineage finished it: taken up from there, said with that run.
            notes = resume_lineage.notes_for(self.origin_store, found_hex)
            with contextlib.suppress(Exception):   # the record never ends the call
                self.audit.record(events.ResumeTakeUp(
                    kind="answer", origin_run_id=older, conversation_id=found_hex,
                    detail=(f"Taken up from {older}, an earlier run of this lineage: the run "
                            f"being resumed ({self.origin_dir.name}) never reached this call."),
                    earlier=notes, **self.ids))
            self.said = True
            return
        if self.origin_call is None or self.said:
            if self.origin_call is None and not replayed and self.origin_dir is not None:
                # Made new where the run being resumed finished nothing: what
                # comes after it is this run's, not the origin's.
                diverge(self.audit, f"{self.ids['agent_role']}"
                        + (f" of round {self.ids['round']}" if self.ids.get("round") else "")
                        + " was made new")
            return
        notes = resume_lineage.notes_for(self.origin_store, found_hex) if found_hex else []
        cont = resume_lineage.continued_note(notes)
        if not replayed and cont:
            # Taken up, then gone on with in its thread: its answer may differ.
            self._record("answer", "Taken up from the run being resumed, then "
                         + cont.split(", then ", 1)[1] + ".", notes)
            diverge(self.audit, f"{self.ids['agent_role']}"
                    + (f" of round {self.ids['round']}" if self.ids.get("round") else "")
                    + " was continued in its thread")
            return
        if replayed:
            notes = resume_lineage.notes_for(self.origin_store, found_hex) if found_hex else []
            if notes:
                self._record("answer", "Taken up from the run being resumed, found under the "
                             "text or answer shape it was made with: " + "; ".join(notes) + ".",
                             notes)
        else:
            self._record("asked_again", "The run being resumed finished this call, but its "
                         "recorded answer could not be read as this version's answer, so it "
                         "was asked again.")
            diverge(self.audit, f"{self.ids['agent_role']}"
                    + (f" of round {self.ids['round']}" if self.ids.get("round") else "")
                    + " was asked again")

    # Returns the origin's finished call at this place for roles.origin_key to take when no
    # text finds it: {store, hex, model, role, why}. None when this run has diverged, the call
    # is not a replay, or the conversation is not on disk.
    def position(self) -> dict | None:
        call = self.origin_call or {}
        conv, model = call.get("conversation_id"), call.get("model")
        store = (self.origin_store if self.place_dir == self.origin_dir or self.place_dir is None
                 else self.place_dir / self.origin_store.name) if self.origin_store else None
        if (not conv or not model or store is None or diverged(self.audit)
                or self.kwargs.get("replay_from") is None
                or not (store / conv).is_dir()):
            return None
        return {"store": str(store), "hex": conv, "model": model,
                "role": self.ids["agent_role"],
                "why": (f"taken up by its place ({self.ids['stage']}, "
                        + (f"round {self.ids['round']}, " if self.ids.get("round") else "")
                        + (f"{self.ids['candidate_id']}, " if self.ids.get("candidate_id") else "")
                        + f"{self.ids['agent_role']}): its text as this version composes it is "
                        "not the text it was made with, and every input before it -- each "
                        f"earlier call and check of this run -- was taken up from "
                        f"{self.origin_dir.name} unchanged"
                        + (f" (which never reached this call; {self.place_dir.name}, an earlier "
                           "run of this lineage, finished it)"
                           if self.place_dir != self.origin_dir else ""))}
