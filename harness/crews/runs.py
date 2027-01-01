# harness/crews/runs.py
# Purpose: A crew's steps between Haskaps. On the crew's host, each step of a plan run that
#   names an owner (harness.host.crew_step, waiting in the run's folder) is offered to the
#   owner's Haskap with a copy of the working copy, and what comes back (their change and
#   outputs, or why it did not finish) is handed to the run; a step whose owner runs out of
#   usage moves to a teammate whose Haskap can run it when the crew's rule says so. On a
#   member's Haskap, an offer from the crew's host is kept, then run as the person's Crew work
#   mode in that crew allows (Ask: they accept it first; Checks pass and Full auto: started for
#   them, its change kept for them as the same approval mode would), as a run of their own, on
#   their connections, from a copy of the work; its result goes back to the host. Also here:
#   the yes a new plan version needs before it starts (votes), and each person's Crew work
#   mode.
# Used by: harness.crews.node (each Node has one: Node.runs), harness.ui.crews_routes (accept,
#   decline, vote, work mode), harness.ui.plan_runs (Start waits for the yes), tests/crews.
#
# Messages (every field checked: harness.crews.wire):
#   step.offer   host -> owner: {"crew", "step", "node", "label", "entry", "entry_point",
#                "agent", "type", "task", "goal", "plan", "shared"} + body (the copy, a tar)
#   step.status  owner -> host: {"crew", "step", "state": accepted | declined | running |
#                waiting_you | out_of_usage | resumed | needs_install | installing | blocked,
#                "words"}
#   step.result  owner -> host: {"crew", "step", "status": completed | failed, "detail",
#                "model"} + body for completed (harness.crews.copies.pack_result)
#   step.cancel  host -> owner: {"crew", "step", "why"}
#   step.check   host -> owner: {"crew", "step"}: answered {"state": the offer's, or "unknown"}
#   crew.vote    member -> host: {"crew", "version", "yes"}
#
# A member's offers are kept in <crews>/offers/<step>/: offer.json ({...the offer, "from",
# "at", "state": asked | held | needs_install | installing | blocked | starting | running |
# sending | sent | declined | cancelled | failed, "run_id", "why", "said": [states told to the
# host], "accept_after": whether it starts once installed}) and base.tar, until it is sent.
#
# A step waits for its owner to start it (to install its entry, sign in, accept it, or come
# back from a pause) as long as the crew's "Time to start a step" rule says;
# then, by its "If they don't start it in time" rule, it runs on the host's Haskap, moves to
# someone whose Haskap can run it, or ends, in that order of fallback when one cannot be done.
# Never silently: each is a line in the crew's chat.

from __future__ import annotations

import contextlib
import json
import logging
import re
import shutil
import threading
import time
from pathlib import Path

from harness.crews import capabilities, copies, store, transport, wire
from harness.crews import crew as crew_mod
from harness.crews import rules as crew_rules
from harness.runtime import file_lock
from harness.ui.words import known_saying, saying, saying_text

_log = logging.getLogger(__name__)
_STEP = r"[0-9a-f]{16}"
_CREW = r"crew-[0-9a-f]{16}"
# The most of a host's conversation's runs looked at for steps waiting on a teammate.
RECENT_RUNS = 6
# How long an offer or a result is sent for at least; a larger copy gets longer (at
# SLOW_BYTES_PER_SECOND, a relay's slow pace).
OFFER_SECONDS = 300.0
SLOW_BYTES_PER_SECOND = 100_000
# How often the host asks the Haskap running a started step whether it still runs it.
CHECK_SECONDS = 60.0
# The most of one crew's steps waiting for a decision on a member's Haskap at once; and how
# long the copies of a finished offer (declined, taken back, failed, sent) are kept, then its
# record.
WAITING_MOST = 20
KEEP_COPIES = 3600.0
KEEP_RECORD = 7 * 86400.0
STATUS_WORDS = {"accepted": "accepted", "declined": "declined", "running": "is running",
                "waiting_you": "waits for its person's decision",
                "out_of_usage": "ran out of usage on", "resumed": "goes on",
                "needs_install": "needs its entry installed for",
                "installing": "is installing what it needs for",
                "blocked": "cannot start yet"}
# The owner's word that their run of the step started (the wait for its owner is over).
STARTED = ("accepted", "running", "waiting_you", "out_of_usage", "resumed")
# Offer states in which the step is still the member's to do.
OPEN = ("asked", "held", "needs_install", "installing", "blocked", "starting", "running",
        "sending")
# Offer states a person can still accept or decline.
UNDECIDED = ("asked", "held", "needs_install", "installing", "blocked")


# Returns: The first ``most`` characters of ``text`` for a teammate's Haskap. What is secret is taken out before, since half a
#   secret is not known (harness.crews.node takes it out of whatever is sent).
def _cut(text, most: int) -> str:
    from harness.record import redaction

    return redaction.for_others(str(text or ""))[:most]


# Returns: How long sending the file ``path`` may take, in seconds.
def send_seconds(path: Path) -> float:
    try:
        size = Path(path).stat().st_size
    except OSError:
        size = 0
    return max(OFFER_SECONDS, 30.0 + size / SLOW_BYTES_PER_SECOND)


class Runs:
    def __init__(self, node):
        self.node = node
        self.mu = threading.RLock()
        # The steps being followed now (each by one thread at a time).
        self._following: set[str] = set()
        self._round_mu = threading.Lock()
        node.handlers.update({"step.offer": self._h_offer, "step.status": self._h_status,
                              "step.result": self._h_result, "step.cancel": self._h_cancel,
                              "step.check": self._h_check, "crew.vote": self._h_vote,
                              "crew.go_ahead": self._h_go_ahead})
        # The offers being started now (a "starting" one not here was cut off by a stop).
        self._starting: set[str] = set()
        node.extensions.append(self)

    # ------------------------------------------------------------------ shared

    @property
    def place(self) -> store.Place:
        return self.node.place

    def _line(self, doc: dict, text: str) -> None:
        with contextlib.suppress(Exception):
            self.node._crew_line(doc, text)

    def _hosted(self, cid: str) -> dict:
        doc = self.node._crew(cid)
        if doc.get("role") != "host" or doc.get("state") != "open":
            raise store.CrewRefused("this Haskap does not host that crew")
        return doc

    # The extension hooks harness.crews.node calls.
    def deliver(self) -> None:
        for cid in self.place.crew_ids():
            doc = self.place.crew_doc(cid)
            if not doc:
                continue
            if doc.get("state") != "open":
                if doc.get("role") == "member":
                    for off in self.offers(cid):
                        with contextlib.suppress(Exception):
                            self._tidy(off)
                continue
            try:
                if doc.get("role") == "host":
                    self._host_round(doc)
                else:
                    self._member_round(doc)
            except Exception:  # noqa: BLE001 - one crew's trouble never stops the others
                _log.exception("crews: steps of %s", cid)

    def paused(self, cid: str) -> None:
        doc = self.place.crew_doc(cid)
        if doc and doc.get("role") == "host":
            self._pause_runs(doc, self.place.my_id())

    def member_events(self, doc: dict, events: list) -> None:
        if doc.get("state") == "ended":
            self.stop_mine(doc["id"], "the crew ended")
        elif doc.get("state") == "left":
            self.stop_mine(doc["id"], "you are no longer in the crew")
        if any(isinstance(e, dict) and e.get("k") in ("members", "snapshot") for e in events):
            self._pause_runs(doc, self.place.my_id())
        self.node.kick()

    # On the host: ``pid`` (``name``) left crew ``cid`` or was taken out: each step that was
    #   theirs goes on as the crew's rule for a step that waited too long says, at once.
    def member_gone(self, cid: str, pid: str, name: str) -> None:
        with self._round_mu:
            doc = self.place.crew_doc(cid)
            if not doc or doc.get("role") != "host" or doc.get("state") != "open":
                return
            for folder, req, sent in self._steps_of(doc):
                owner = str((sent or {}).get("to") or req.get("owner") or "")
                if owner == pid:
                    self.after_wait(doc, folder, req, pid,
                                    said=saying("{name} is no longer in the crew, so the "
                                                "step “{step}” can't be theirs", name=name,
                                                step=_step(req)))

    # On the host: crew ``cid`` ended: each step offered to a teammate is taken back, and runs
    #   on this Haskap when its entry is installed here, else ends.
    def crew_ended(self, cid: str) -> None:
        with self._round_mu:
            doc = self.place.crew_doc(cid)
            if not doc or doc.get("role") != "host":
                return
            for folder, req, sent in self._steps_of(doc):
                if self.can_here(req):
                    self._run_here(doc, folder, req, sent, "the crew ended")
                    continue
                if sent:
                    with contextlib.suppress(transport.Unreachable, store.CrewsError):
                        self.node.send(str(sent.get("to") or ""),
                                       _cancel_msg(cid, req["step"], saying("the crew ended")),
                                       seconds=20)
                self._fail(folder, req, "the crew ended before it ran, and its entry isn't "
                                        "installed on the host's Haskap")

    # Returns: [(folder, request, sent)] of every step of crew ``doc``'s runs still waiting on
    #   a teammate (not taken back).
    def _steps_of(self, doc: dict) -> list:
        from harness.host import crew_step

        out = []
        for run_dir in self._run_folders(doc):
            for folder, req in crew_step.waiting(run_dir):
                if req.get("crew") == doc["id"] and not (folder / crew_step.CANCELLED).exists():
                    out.append((folder, req, _read(folder / "sent.json")))
        return out

    # ================================================================== the host

    # Returns: The run folders of crew ``doc``'s conversation (its latest runs).
    def _run_folders(self, doc: dict) -> list[Path]:
        from harness.crews import chat

        try:
            conv = chat._read(self.node.conversations, doc["conversation"])
        except (OSError, ValueError):
            return []
        out = []
        for r in (conv.get("runs") or [])[-RECENT_RUNS:]:
            folder = str((r or {}).get("folder") or "") if isinstance(r, dict) else ""
            if folder and Path(folder).is_dir():
                out.append(Path(folder))
        return out

    # Every step of the crew's runs waiting on a teammate: offered when not yet, taken back
    #   when its run is no longer running.
    def _host_round(self, doc: dict) -> None:
        # (One round at a time: the delivery worker and a kick never offer a step twice.)
        if not self._round_mu.acquire(blocking=False):
            return
        try:
            self._host_round_now(doc)
        finally:
            self._round_mu.release()

    def _host_round_now(self, doc: dict) -> None:
        from harness.host import crew_step

        for run_dir in self._run_folders(doc):
            alive = self._run_alive(run_dir)
            for folder, req in crew_step.waiting(run_dir):
                if req.get("crew") != doc["id"]:
                    continue
                sent = _read(folder / "sent.json")
                if not alive:
                    if sent and not (folder / crew_step.CANCELLED).exists():
                        self._cancel(doc, folder, req, sent,
                                     saying("the run stopped on its host"))
                    continue
                if (folder / crew_step.CANCELLED).exists():
                    continue
                if not sent:
                    self._offer(doc, folder, req, str(req.get("owner") or ""))
                elif crew_mod.member(doc, str(sent.get("to") or "")) is None:
                    self.after_wait(doc, folder, req, str(sent.get("to") or ""),
                                    said=saying("{name} is no longer in the crew, so the "
                                                "step “{step}” can't be theirs",
                                                name=sent.get("name") or "?", step=_step(req)))
                    continue
                else:
                    self._check_started(doc, folder, req, sent)
                self._deadline(doc, folder, req)

    @staticmethod
    def _run_alive(run_dir: Path) -> bool:
        from harness.ui import host_runs

        d = host_runs._describe(run_dir) or {}
        return d.get("state") in ("running", "starting")

    # Offers the step in ``folder`` to ``to`` (a member of crew ``doc``), unless they or
    #   everyone paused, or they cannot be reached now (tried again next round).
    def _offer(self, doc: dict, folder: Path, req: dict, to: str,
               moved: dict | None = None) -> None:
        name = self.node._name_in(doc, to)
        pause = doc.get("pause") or {}
        if crew_mod.member(doc, to) is None:
            if to and to != doc.get("host"):
                # (Not theirs now: it goes on as the crew's rule says, never to them.)
                self.after_wait(doc, folder, req, to,
                                said=saying("{name} is not in the crew, so the step "
                                            "“{step}” can't be theirs", name=to[:8],
                                            step=_step(req)))
            else:
                self._fail(folder, req, "its owner is not in the crew")
            return
        wait = _read(folder / "wait.json")
        if not isinstance(wait, dict) or wait.get("owner") != to:
            # (Its wait for this owner starts now: the crew's rule counts from here.)
            _write(folder / "wait.json", {"owner": to, "since": self.node.clock()})
        if pause.get("all") or to in (pause.get("people") or []):
            _write(folder / "status.json", {"state": "paused", "owner": to, "name": name,
                                           "at": time.time()})
            return
        if not self.node._due(to):
            # (Not reached lately: tried again once its wait is over.)
            return
        from harness.record import redaction

        # (Cleaned before they are cut: _cut.)
        clean = redaction.cleaning()
        words = {k: str(req.get(k) or "") for k in ("label", "task", "goal")}
        told = {k: clean(v) for k, v in words.items()}
        msg = {"t": "step.offer", "crew": doc["id"], "step": req["step"],
               "node": str(req.get("node") or ""), "label": told["label"][:300],
               "entry": capabilities.said_as(req.get("entry")),
               "entry_point": str(req.get("entry_point") or ""),
               "agent": str(req.get("agent") or ""), "type": str(req.get("type") or "entry"),
               "task": told["task"][:60_000],
               "goal": told["goal"][:500],
               "shared": req.get("shared") is True}
        # (Written before it is sent: their Haskap may answer for it before send returns.)
        _write(folder / "sent.json", {"to": to, "name": name, "at": time.time(),
                                      **(moved or {})})
        base = folder / crew_step_base()
        try:
            out = self.node.send(to, msg, base, seconds=send_seconds(base))
        except transport.Unreachable:
            (folder / "sent.json").unlink(missing_ok=True)
            self.node._unreached(to)
            return
        except store.CrewsError:
            (folder / "sent.json").unlink(missing_ok=True)
            return
        if out.get("ok") is False:
            (folder / "sent.json").unlink(missing_ok=True)
            self._fail(folder, req, f"{name}'s Haskap did not take it: "
                                    f"{str(out.get('error') or '')[:300]}")
            return
        self._line(doc, saying("The step “{step}” went to {name}'s Haskap.", step=_step(req),
                               name=name))
        if told != words:
            self._line(doc, saying("Something in the step “{step}” looked like a secret, so {name} got the step without it.",
                                   step=_step(req), name=name))

    def _cancel(self, doc: dict, folder: Path, req: dict, sent: dict, why: dict) -> None:
        from harness.host import crew_step

        to = str(sent.get("to") or "")
        with contextlib.suppress(transport.Unreachable, store.CrewsError):
            self.node.send(to, _cancel_msg(doc["id"], req["step"], why), seconds=20)
        _write(folder / crew_step.CANCELLED, {"at": time.time(),
                                              "why": saying_text(why, english=True), "to": to})

    # Ends the step in ``folder`` failed, with ``why``.
    def _fail(self, folder: Path, req: dict, why: str, by: str = "", by_name: str = "") -> None:
        with self.mu:
            if not (folder / "result").exists():
                _put_result(folder, {"status": "failed", "detail": why[:3000], "by": by,
                                     "by_name": by_name}, None)

    # Returns: (folder, request, sent) of step ``step`` of crew ``doc``, or Nones.
    def _find(self, doc: dict, step: str):
        from harness.host import crew_step

        for run_dir in self._run_folders(doc):
            for folder, req in crew_step.waiting(run_dir):
                if req.get("step") == step and req.get("crew") == doc["id"]:
                    return folder, req, _read(folder / "sent.json")
        return None, None, None

    def _h_status(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", _CREW)
        step = wire.token(msg, "step", _STEP)
        state = wire.one_of(msg, "state", tuple(STATUS_WORDS))
        words = wire.text(msg, "words", 2000, "")
        # (What the member said, as its saying when it sent one: shown in each reader's words.)
        said = _from_member(msg, "words") or words
        doc = self._hosted(cid)
        folder, req, sent = self._find(doc, step)
        if folder is None or not sent or sent.get("to") != peer:
            raise store.CrewRefused("that step is not yours")
        name = self.node._name_in(doc, peer)
        was = (_read(folder / "status.json") or {}).get("state")
        _write(folder / "status.json", {"state": state, "words": words, "owner": peer,
                                       "name": name, "at": time.time()})
        if (state == "needs_install" and state != was
                and (doc.get("rules") or {}).get("missing_entry", "use") == "use"):
            # Nobody waits for an install in this crew: it runs where its entry is installed.
            threading.Thread(target=self._elsewhere, args=(cid, step, peer), daemon=True,
                             name="crews-elsewhere").start()
            return {"t": "ok", "ok": True}
        if state in ("needs_install", "installing", "blocked"):
            if state != was:
                self._line(doc, _wait_line(state, name, req, said, doc))
            return {"t": "ok", "ok": True}
        if state == "declined":
            self._fail(folder, req, f"{name} declined it" + (f": {words}" if words else ""),
                       peer, name)
            self._line(doc, saying("{name} declined the step “{step}”.", name=name,
                                   step=_step(req)))
        elif state == "out_of_usage":
            threading.Thread(target=self._out_of_usage, args=(cid, step, peer, words),
                             daemon=True, name="crews-move").start()
        elif state in ("accepted", "waiting_you") and state != was:
            # (Said once: the same word told again adds no line.)
            self._line(doc, saying("{name}'s Haskap waits for its person's decision on the "
                                   "step “{step}”.", name=name, step=_step(req))
                       if state == "waiting_you" else
                       saying("{name} accepted the step “{step}”.", name=name, step=_step(req)))
        return {"t": "ok", "ok": True}

    # The owner ``peer`` of step ``step`` of crew ``cid`` said their Haskap doesn't have its
    #   entry, in a crew whose rule says nobody waits for an install: it runs on this Haskap
    #   when its entry is installed here, else on a member's whose Haskap has it; only when
    #   neither can does it wait for its owner to install it (said, as the crew's rule says).
    def _elsewhere(self, cid: str, step: str, peer: str) -> None:
        with self._round_mu:
            doc = self.place.crew_doc(cid)
            if not doc:
                return
            folder, req, sent = self._find(doc, step)
            if folder is None or not sent or sent.get("to") != peer:
                return
            status = _read(folder / "status.json") or {}
            if status.get("state") != "needs_install":
                return
            name = self.node._name_in(doc, peer) or "Its owner"
            said = saying("{name}'s Haskap doesn't have {entry} for the step “{step}”",
                          name=name, entry=_entry_name(str(req.get("entry") or "")),
                          step=_step(req))
            if self.can_here(req):
                self._run_here(doc, folder, req, sent, saying_text(said, english=True))
                self._line(doc, saying("{reason}: it runs on {name}'s Haskap instead.",
                                       reason=said, name=self.node.me["name"]))
                return
            to = self.mover(doc, req, exclude={peer, *(sent.get("tried") or [])})
            if to:
                self._line(doc, saying("{reason}: it moves to {name}'s Haskap.", reason=said,
                                       name=self.node._name_in(doc, to)))
                self._reoffer(doc, folder, req, sent, to,
                              saying("your Haskap doesn't have its entry"))
                return
            self._line(doc, _wait_line("needs_install", name, req, status.get("words") or "",
                                       doc))

    # The owner of a step ran out of usage: it moves to a teammate whose Haskap can run it,
    #   when the crew's rule says so; else it waits for its owner, said in the chat.
    def _out_of_usage(self, cid: str, step: str, peer: str, words: str) -> None:
        # (Never during a round, which could offer the step to its owner again meanwhile.)
        with self._round_mu:
            self._move(cid, step, peer, words)

    def _move(self, cid: str, step: str, peer: str, words: str) -> None:
        doc = self.place.crew_doc(cid)
        if not doc:
            return
        folder, req, sent = self._find(doc, step)
        if folder is None or not sent or sent.get("to") != peer:
            return
        name = self.node._name_in(doc, peer)
        if (doc.get("rules") or {}).get("move_steps", "on") != "on":
            self._line(doc, saying("{name} ran out of usage on the step “{step}”; it waits for "
                                   "them (this crew's rule is to wait for them).", name=name,
                                   step=_step(req)))
            return
        to = self.mover(doc, req, exclude={peer, *(sent.get("tried") or [])})
        if not to:
            self._line(doc, saying("{name} ran out of usage on the step “{step}”, and no one "
                                   "else's Haskap can run it now: it waits for them.",
                                   name=name, step=_step(req)))
            return
        new_name = self.node._name_in(doc, to)
        self._line(doc, saying("{name} ran out of usage on the step “{step}”: it moves to "
                               "{to}'s Haskap.", name=name, step=_step(req), to=new_name))
        self._reoffer(doc, folder, req, sent, to, saying("it moved to a teammate"))

    # Takes the step in ``folder`` back from whoever has it (``sent``) and offers it to ``to``.
    def _reoffer(self, doc: dict, folder: Path, req: dict, sent: dict | None, to: str,
                 why: dict) -> None:
        peer = str((sent or {}).get("to") or "")
        if peer:
            with contextlib.suppress(transport.Unreachable, store.CrewsError):
                self.node.send(peer, _cancel_msg(doc["id"], req["step"], why), seconds=20)
        tried = [*((sent or {}).get("tried") or []), *([peer] if peer else [])]
        (folder / "sent.json").unlink(missing_ok=True)
        (folder / "status.json").unlink(missing_ok=True)
        (folder / "check.json").unlink(missing_ok=True)
        # (Who had it is written with the offer: never a moment without it.)
        self._offer(doc, folder, req, to,
                    moved={"tried": tried, **({"moved_from": peer} if peer else {})})

    # ---- the wait for a step's owner

    # A step its owner started (``sent``): every CHECK_SECONDS the host asks their Haskap
    #   whether it still runs it. One that no longer has it, or that could not be reached for
    #   as long as the crew's rule lets a step wait, goes on as the rule says (after_wait).
    def _check_started(self, doc: dict, folder: Path, req: dict, sent: dict) -> None:
        status = _read(folder / "status.json") or {}
        if status.get("state") not in STARTED or (doc.get("pause") or {}).get("all"):
            return
        owner = str(sent.get("to") or "")
        check = _read(folder / "check.json")
        check = check if isinstance(check, dict) else {}
        now = self.node.clock()
        if now - float(check.get("at") or 0) < CHECK_SECONDS:
            return
        name = self.node._name_in(doc, owner)
        rules = doc.get("rules") or {}
        out = None
        if self.node._due(owner):
            try:
                out = self.node.send(owner, {"t": "step.check", "crew": doc["id"],
                                             "step": req["step"]}, seconds=20)
            except transport.Unreachable:
                self.node._unreached(owner)
            except store.CrewsError:
                out = {}
        if out is None:
            since = float(check.get("down_since") or now)
            _write(folder / "check.json", {"at": now, "down_since": since})
            if now - since >= crew_rules.wait_seconds(rules):
                waited = crew_rules.words("wait_start", rules.get("wait_start", "1h"))
                self.after_wait(doc, folder, req, owner,
                                said=saying("{name}'s Haskap could not be reached for {wait} "
                                            "while it ran the step “{step}”", name=name,
                                            wait=known_saying(waited), step=_step(req)))
            return
        _write(folder / "check.json", {"at": now})
        # (A Haskap that does not know step.check answers with a refusal: it is up.)
        if out.get("ok") is not False and out.get("state") in ("unknown", "cancelled"):
            self.after_wait(doc, folder, req, owner,
                            said=saying("{name}'s Haskap no longer has the step “{step}”",
                                        name=name, step=_step(req)))

    # When the step in ``folder`` has waited for its owner to start it longer than the crew's
    #   rule allows, it goes on as the rule says (after_wait).
    def _deadline(self, doc: dict, folder: Path, req: dict) -> None:
        wait = _read(folder / "wait.json")
        if not isinstance(wait, dict) and (folder / "wait.json").exists():
            # (Damaged: its wait starts again now, rather than never ending.)
            owner = str((_read(folder / "sent.json") or {}).get("to") or req.get("owner") or "")
            _write(folder / "wait.json", {"owner": owner, "since": self.node.clock()})
            return
        if not isinstance(wait, dict) or (doc.get("pause") or {}).get("all"):
            return
        if (_read(folder / "status.json") or {}).get("state") in STARTED:
            return
        rules = doc.get("rules") or {}
        if self.node.clock() - float(wait.get("since") or 0) < crew_rules.wait_seconds(rules):
            return
        self.after_wait(doc, folder, req, str(wait.get("owner") or ""))

    # Goes on with the step in ``folder`` that waited too long for its owner ``owner``: by the
    #   crew's rule (or ``rule``), on this Haskap, moved to someone whose Haskap can run it, or
    #   ended; when the one chosen cannot be done, the next.
    def after_wait(self, doc: dict, folder: Path, req: dict, owner: str,
                   rule: str = "", said: dict | None = None) -> None:
        rules = doc.get("rules") or {}
        rule = rule or rules.get("after_wait", "here")
        order = {"here": ("here", "move", "end"), "move": ("move", "here", "end")}.get(
            rule, ("end",))
        name = self.node._name_in(doc, owner) or "its owner"
        waited = crew_rules.words("wait_start", rules.get("wait_start", "1h"))
        sent = _read(folder / "sent.json")
        said = said or saying("{name}'s Haskap did not start the step “{step}” within {wait}",
                              name=name, step=_step(req), wait=known_saying(waited))
        why = saying_text(said, english=True)
        for what in order:
            if what == "here" and self.can_here(req):
                self._run_here(doc, folder, req, sent, f"{why} (this crew's rule)")
                self._line(doc, saying("{reason}: it runs on {name}'s Haskap instead.",
                                       reason=said, name=self.node.me["name"]))
                return
            if what == "move":
                to = self.mover(doc, req, exclude={owner, *((sent or {}).get("tried") or [])})
                if to:
                    self._line(doc, saying("{reason}: it moves to {name}'s Haskap.",
                                           reason=said, name=self.node._name_in(doc, to)))
                    self._reoffer(doc, folder, req, sent, to,
                                  saying("it waited too long for you"))
                    return
            if what == "end":
                with contextlib.suppress(transport.Unreachable, store.CrewsError):
                    if sent:
                        self.node.send(str(sent.get("to") or ""),
                                       _cancel_msg(doc["id"], req["step"],
                                                   saying("it waited too long")), seconds=20)
                self._fail(folder, req, f"{why} (this crew's rule), and no one else could run "
                                        "it")
                self._line(doc, saying("{reason}: no one else could run it, so it ended.",
                                       reason=said))
                return

    # Returns: Whether this Haskap can run the step of ``req`` itself (its entry installed).
    def can_here(self, req: dict) -> bool:
        from harness.crews import planning

        return capabilities.said_as(req.get("entry")) in planning._here(self.node)

    def _run_here(self, doc: dict, folder: Path, req: dict, sent: dict | None, why: str) -> None:
        from harness.host import crew_step

        if sent:
            with contextlib.suppress(transport.Unreachable, store.CrewsError):
                self.node.send(str(sent.get("to") or ""),
                               _cancel_msg(doc["id"], req["step"],
                                           saying("it runs on the host's Haskap instead")),
                               seconds=20)
        _write(folder / crew_step.LOCAL, {"why": why[:500], "at": time.time()})

    # The host chose: the step ``step`` of crew ``cid`` runs on this Haskap now.
    # Errors: store.CrewsError when it cannot (its entry not installed here, or it is no longer
    #   waiting).
    def run_here(self, cid: str, step: str) -> dict:
        with self._round_mu:
            doc = self._hosted(cid)
            folder, req, sent = self._find(doc, step)
            if folder is None:
                raise store.CrewsError("That step is no longer waiting.")
            if not self.can_here(req):
                raise store.CrewsError("{entry} isn't installed on this Haskap: install it from "
                                       "the Catalog first, or give the step to someone whose "
                                       "Haskap has it.", entry=_entry_name(str(req.get("entry") or "")))
            self._run_here(doc, folder, req, sent, "the host chose to run it here")
        self._line(doc, saying("The step “{step}” runs on {name}'s Haskap instead.",
                               step=_step(req), name=self.node.me["name"]))
        return self.node.crew_view(cid)

    # The host chose: the step ``step`` of crew ``cid`` goes to ``to`` (a member) now.
    def give(self, cid: str, step: str, to: str) -> dict:
        with self._round_mu:
            doc = self._hosted(cid)
            folder, req, sent = self._find(doc, step)
            if folder is None:
                raise store.CrewsError("That step is no longer waiting.")
            if crew_mod.member(doc, to) is None or to == doc["host"]:
                raise store.CrewsError("Choose someone in the crew (Run it here runs it on yours).")
            if sent and sent.get("to") == to:
                raise store.CrewsError("It is theirs already.")
            self._line(doc, saying("{name} gave the step “{step}” to {to}'s Haskap.",
                                   name=self.node.me["name"], step=_step(req),
                                   to=self.node._name_in(doc, to)))
            self._reoffer(doc, folder, req, sent, to, saying("the host gave it to someone else"))
        return self.node.crew_view(cid)

    # Returns: The steps of crew ``doc`` (this Haskap hosts it) waiting for their owner to
    #   start them, as its strip shows them: [{"step", "label", "entry", "owner": {"id",
    #   "name"}, "state" (the owner's latest word, or "offered" / "not_sent"), "words",
    #   "since", "until", "here", "others": [{"id", "name", "can"}]}].
    def waiting_view(self, doc: dict) -> list[dict]:
        from harness.host import crew_step

        out = []
        wait_s = crew_rules.wait_seconds(doc.get("rules") or {})
        for run_dir in self._run_folders(doc):
            for folder, req in crew_step.waiting(run_dir):
                if req.get("crew") != doc["id"] or (folder / crew_step.CANCELLED).exists():
                    continue
                status = _read(folder / "status.json") or {}
                if status.get("state") in STARTED:
                    continue
                wait = _read(folder / "wait.json") or {}
                owner = str(wait.get("owner") or req.get("owner") or "")
                sent = _read(folder / "sent.json")
                since = float(wait.get("since") or 0)
                out.append({
                    "step": req["step"], "label": str(req.get("label") or ""),
                    "entry": _entry_name(str(req.get("entry") or "")),
                    "owner": {"id": owner, "name": self.node._name_in(doc, owner)},
                    "state": str(status.get("state") or ("offered" if sent else "not_sent")),
                    "words": str(status.get("words") or "")[:300],
                    "since": since, "until": since + wait_s if since else 0,
                    "here": self.can_here(req),
                    "others": [{"id": m["id"], "name": m["name"],
                                "can": capabilities.said_as(req.get("entry")) in set(
                                    (self.node.peers.get(m["id"]) or {}).get("can") or [])}
                               for m in doc.get("members") or []
                               if m["id"] not in (owner, doc["host"])]})
        return out

    # Returns: The member of crew ``doc`` (not the host, nor anyone in ``exclude``) whose
    #   Haskap said it has the step's entry installed, who has not paused and can be reached,
    #   or "".
    def mover(self, doc: dict, req: dict, exclude: set) -> str:
        pause = doc.get("pause") or {}
        said = capabilities.said_as(req.get("entry"))
        for m in doc.get("members") or []:
            pid = m["id"]
            if pid in exclude or pid == doc.get("host") or pid in (pause.get("people") or []):
                continue
            info = self.node.peers.get(pid) or {}
            if said in set(info.get("can") or []) and pid not in self.node.unreachable:
                return pid
        return ""

    def _h_result(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", _CREW)
        step = wire.token(msg, "step", _STEP)
        status = wire.one_of(msg, "status", ("completed", "failed"))
        detail = wire.text(msg, "detail", 4000, "")
        detail_said = _from_member(msg, "detail")
        model = wire.text(msg, "model", 200, "")
        if model and not re.fullmatch(r"[\w.-]{1,60}/[\w.:/@-]{1,120}", model):
            model = ""
        doc = self._hosted(cid)
        folder, req, sent = self._find(doc, step)
        if folder is None:
            return {"t": "ok", "ok": True, "repeated": True}
        if not sent or sent.get("to") != peer:
            raise store.CrewRefused("that step is not yours")
        if status == "completed" and body is None:
            raise wire.BadMessage("a finished step comes with what it made")
        name = self.node._name_in(doc, peer)
        meta = {"status": status, "detail": detail, "model": model, "by": peer,
                "by_name": name}
        with self.mu:
            # The first result stands: the same one sent again changes nothing.
            if (folder / "result").exists():
                return {"t": "ok", "ok": True, "repeated": True}
            try:
                _put_result(folder, meta, body if status == "completed" else None)
            except copies.CopyError as exc:
                _put_result(folder, {**meta, "status": "failed",
                                     "detail": f"what came back could not be used: {exc}"},
                            None)
            except OSError:
                # This Haskap could not keep it now (its disk): their Haskap sends it again
                # later and keeps its copy meanwhile.
                _log.exception("crews: keeping the result of step %s", step)
                return {"t": "ok", "ok": False, "retry": True,
                        "error": "the host's Haskap could not keep it just now"}
        self._line(doc, saying("{name}'s Haskap finished the step “{step}”.", name=name,
                               step=_step(req)) if status == "completed" else
                   saying("The step “{step}” did not finish on {name}'s Haskap: {detail}",
                          step=_step(req), name=name, detail=detail_said or detail[:300]))
        return {"t": "ok", "ok": True}

    # ---- votes

    # Brings crew ``doc``'s votes up to date with its conversation's plan (the host): a new
    #   version needs a new yes, by the crew's rule.
    # Returns: Whether they changed (the caller writes the crew and emits it).
    def update_votes(self, doc: dict, conv: dict) -> bool:
        from harness.crews import planning

        task = conv.get("task") or {}
        version = int(task.get("version") or 0) if isinstance(task, dict) else 0
        votes = doc.get("votes") or dict(crew_mod.NO_VOTES)
        if version == votes.get("version"):
            return False
        if not version or not conv.get("plan"):
            doc["votes"] = dict(crew_mod.NO_VOTES)
            return votes != doc["votes"]
        before = []
        ran = [r for r in conv.get("runs") or [] if isinstance(r, dict) and r.get("task_version")]
        if ran:
            with contextlib.suppress(Exception):
                from harness.haskap_agents import planner

                old = planner.plan_version(conv["id"], int(ran[-1]["task_version"]))
                before = (old or {}).get("plan") or []
        needed = planning.needed_yes(doc, conv.get("plan") or [], before)
        doc["votes"] = {"version": version, "needed": needed, "yes": [doc["host"]]
                        if doc["host"] in needed else []}
        return True

    # Records ``pid``'s yes (or its taking back) to version ``version`` of crew ``cid``'s plan.
    def host_vote(self, cid: str, pid: str, version: int, yes: bool) -> None:
        with self.node.mu:
            doc = self._hosted(cid)
            if crew_mod.member(doc, pid) is None:
                raise store.CrewRefused("you are not in that crew")
            votes = doc.get("votes") or dict(crew_mod.NO_VOTES)
            if votes.get("version") != version or not version:
                raise store.CrewsError("That version of the plan is no longer the one waiting.")
            said = set(votes.get("yes") or [])
            if (pid in said) == yes:
                return
            said.symmetric_difference_update({pid})
            votes["yes"] = [m["id"] for m in doc["members"] if m["id"] in said]
            doc["votes"] = votes
            self.node._emit(doc, [{"k": "members", "crew": crew_mod.public(doc)}])
            self.place.write_crew(doc)
        name = self.node._name_in(doc, pid)
        self._line(doc, saying("{name} said yes to plan version {version}.", name=name,
                               version=version) if yes else
                   saying("{name} took back their yes to plan version {version}.", name=name,
                          version=version))

    def _h_vote(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", _CREW)
        version = wire.whole(msg, "version", 1, 10**6)
        self.host_vote(cid, peer, version, msg.get("yes") is True)
        return {"t": "ok", "ok": True}

    # The host or the lead chose not to wait for the yes still missing for version ``version``
    #   of crew ``cid``'s plan (someone away or gone): it starts with the yes it has.
    def go_ahead(self, cid: str, version: int) -> dict:
        doc = self.node._crew(cid)
        me = self.place.my_id()
        if me not in (doc.get("host"), doc.get("lead")):
            raise store.CrewsError("Only the crew's host or lead chooses not to wait.")
        if doc.get("role") == "host":
            self.host_go_ahead(cid, me, version)
        else:
            self.node.ask(doc["host"], {"t": "crew.go_ahead", "crew": cid, "version": version})
        return self.node.crew_view(cid)

    def host_go_ahead(self, cid: str, by: str, version: int) -> None:
        with self.node.mu:
            doc = self._hosted(cid)
            if by not in (doc.get("host"), doc.get("lead")):
                raise store.CrewRefused("only the crew's host or lead chooses not to wait")
            votes = doc.get("votes") or dict(crew_mod.NO_VOTES)
            if votes.get("version") != version or not version:
                raise store.CrewsError("That version of the plan is no longer the one waiting.")
            yes = set(votes.get("yes") or [])
            missing = [p for p in votes.get("needed") or [] if p not in yes and p != doc["host"]]
            if not missing:
                return
            votes["needed"] = [p for p in votes.get("needed") or [] if p not in missing]
            doc["votes"] = votes
            self.node._emit(doc, [{"k": "members", "crew": crew_mod.public(doc)}])
            self.place.write_crew(doc)
        names = [self.node._name_in(doc, p) for p in missing]
        who = names[0] if len(names) == 1 else saying("{names} and {last}",
                                                      names=", ".join(names[:-1]),
                                                      last=names[-1])
        self._line(doc, saying("{name} chose not to wait for {who}'s yes to plan version "
                               "{version}.", name=self.node._name_in(doc, by), who=who,
                               version=version))

    def _h_go_ahead(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", _CREW)
        version = wire.whole(msg, "version", 1, 10**6)
        self.host_go_ahead(cid, peer, version)
        return {"t": "ok", "ok": True}

    # Says yes (or takes it back) to the plan's version ``version`` in crew ``cid`` from this
    #   Haskap. Returns: the crew's view.
    def vote(self, cid: str, version: int, yes: bool) -> dict:
        doc = self.node._crew(cid)
        if doc.get("role") == "host":
            self.host_vote(cid, self.place.my_id(), version, yes)
        else:
            self.node.ask(doc["host"], {"t": "crew.vote", "crew": cid, "version": version,
                                        "yes": yes})
        return self.node.crew_view(cid)

    # Returns: The names of the people whose yes crew ``doc``'s plan version ``version`` still
    #   waits for ([] when none, or when it is not the version waiting), given the person
    #   starting it (``starter``) counts as a yes.
    @staticmethod
    def waiting_for(doc: dict, version: int, starter: str) -> list[str]:
        votes = doc.get("votes") or {}
        if votes.get("version") != version:
            return []
        yes = set(votes.get("yes") or []) | {starter}
        names = {m["id"]: m["name"] for m in doc.get("members") or []}
        return [names.get(p, p[:8]) for p in votes.get("needed") or [] if p not in yes]

    # ---- pausing

    # Pauses (or lets go on) this Haskap's runs for crew ``doc`` as its pause says: everything,
    #   or your own steps. On the host, Pause all pauses the plan's run too.
    def _pause_runs(self, doc: dict, me: str) -> None:
        state = self.node.state
        if state is None:
            return
        from harness.ui import host_runs

        pause = doc.get("pause") or {}
        held = bool(pause.get("all")) or me in (pause.get("people") or [])
        if doc.get("role") == "host":
            if not pause.get("all"):
                return
            for run_dir in self._run_folders(doc):
                if self._run_alive(run_dir):
                    with contextlib.suppress(Exception):
                        host_runs.pause(state, run_dir.name)
            return
        for off in self.offers(doc["id"]):
            if not held or off.get("state") != "running" or not off.get("run_id"):
                continue
            with contextlib.suppress(Exception):
                host_runs.pause(state, off["run_id"])

    # ================================================================== a member

    def _offer_dir(self, step: str) -> Path:
        if not re.fullmatch(_STEP, step or ""):
            raise store.CrewsError("That is not a step.")
        return self.place.root / "offers" / step

    def _read_offer(self, step: str) -> dict | None:
        got = _read(self._offer_dir(step) / "offer.json")
        return got if isinstance(got, dict) else None

    def _save_offer(self, off: dict) -> None:
        _write(self._offer_dir(off["step"]) / "offer.json", off)

    # Returns: The offers of crew ``cid`` this Haskap keeps, newest first.
    def offers(self, cid: str) -> list[dict]:
        try:
            dirs = list((self.place.root / "offers").iterdir())
        except OSError:
            return []
        out = [o for o in (_read(d / "offer.json") for d in dirs if d.is_dir())
               if isinstance(o, dict) and o.get("crew") == cid]
        return sorted(out, key=lambda o: o.get("at") or 0, reverse=True)

    # Returns: Crew work ``mode`` of crew ``doc`` on this Haskap, held to the crew's most
    #   automatic.
    @staticmethod
    def mode_of(doc: dict) -> str:
        return crew_rules.capped(str(doc.get("work_mode") or "ask"), doc.get("rules") or {})

    # Sets your Crew work mode in crew ``cid``. Returns: the crew's view.
    def set_mode(self, cid: str, mode: str) -> dict:
        if mode not in crew_rules.MODES:
            raise store.CrewsError("Choose Ask, Checks pass or Full auto.")
        with self.node.mu:
            doc = self.node._crew(cid)
            top = (doc.get("rules") or {}).get("max_auto", "ask")
            if crew_rules.MODES.index(mode) > crew_rules.MODES.index(
                    top if top in crew_rules.MODES else "ask"):
                raise store.CrewsError("In this crew Crew work goes at most to {mode}.",
                                       mode=known_saying(crew_rules.words("max_auto", top)))
            doc["work_mode"] = mode
            # (Chosen now: the quiet a safeguard counts starts again, node._ask_if_idle.)
            doc["mode_set_at"] = self.node.clock()
            doc.pop("mode_lowered_at", None)
            self.place.write_crew(doc)
        self.node.kick()
        return self.node.crew_view(cid)

    def _h_offer(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", _CREW)
        step = wire.token(msg, "step", _STEP)
        doc = self.node._crew(cid)
        if doc.get("role") != "member" or doc.get("host") != peer or doc.get("state") != "open":
            raise store.CrewRefused("only the crew's host offers its steps")
        if body is None:
            raise wire.BadMessage("an offer comes with the work it starts from")
        off = {"crew": cid, "step": step, "from": peer,
               "node": wire.token(msg, "node", r"[a-z0-9][a-z0-9_-]{0,63}"),
               "label": wire.text(msg, "label", 300, ""),
               "entry": wire.token(msg, "entry", r"[a-z0-9][a-z0-9._-]{0,99}"),
               "entry_point": wire.token(msg, "entry_point", r"[A-Za-z0-9._-]{0,100}", ""),
               "agent": wire.token(msg, "agent", r"[A-Za-z0-9._-]{0,100}", ""),
               "type": wire.one_of(msg, "type", ("entry", "extracted"), "entry"),
               "task": wire.text(msg, "task", 60_000, ""),
               "goal": wire.text(msg, "goal", 500, ""),
               "shared": msg.get("shared") is True, "at": self.node.clock(),
               "state": "asked", "run_id": "", "why": "", "said": []}
        if off["entry"].startswith("custom-"):
            # (An entry of the same id here may be another one: it is named by its version.)
            raise wire.BadMessage("a custom entry is offered by its version")
        with self.mu:
            have = self._read_offer(step)
            if have is not None and have.get("state") not in ("cancelled",):
                return {"t": "ok", "ok": True, "repeated": True}
            if sum(o.get("state") in UNDECIDED for o in self.offers(cid)) >= WAITING_MOST:
                raise store.CrewWrong("{n} of this crew's steps already wait for a decision on this "
                                  "Haskap", n=WAITING_MOST)
            d = self._offer_dir(step)
            file_lock.rmtree(d, ignore_errors=True)
            d.mkdir(parents=True, exist_ok=True)
            shutil.move(str(body), str(d / "base.tar"))
            self._save_offer(off)
        threading.Thread(target=self._decide, args=(step,), daemon=True,
                         name="crews-offer").start()
        return {"t": "ok", "ok": True}

    # Decides a new offer by your Crew work mode in its crew: started for you, or asked.
    def _decide(self, step: str) -> None:
        off = self._read_offer(step)
        if not off or off.get("state") != "asked":
            return
        doc = self.place.crew_doc(off["crew"]) or {}
        pause = doc.get("pause") or {}
        if pause.get("all") or self.place.my_id() in (pause.get("people") or []):
            off["state"] = "held"
            self._save_offer(off)
            return
        if not self._installed(off["entry"]):
            # Its entry is not installed here: you are asked to install it (or it installs
            # for you, when you let this crew's plans install what they need), and the host's
            # Haskap is told, so the crew sees what the step waits for.
            self._needs_install(off, doc)
            return
        if self.mode_of(doc) != "ask" and not _confirm_of(off):
            with contextlib.suppress(store.CrewsError):
                self.accept(step, auto=True)

    # Returns: Whether catalog entry ``eid`` is installed on this Haskap (True when this
    #   Haskap cannot say: its start then says what is missing).
    def _installed(self, eid: str) -> bool:
        try:
            can = (self.node.capabilities() or {}).get("can")
        except Exception:  # noqa: BLE001 - what cannot be read is found out at its start
            return True
        return can is None or eid in set(can)

    # Offer ``off``'s entry is not installed here: asked for, or installed at once when this
    #   crew's plans may install what they need (crew ``doc``'s auto_install, yours). The
    #   state says it (the page words it), so the offer keeps no why.
    def _needs_install(self, off: dict, doc: dict) -> None:
        with self.mu:
            off = self._read_offer(off["step"]) or off
            if off.get("state") not in UNDECIDED and off.get("state") != "starting":
                return
            off.update(state="needs_install", why="")
            self._save_offer(off)
        name = _entry_name(off["entry"])
        lacks = _lacks(off["entry"])
        self._tell(off, "status", state="needs_install",
                   words=saying("their Haskap does not have this custom entry yet: share it with "
                                "the crew") if lacks
                   else saying("{entry} isn't installed on their Haskap yet", entry=name))
        if doc.get("auto_install") and not lacks:
            with contextlib.suppress(store.CrewsError):
                self.install(off["step"], start=False)

    # Installs the entry of step ``step`` offered to you (Install and run, or this crew's plans
    #   may install what they need: ``start`` False, when it then goes as your Crew work mode
    #   says). Returns: the offer.
    # Errors: store.CrewsError when it cannot be installed here, said.
    def install(self, step: str, start: bool = True) -> dict:
        with self.mu:
            off = self._read_offer(step)
            if off is None:
                raise store.CrewsError("There is no such step offered to you.")
            if off.get("state") not in ("needs_install", "installing"):
                raise store.CrewsError("That step does not wait for an install.")
            if off.get("state") == "needs_install":
                code, job = self._install_request(off["entry"])
                if code >= 300:
                    why = str(job.get("error") or "It could not be installed here.")
                    off["why"] = why
                    self._save_offer(off)
                    raise store.CrewsError(why)
            off.update(state="installing", why="", accept_after=bool(start))
            self._save_offer(off)
        self._tell(off, "status", state="installing",
                   words=saying("installing {entry}", entry=_entry_name(off["entry"])))
        self.node.kick()
        return off

    # Asks this Haskap's installer for catalog entry ``eid`` (the Catalog's install).
    # Returns: (status, its job or {"error"}).
    def _install_request(self, eid: str) -> tuple[int, dict]:
        from harness.entries import install_queue, registry
        from harness.ui.entries_routes import install_block
        from harness.ui.words import in_english

        if _lacks(eid):
            return 404, {"error": "It is a custom entry this Haskap does not have. Ask for it to "
                                  "be shared with the crew, then add it."}
        eid = capabilities.here(eid)
        try:
            e = registry.get(eid)
        except ValueError:
            e = None
        if e is None:
            return 404, {"error": f"{eid} is not in this Haskap's catalog."}
        # The asker is another Haskap: its words stay English, whatever language this one shows.
        with in_english():
            blocked = install_block(e.manifest)
            if blocked.get("install_block"):
                return 409, {"error": blocked["install_block_why"]}
            return install_queue.request(eid)

    # Returns: The state of catalog entry ``eid``'s install here: installing, installed or
    #   failed (with its error).
    def _install_state(self, eid: str) -> tuple[str, str]:
        from harness.entries import install_queue

        if self._installed_now(eid):
            return "installed", ""
        job = install_queue.view(capabilities.here(eid) or eid) or {}
        if job.get("state") == "failed":
            # (Its English: the host's Haskap reads it, and a crew line says it.)
            return "failed", str(job.get("error_en") or job.get("error")
                                 or "It could not be installed.")
        if job.get("state") == "installed":
            return "installed", ""
        return "installing", ""

    def _installed_now(self, eid: str) -> bool:
        capabilities.forget()
        return self._installed(eid) and (self.node.capabilities() or {}).get("can") is not None

    # Starts step ``step`` offered to you (Accept, or your Crew work mode): a run of your own
    #   from a copy of the work. Returns: the offer as it is now.
    # Errors: store.CrewsError when it cannot start, said; the host hears why.
    def accept(self, step: str, auto: bool = False) -> dict:
        with self.mu:
            off = self._read_offer(step)
            if off is None:
                raise store.CrewsError("There is no such step offered to you.")
            if off.get("state") not in ("asked", "held", "blocked"):
                if off.get("state") not in UNDECIDED:
                    raise store.CrewsError("That step is already decided.")
                raise store.CrewsError("Install what it needs first.")
            off["state"] = "starting"
            self._save_offer(off)
            self._starting.add(step)
        try:
            return self._accept(off, auto)
        finally:
            with self.mu:
                self._starting.discard(step)

    def _accept(self, off: dict, auto: bool) -> dict:
        step = off["step"]
        doc = self.place.crew_doc(off["crew"]) or {}
        try:
            run_id = self._start(off, doc)
        except NeedsInstall:
            self._needs_install(off, doc)
            raise
        except Blocked as exc:
            # Something to do on this Haskap first (a sign-in, a connection): the step waits
            # for it, as the crew's rule says, and Try again starts it.
            off.update(state="blocked", **_why(exc))
            self._save_offer(off)
            self._tell(off, "status", state="blocked", words=store.saying_of(exc))
            raise
        except store.CrewsError as exc:
            off.update(state="failed", **_why(exc))
            self._save_offer(off)
            self._tell(off, "result", status="failed", detail=store.saying_of(exc))
            raise
        except Exception as exc:  # noqa: BLE001 - a disk error, say: never stuck "starting"
            _log.exception("crews: starting step %s", step)
            why = saying("It could not start on this Haskap: {error}", error=str(exc)[:400])
            off.update(state="failed", **_why(why))
            self._save_offer(off)
            self._tell(off, "result", status="failed", detail=why)
            raise store.CrewsError(why) from None
        with self.mu:
            fresh = self._read_offer(step) or off
            if fresh.get("state") == "cancelled":
                # Taken back while it started: its run stops at once.
                fresh["run_id"] = run_id
                self._save_offer(fresh)
                cancelled = True
            else:
                cancelled = False
                off.update(state="running", run_id=run_id, auto=auto)
                self._save_offer(off)
        if cancelled:
            self._stop_run(run_id)
            return fresh
        self._tell(off, "status", state="accepted",
                   words=saying("started by their Crew work mode") if auto else "")
        return off

    # Declines step ``step``. Returns: the offer.
    def decline(self, step: str, why: str = "") -> dict:
        with self.mu:
            off = self._read_offer(step)
            if off is None:
                raise store.CrewsError("There is no such step offered to you.")
            if off.get("state") not in UNDECIDED:
                raise store.CrewsError("That step is already decided.")
            off.update(state="declined", why=str(why or "")[:500])
            self._save_offer(off)
        self._tell(off, "status", state="declined", words=off["why"])
        file_lock.rmtree(self._offer_dir(step) / "work", ignore_errors=True)
        with contextlib.suppress(OSError):
            (self._offer_dir(step) / "base.tar").unlink()
        return off

    # Tells the crew's host about offer ``off`` (a step.status or a step.result without a
    #   body); kept to be told again when the host cannot be reached.
    def _tell(self, off: dict, what: str, **fields) -> bool:
        msg = {"t": f"step.{what}", "crew": off["crew"], "step": off["step"]}
        for k, v in fields.items():
            # (A reason that is a saying goes as its English and the saying, so the host's
            # crew line shows it in each member's language.)
            if isinstance(v, dict):
                msg[k], msg[f"{k}_say"] = saying_text(v, english=True)[:3000], v
            else:
                msg[k] = v
        try:
            out = self.node.send(off["from"], msg, seconds=30)
        except (transport.Unreachable, store.CrewsError):
            self.node._unreached(off["from"])
            return False
        return out.get("ok") is not False

    # Starts the run of offer ``off``. Returns: its run id.
    # Errors: store.CrewsError, said in the person's words.
    def _start(self, off: dict, doc: dict) -> str:
        from harness.ui import host_runs

        state = self.node.state
        if state is None:
            raise store.CrewsError("Haskap's runs are not ready on this computer.")
        eid = capabilities.here(off["entry"])
        if not eid:
            raise NeedsInstall("{entry} isn't installed on this Haskap yet",
                               entry=_entry_name(off["entry"]))
        status, form = host_runs.start_form(state, eid)
        if status != 200:
            raise store.CrewsError(form.get("error") or saying("Its entry cannot run here."))
        if not form.get("installed", True):
            raise NeedsInstall("{entry} isn't installed on this Haskap yet",
                               entry=form.get("name") or eid)
        if form["blockers"]:
            # (Its saying: shown in this person's words here, in the host's words there.)
            raise Blocked((form.get("blocker_sayings") or form["blockers"])[0])
        e, _err = host_runs._entry(eid)
        m = e.manifest
        p = next((x for x in m.entry_points if x.id == (off["entry_point"] or (
            m.entry_points[0].id if m.entry_points else ""))), None)
        if off["type"] == "extracted":
            from harness.host import extracted as hx

            try:
                p = next((x for x in m.entry_points
                          if x.id == hx.find(eid, off["agent"]).entry_point), None)
            except ValueError as exc:
                raise store.CrewsError(store.saying_of(exc)) from None
        if p is None:
            raise store.CrewsError("{name} has no such way of working here.", name=m.name)
        model = ""
        if form["needs_model"]:
            pick = next((c for c in form["connections"] if c["works"]), None)
            if pick is None:
                raise store.CrewsError("None of your connections can run it now.")
            model = pick["ref"]
        repo = ""
        work = self._offer_dir(off["step"]) / "work"
        if off["shared"]:
            file_lock.rmtree(work, ignore_errors=True)
            try:
                copies.unpack(self._offer_dir(off["step"]) / "base.tar", work)
            except copies.CopyError as exc:
                raise store.CrewsError("The work could not be unpacked: {error}",
                                       error=str(exc)) from None
            _git_base(work)
            repo = str(work)
        run_id = host_runs.new_run_id()
        ui = host_runs._ui_dir(state, run_id)
        mode = self.mode_of(doc)
        record = {"run_id": run_id, "entry": m.id, "entry_point": p.id,
                  "works_on": "project" if repo else "nothing", "model": model,
                  "second_model": "", "compute": "local", "max_usd": host_runs.DEFAULT_USD,
                  "request_id": f"crew-{off['step']}", "purpose": "", "memory": False,
                  "search": True,
                  "crew": {"crew": off["crew"], "step": off["step"], "host": off["from"],
                           "host_name": self.node._name_in(doc, off["from"]),
                           "label": off["label"]}}
        task = (off["task"] + "\n\n(A step of the crew " + str(doc.get("name") or "")
                + f", run for {record['crew']['host_name']}.)").strip()
        try:
            host_runs._write(ui / "started.json", {**record, "at": time.time(),
                                                   "prepared": False})
            wf = host_runs.workflow_of(m, p, task, shared=bool(repo), model="")
            if _app_of(off):
                # (As this person confirmed it.)
                wf["nodes"][0]["target"] = _app_of(off)
            if off["type"] == "extracted":
                node = wf["nodes"][0]
                node.update(type="extracted", agent=off["agent"])
                node.pop("entry_point", None)
            from harness.host import workflow as hw

            hw.parse(wf)
            host_runs._write(ui / "workflow.json", wf)
        except (ValueError, OSError) as exc:
            raise store.CrewsError("The step could not be prepared: {error}",
                                   error=str(exc)) from None
        modifiers = [{"kind": "approval_mode", "step": "", "settings": {"mode": mode}}]
        code, out = host_runs.launch(state, run_id, record, model=model or host_runs.NO_MODEL,
                                     usd=host_runs.DEFAULT_USD,
                                     goal=(off["label"] or off["goal"] or m.name)[:200],
                                     repo=repo, modifiers=modifiers)
        if code != 202:
            raise store.CrewsError(out.get("error") or saying("The step could not start."))
        return str(out.get("run_id") or run_id)

    # Stops this Haskap's run ``run_id`` (a step's), when it runs.
    def _stop_run(self, run_id: str) -> None:
        if not run_id or self.node.state is None:
            return
        from harness.ui import host_runs

        with contextlib.suppress(Exception):
            host_runs.stop(self.node.state, run_id)

    # This Haskap's steps of crew ``cid`` that are still its to do stop (``why``): it left the
    #   crew, was taken out, or the crew ended. The host is not told: it knows.
    def stop_mine(self, cid: str, why: str) -> None:
        for off in self.offers(cid):
            with self.mu:
                fresh = self._read_offer(off["step"])
                if not fresh or fresh.get("state") not in OPEN:
                    continue
                was = fresh.get("state")
                fresh.update(state="cancelled", why=why)
                self._save_offer(fresh)
            if was in ("running", "sending"):
                self._stop_run(str(fresh.get("run_id") or ""))

    # The host asks whether this Haskap still has its step: {"state": the offer's state, or
    #   "unknown"}.
    def _h_check(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", _CREW)
        step = wire.token(msg, "step", _STEP)
        doc = self.node._crew(cid)
        if doc.get("role") != "member" or doc.get("host") != peer:
            raise store.CrewRefused("only the crew's host asks about its steps")
        off = self._read_offer(step)
        state = off.get("state") if off and off.get("crew") == cid else "unknown"
        return {"t": "ok", "ok": True, "state": str(state or "unknown")}

    def _h_cancel(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", _CREW)
        step = wire.token(msg, "step", _STEP)
        why = wire.text(msg, "why", 300, "")
        # (The host's reason as its saying too, so it is shown in this person's words.)
        why_say = None
        if isinstance(msg.get("why_say"), dict):
            with contextlib.suppress(wire.BadMessage):
                why_say = crew_mod.read_saying(msg["why_say"])
        doc = self.node._crew(cid)
        if doc.get("role") != "member" or doc.get("host") != peer:
            raise store.CrewRefused("only the crew's host takes back its steps")
        with self.mu:
            off = self._read_offer(step)
            if off is None or off.get("crew") != cid:
                return {"t": "ok", "ok": True}
            was = off.get("state")
            off.update(state="cancelled", why=why, why_say=why_say)
            self._save_offer(off)
        if was in ("running", "sending") and off.get("run_id"):
            self._stop_run(off["run_id"])
        return {"t": "ok", "ok": True}

    # The copies of each finished offer (declined, taken back, failed, sent) are removed after
    #   KEEP_COPIES, and its record after KEEP_RECORD.
    def _tidy(self, off: dict) -> None:
        if off.get("state") not in ("declined", "cancelled", "failed", "sent"):
            return
        d = self._offer_dir(off["step"])
        try:
            age = time.time() - (d / "offer.json").stat().st_mtime
        except OSError:
            return
        if off.get("state") in ("cancelled", "failed") and off.get("run_id") and \
                self.node.state is not None:
            from harness.ui import host_runs

            with contextlib.suppress(Exception):
                if host_runs.working(off["run_id"]):
                    return                      # (its run is still stopping: its copy in use)
        if age > KEEP_RECORD:
            with self.mu:
                file_lock.rmtree(d, ignore_errors=True)
        elif age > KEEP_COPIES:
            for name in ("base.tar", "result.tar"):
                with contextlib.suppress(OSError):
                    (d / name).unlink()
            file_lock.rmtree(d / "work", ignore_errors=True)

    # Follows this Haskap's runs of crew ``doc``'s steps: says to the host when one waits for
    #   you or ran out of usage, and sends back what each made once it ends.
    def _member_round(self, doc: dict) -> None:
        state = self.node.state
        for off in self.offers(doc["id"]):
            st = off.get("state")
            self._tidy(off)
            if st == "starting":
                with self.mu:
                    fresh = self._read_offer(off["step"])
                    if not fresh or fresh.get("state") != "starting" \
                            or off["step"] in self._starting:
                        continue
                    why = "Haskap stopped on this computer while the step was starting"
                    fresh.update(state="failed", why=why)
                    self._save_offer(fresh)
                continue
            if st == "held":
                pause = doc.get("pause") or {}
                if not pause.get("all") and self.place.my_id() not in (pause.get("people") or []):
                    off["state"] = "asked"
                    self._save_offer(off)
                    threading.Thread(target=self._decide, args=(off["step"],), daemon=True,
                                     name="crews-offer").start()
                continue
            if st == "installing":
                self._follow_install(off, doc)
                continue
            if st == "needs_install" and self._installed(off["entry"]) \
                    and (self.node.capabilities() or {}).get("can") is not None:
                # Installed meanwhile (from the Catalog, say): it goes on as your Crew work
                # mode says.
                with self.mu:
                    fresh = self._read_offer(off["step"])
                    if fresh and fresh.get("state") == "needs_install":
                        fresh["state"] = "asked"
                        self._save_offer(fresh)
                threading.Thread(target=self.node.hello, args=(off["from"],), daemon=True,
                                 name="crews-hello").start()
                threading.Thread(target=self._decide, args=(off["step"],), daemon=True,
                                 name="crews-offer").start()
                continue
            if st == "failed" and "failed" not in off.get("said", []):
                if self._tell(off, "result", status="failed",
                              detail=off.get("why_say") or off.get("why") or ""):
                    off["said"] = [*off.get("said", []), "failed"]
                    self._save_offer(off)
                continue
            if st not in ("running", "sending") or state is None or not off.get("run_id"):
                continue
            with self.mu:
                if off["step"] in self._following:
                    continue
                self._following.add(off["step"])
            try:
                fresh = self._read_offer(off["step"])
                if fresh and fresh.get("state") in ("running", "sending"):
                    self._follow(fresh, doc, state)
            finally:
                with self.mu:
                    self._following.discard(off["step"])

    # Follows the install of offer ``off``'s entry: once installed, the host hears (a hello
    #   with what this Haskap can run now) and the step goes on (started, when Install and run
    #   asked so, or as your Crew work mode says); a failed install asks again, saying why.
    def _follow_install(self, off: dict, doc: dict) -> None:
        got, why = self._install_state(off["entry"])
        if got == "installing":
            return
        if got == "failed":
            with self.mu:
                fresh = self._read_offer(off["step"])
                if not fresh or fresh.get("state") != "installing":
                    return
                fresh.update(state="needs_install", why=why)
                self._save_offer(fresh)
            self._tell(fresh, "status", state="needs_install", words=why[:500])
            return
        with self.mu:
            fresh = self._read_offer(off["step"])
            if not fresh or fresh.get("state") != "installing":
                return
            fresh["state"] = "asked"
            self._save_offer(fresh)
        threading.Thread(target=self.node.hello, args=(fresh["from"],), daemon=True,
                         name="crews-hello").start()
        if fresh.get("accept_after") and not _confirm_of(fresh):
            with contextlib.suppress(store.CrewsError):
                self.accept(fresh["step"])
        elif not fresh.get("accept_after"):
            self._decide(fresh["step"])
        else:
            # (Confirm first: Accept asks for it.)
            self._tell(fresh, "status", state="blocked",
                       words=saying("{entry} is installed; it starts once they confirm it",
                                    entry=_entry_name(fresh["entry"])))

    # Lets crew ``cid``'s plans install the catalog entries their steps need on this Haskap
    #   without asking (``on``), or not. Returns: the crew's view.
    def set_auto_install(self, cid: str, on: bool) -> dict:
        with self.node.mu:
            doc = self.node._crew(cid)
            if doc.get("role") != "member":
                raise store.CrewsError("Only a member's Haskap installs a crew's steps.")
            doc["auto_install"] = bool(on)
            self.place.write_crew(doc)
        if on:
            for off in self.offers(cid):
                if off.get("state") == "needs_install":
                    with contextlib.suppress(store.CrewsError):
                        self.install(off["step"], start=False)
        return self.node.crew_view(cid)

    def _follow(self, off: dict, doc: dict, state) -> None:
        from harness.ui import host_runs

        run_dir = host_runs.root_of(state) / off["run_id"]
        d = host_runs._describe(run_dir) or {}
        status = d.get("status") or {}
        said = list(off.get("said") or [])
        if d.get("state") == "paused" and status.get("reason") == "budget":
            if "out_of_usage" not in said and self._tell(
                    off, "status", state="out_of_usage",
                    words=_cut(status.get("detail"), 500)):
                off["said"] = [*said, "out_of_usage"]
                self._save_offer(off)
            return
        if d.get("state") == "waiting":
            if "waiting_you" not in said and self._tell(off, "status", state="waiting_you"):
                off["said"] = [*said, "waiting_you"]
                self._save_offer(off)
            return
        if d.get("state") == "running" and "out_of_usage" in said and "resumed" not in said:
            if self._tell(off, "status", state="resumed"):
                off["said"] = [*said, "resumed"]
                self._save_offer(off)
            return
        if d.get("state") not in ("ended", "interrupted"):
            return
        if d.get("state") == "interrupted" and not (run_dir / "host" / "status.json").exists() \
                and host_runs.working(off["run_id"]):
            return
        self._send_result(off, d, run_dir)

    # Sends what the run of offer ``off`` made (or why it did not finish) to the host.
    def _send_result(self, off: dict, d: dict, run_dir: Path) -> None:
        status = d.get("status") or {}
        outcome = status.get("outcome") if d.get("state") == "ended" else "stopped"
        applied = d.get("applied")
        if outcome != "completed":
            detail = {"stopped": saying("it was stopped before it finished"),
                      "target_unmet": saying("its person did not keep what it made")}.get(
                str(outcome)) or (_cut(status.get("detail"), 3000)
                                  or saying("it could not finish"))
            if self._tell(off, "result", status="failed", detail=detail):
                off.update(state="failed", **_why(detail))
                off["said"] = [*off.get("said", []), "failed"]
                self._save_offer(off)
            return
        work = self._offer_dir(off["step"]) / "work"
        patch = b""
        if off.get("shared") and applied and applied.get("commit"):
            try:
                patch = _diff(work, str(applied["commit"]))
            except (DiffError, OSError) as exc:
                # (Never sent as "completed, no change": it says it could not be read.)
                detail = saying("it finished, but its change could not be read here: {error}",
                                error=_cut(exc, 2000))
                if self._tell(off, "result", status="failed", detail=detail):
                    off.update(state="failed", **_why(detail))
                    off["said"] = [*off.get("said", []), "failed"]
                    self._save_offer(off)
                return
        elif off.get("shared"):
            # Completed with no change kept (it made none): nothing to apply.
            patch = b""
        outputs = _outputs_of(run_dir)
        tar = self._offer_dir(off["step"]) / "result.tar"
        copies.pack_result(tar, {"status": "completed"}, patch, outputs, Path(run_dir))
        msg = {"t": "step.result", "crew": off["crew"], "step": off["step"],
               "status": "completed",
               "detail": _cut(status.get("detail"), 3000),
               "model": str(d.get("model") or "")}
        off["state"] = "sending"
        self._save_offer(off)
        try:
            out = self.node.send(off["from"], msg, tar, seconds=send_seconds(tar))
        except (transport.Unreachable, store.CrewsError):
            self.node._unreached(off["from"])
            return
        if out.get("ok") is False and out.get("retry") is True:
            # (The host's Haskap could not keep it now: sent again later, nothing lost.)
            return
        if out.get("ok") is False:
            off.update(state="failed", why=str(out.get("error") or "")[:500])
        else:
            off["state"] = "sent"
        self._save_offer(off)
        for name in ("base.tar", "result.tar"):
            with contextlib.suppress(OSError):
                (self._offer_dir(off["step"]) / name).unlink()

    # Returns: The offers of crew ``cid`` as its strip shows them (the open ones, and the
    #   latest few decided).
    def offers_view(self, cid: str) -> list[dict]:
        out = []
        offers = self.offers(cid)
        # (Every open one, and the latest few decided.)
        shown = [o for o in offers if o.get("state") in OPEN]
        shown += [o for o in offers if o.get("state") not in OPEN][:6]
        shown.sort(key=lambda o: o.get("at") or 0, reverse=True)
        for o in shown:
            out.append({k: o.get(k) for k in ("step", "label", "entry", "state", "run_id",
                                              "why", "at")} | {
                # (A reason kept as its saying is shown in this person's language.)
                "why": saying_text(o["why_say"]) if isinstance(o.get("why_say"), dict)
                else o.get("why"),
                "entry_name": _entry_name(str(o.get("entry") or "")),
                "open": o.get("state") in OPEN,
                # (A custom entry's version this Haskap does not have: it is shared, not installed.)
                "lacks": _lacks(str(o.get("entry") or "")),
                "confirm": _confirm_of(o)})
        return out


# ------------------------------------------------------------------ helpers

# Returns: The saying a member sent beside field ``key`` of ``msg`` (step.status words, a
#   step.result detail), checked; None when it sent none or it is not well formed.
def _from_member(msg: dict, key: str):
    raw = msg.get(f"{key}_say")
    if not isinstance(raw, dict):
        return None
    try:
        return crew_mod.read_saying(raw)
    except wire.BadMessage:
        return None


# Returns: An offer's reason fields for ``why`` (an error, a saying or text): "why" its
#   English (what is kept and sent), "why_say" its saying (None for plain text), which the
#   offer's view shows in this person's language.
def _why(why) -> dict:
    say = store.saying_of(why) if isinstance(why, BaseException) else why
    if isinstance(say, dict):
        return {"why": saying_text(say, english=True)[:500], "why_say": say}
    return {"why": str(say or "")[:500], "why_say": None}


# Returns: A step.cancel message for step ``step`` of crew ``cid`` with reason ``why`` (a
#   saying): its English, and the saying so the member's Haskap shows it in its person's words.
def _cancel_msg(cid: str, step: str, why) -> dict:
    return {"t": "step.cancel", "crew": cid, "step": step,
            "why": saying_text(why, english=True)[:300],
            **({"why_say": why} if isinstance(why, dict) else {})}


# The step cannot start on this Haskap until its entry is installed here.
class NeedsInstall(store.CrewsError):
    pass


# The step cannot start on this Haskap until its person does something here first (a sign-in,
#   a connection): said in their words.
class Blocked(store.CrewsError):
    pass


# Returns: Whether ``eid`` is a custom entry's version this Haskap does not have (or cannot use
#   now): it comes from someone who has it, not from the Catalog's install.
def _lacks(eid: str) -> bool:
    return capabilities.is_version(eid) and not capabilities.here(eid)


# Returns: Catalog entry ``eid``'s name (its id when the catalog does not have it); "a custom
#   entry" for a version this Haskap does not have.
def _entry_name(eid: str) -> str:
    if _lacks(eid):
        from harness.ui.words import tr

        return tr("a custom entry")
    try:
        from harness.entries import registry

        e = registry.get(capabilities.here(eid))
        return e.manifest.name if e is not None else eid
    except Exception:  # noqa: BLE001 - its id says it then
        return eid


# Returns: The crew chat's line for a step's owner's word ``state`` (needs_install,
#   installing, blocked) about the step of ``req``, from ``name``, with ``words``.
def _wait_line(state: str, name: str, req: dict, words, doc: dict) -> dict:
    rules = doc.get("rules") or {}
    wait = known_saying(crew_rules.words("wait_start", rules.get("wait_start", "1h")))
    entry = _entry_name(str(req.get("entry") or ""))
    if state == "needs_install":
        return saying("{name}'s Haskap needs {entry} installed to run the step “{step}”: it "
                      "waits up to {wait} for them.", name=name, entry=entry, step=_step(req),
                      wait=wait)
    if state == "installing":
        return saying("{name} is installing {entry} for the step “{step}”.", name=name,
                      entry=entry, step=_step(req))
    if words:
        # (The member's reason last, with its own full stop: a saying or their text.)
        return saying("The step “{step}” waits for {name} (up to {wait}): {why}",
                      step=_step(req), name=name, wait=wait,
                      why=words if isinstance(words, dict) else
                      words.rstrip(".") + ".")
    return saying("The step “{step}” waits for {name} (up to {wait}).", step=_step(req),
                  name=name, wait=wait)


def crew_step_base() -> str:
    from harness.host import crew_step

    return crew_step.BASE


def _read(path: Path):
    try:
        return json.loads(file_lock.read_text(Path(path), encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _write(path: Path, data) -> None:
    from harness.runtime import private_json

    private_json.write_json(Path(path), data)


# Returns: How a step's request is named in the chat ("Step "write the tests"").
# Returns: The step's name as a crew line names it: its label, else its entry.
def _step(req: dict) -> str:
    return str(req.get("label") or req.get("entry") or "?")[:120]


# Returns: What the person confirms before the step of offer ``off`` runs ("" for nothing): its entry's
#   own words, and the address of their app it opens; such a step is never started for them by their
#   Crew work mode.
def _confirm_of(off: dict) -> str:
    with contextlib.suppress(Exception):
        from harness.entries import registry
        from harness.ui import before_merge

        e = registry.get(capabilities.here(str(off.get("entry") or "")))
        if e is not None:
            app = _app_of(off)
            return before_merge.confirm_text(e.manifest, [app] if app else None)
    return ""


# Returns: The address of this person's app the step of offer ``off`` works on, or "".
def _app_of(off: dict) -> str:
    from harness.entries import target

    return target.of_step({"entry": capabilities.here(str(off.get("entry") or "")),
                           "entry_point": off.get("entry_point"), "agent": off.get("agent"),
                           "does": off.get("task")})


# Writes what came back for the step in ``folder``: ``meta`` and, from ``body`` (a result tar),
#   its patch and outputs, unpacked beside it and moved into place whole, result.json last.
# Errors: copies.CopyError for a body that is not a result.
def _put_result(folder: Path, meta: dict, body: Path | None) -> None:
    part = folder / "result.part"
    file_lock.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    outputs: list = []
    try:
        if body is not None:
            _meta, outputs, _patch = copies.unpack_result(body, part)
        doc = {k: meta.get(k) for k in ("status", "detail", "model", "by", "by_name")}
        doc["outputs"] = outputs
        _write(part / "result.json", doc)
        final = folder / "result"
        file_lock.rmtree(final, ignore_errors=True)
        part.rename(final)
    finally:
        file_lock.rmtree(part, ignore_errors=True)


# The change a run made could not be read on this Haskap (its Git failed).
class DiffError(Exception):
    pass


# Makes folder ``work`` a Git repository whose one commit is the copy as it came.
def _git_base(work: Path) -> None:
    from harness.runtime import host_git

    ident = ("-c", "user.name=Haskap", "-c", "user.email=crews@haskap.invalid")
    for args in (("init", "-q"), ("add", "-A"),
                 (*ident, "commit", "-q", "--allow-empty", "--no-verify", "-m",
                  "The crew's work as it came")):
        proc = host_git.run_confined(work, *args, writable=[work])
        if proc.returncode != 0:
            raise store.CrewsError("The copy could not be prepared: {error}",
                                   error=proc.stderr.strip()[:300])


# Returns: The change from the copy's first commit to ``commit`` in ``work``, as a binary patch.
def _diff(work: Path, commit: str) -> bytes:
    from harness.runtime import host_git

    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise DiffError("its change's commit is not one")
    base = host_git.run_confined(work, "rev-list", "--max-parents=0", "HEAD").stdout.split()
    if not base:
        raise DiffError("the copy it started from is not in its Git history")
    proc = host_git.run_confined_bytes(work, "diff", "--binary", "--no-color", "--no-ext-diff",
                                       "--no-textconv", "--no-renames", base[-1], commit)
    if proc.returncode != 0:
        raise DiffError("Git could not make its change into a patch")
    return proc.stdout


# Returns: The outputs the run in ``run_dir`` made in its last finished step ("run"):
#   [{"name", "kind", "path"}] (each path under run_dir, no link on the way).
def _outputs_of(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_tolerant

    started, last = {}, None
    with contextlib.suppress(Exception):
        # (A host run keeps its journal in host/loop/: harness.host.runs.)
        for line in read_tolerant(Path(run_dir) / "host" / "loop" / "journal.jsonl").records:
            if line.get("event") == "started" and line.get("node") == "run":
                started[line.get("op_id")] = True
            elif line.get("event") == "finished" and line.get("op_id") in started:
                last = line.get("result")
    out = []
    root = Path(run_dir).resolve()
    for o in (last or {}).get("outputs") or [] if isinstance(last, dict) else []:
        if not isinstance(o, dict):
            continue
        p = (root / str(o.get("path") or "")).resolve()
        if root in p.parents and p.is_file():
            out.append({"name": str(o.get("name") or ""), "kind": str(o.get("kind") or ""),
                        "path": p.relative_to(root).as_posix()})
    return out
