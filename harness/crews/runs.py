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
#                waiting_you | out_of_usage | resumed, "words"}
#   step.result  owner -> host: {"crew", "step", "status": completed | failed, "detail",
#                "model"} + body for completed (harness.crews.copies.pack_result)
#   step.cancel  host -> owner: {"crew", "step", "why"}
#   crew.vote    member -> host: {"crew", "version", "yes"}
#
# A member's offers are kept in <crews>/offers/<step>/: offer.json ({...the offer, "from",
# "at", "state": asked | held | starting | running | sending | sent | declined | cancelled |
# failed, "run_id", "why", "said": [states told to the host]}) and base.tar, until it is sent.

from __future__ import annotations

import contextlib
import json
import logging
import re
import shutil
import threading
import time
from pathlib import Path

from harness.crews import copies, store, transport, wire
from harness.crews import crew as crew_mod
from harness.crews import rules as crew_rules

_log = logging.getLogger(__name__)
_STEP = r"[0-9a-f]{16}"
_CREW = r"crew-[0-9a-f]{16}"
# The most of a host's conversation's runs looked at for steps waiting on a teammate.
RECENT_RUNS = 6
# How long an offer is sent for (its copy may be large).
OFFER_SECONDS = 300.0
STATUS_WORDS = {"accepted": "accepted", "declined": "declined", "running": "is running",
                "waiting_you": "waits for its person's decision",
                "out_of_usage": "ran out of usage on", "resumed": "goes on"}
# Offer states in which the step is still the member's to do.
OPEN = ("asked", "held", "starting", "running", "sending")


class Runs:
    def __init__(self, node):
        self.node = node
        self.mu = threading.RLock()
        # The steps being followed now (each by one thread at a time).
        self._following: set[str] = set()
        self._round_mu = threading.Lock()
        node.handlers.update({"step.offer": self._h_offer, "step.status": self._h_status,
                              "step.result": self._h_result, "step.cancel": self._h_cancel,
                              "crew.vote": self._h_vote})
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
            raise PermissionError("this Haskap does not host that crew")
        return doc

    # The extension hooks harness.crews.node calls.
    def deliver(self) -> None:
        for cid in self.place.crew_ids():
            doc = self.place.crew_doc(cid)
            if not doc or doc.get("state") != "open":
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
        if any(isinstance(e, dict) and e.get("k") in ("members", "snapshot") for e in events):
            self._pause_runs(doc, self.place.my_id())
        self.node.kick()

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
                        self._cancel(doc, folder, req, sent, "the run stopped on its host")
                    continue
                if (folder / crew_step.CANCELLED).exists():
                    continue
                if not sent:
                    self._offer(doc, folder, req, str(req.get("owner") or ""))

    @staticmethod
    def _run_alive(run_dir: Path) -> bool:
        from harness.ui import host_runs

        d = host_runs._describe(run_dir) or {}
        return d.get("state") in ("running", "starting")

    # Offers the step in ``folder`` to ``to`` (a member of crew ``doc``), unless they or
    #   everyone paused, or they cannot be reached now (tried again next round).
    def _offer(self, doc: dict, folder: Path, req: dict, to: str) -> None:
        name = self.node._name_in(doc, to)
        pause = doc.get("pause") or {}
        if crew_mod.member(doc, to) is None:
            self._fail(folder, req, f"{name or 'its owner'} is no longer in the crew")
            return
        if pause.get("all") or to in (pause.get("people") or []):
            _write(folder / "status.json", {"state": "paused", "owner": to, "name": name,
                                           "at": time.time()})
            return
        msg = {"t": "step.offer", "crew": doc["id"], "step": req["step"],
               "node": str(req.get("node") or ""), "label": str(req.get("label") or "")[:300],
               "entry": str(req.get("entry") or ""),
               "entry_point": str(req.get("entry_point") or ""),
               "agent": str(req.get("agent") or ""), "type": str(req.get("type") or "entry"),
               "task": str(req.get("task") or "")[:60_000],
               "goal": str(req.get("goal") or "")[:500],
               "shared": req.get("shared") is True}
        try:
            out = self.node.send(to, msg, folder / crew_step_base(), seconds=OFFER_SECONDS)
        except transport.Unreachable:
            self.node.unreachable[to] = self.node.clock()
            return
        except store.CrewsError:
            return
        if out.get("ok") is False:
            self._fail(folder, req, f"{name}'s Haskap did not take it: "
                                    f"{str(out.get('error') or '')[:300]}")
            return
        _write(folder / "sent.json", {"to": to, "name": name, "at": time.time()})
        self._line(doc, f"{_label(req)} went to {name}'s Haskap.")

    def _cancel(self, doc: dict, folder: Path, req: dict, sent: dict, why: str) -> None:
        from harness.host import crew_step

        to = str(sent.get("to") or "")
        with contextlib.suppress(transport.Unreachable, store.CrewsError):
            self.node.send(to, {"t": "step.cancel", "crew": doc["id"], "step": req["step"],
                                "why": why[:300]}, seconds=20)
        _write(folder / crew_step.CANCELLED, {"at": time.time(), "why": why, "to": to})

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
        doc = self._hosted(cid)
        folder, req, sent = self._find(doc, step)
        if folder is None or not sent or sent.get("to") != peer:
            raise PermissionError("that step is not yours")
        name = self.node._name_in(doc, peer)
        _write(folder / "status.json", {"state": state, "words": words, "owner": peer,
                                       "name": name, "at": time.time()})
        if state == "declined":
            self._fail(folder, req, f"{name} declined it" + (f": {words}" if words else ""),
                       peer, name)
            self._line(doc, f"{name} declined {_label(req, lower=True)}.")
        elif state == "out_of_usage":
            threading.Thread(target=self._out_of_usage, args=(cid, step, peer, words),
                             daemon=True, name="crews-move").start()
        elif state in ("accepted", "waiting_you"):
            self._line(doc, f"{name}'s Haskap {STATUS_WORDS[state]} {_label(req, lower=True)}"
                       if state == "waiting_you" else
                       f"{name} accepted {_label(req, lower=True)}.")
        return {"t": "ok", "ok": True}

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
        label = _label(req, lower=True)
        if (doc.get("rules") or {}).get("move_steps", "on") != "on":
            self._line(doc, f"{name} ran out of usage on {label}; it waits for them "
                            "(moving steps is off in this crew).")
            return
        to = self.mover(doc, req, exclude={peer, *(sent.get("tried") or [])})
        if not to:
            self._line(doc, f"{name} ran out of usage on {label}, and no one else's Haskap "
                            "can run it now: it waits for them.")
            return
        with contextlib.suppress(transport.Unreachable, store.CrewsError):
            self.node.send(peer, {"t": "step.cancel", "crew": cid, "step": step,
                                  "why": "it moved to a teammate"}, seconds=20)
        tried = [*(sent.get("tried") or []), peer]
        (folder / "sent.json").unlink(missing_ok=True)
        new_name = self.node._name_in(doc, to)
        self._line(doc, f"{name} ran out of usage on {label}: it moves to {new_name}'s Haskap.")
        self._offer(doc, folder, req, to)
        got = _read(folder / "sent.json")
        if got:
            _write(folder / "sent.json", {**got, "tried": tried, "moved_from": peer})

    # Returns: The member of crew ``doc`` (not the host, nor anyone in ``exclude``) whose
    #   Haskap said it has the step's entry installed, who has not paused and can be reached,
    #   or "".
    def mover(self, doc: dict, req: dict, exclude: set) -> str:
        pause = doc.get("pause") or {}
        for m in doc.get("members") or []:
            pid = m["id"]
            if pid in exclude or pid == doc.get("host") or pid in (pause.get("people") or []):
                continue
            info = self.node.peers.get(pid) or {}
            if req.get("entry") in set(info.get("can") or []) and pid not in self.node.unreachable:
                return pid
        return ""

    def _h_result(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", _CREW)
        step = wire.token(msg, "step", _STEP)
        status = wire.one_of(msg, "status", ("completed", "failed"))
        detail = wire.text(msg, "detail", 4000, "")
        model = wire.text(msg, "model", 200, "")
        if model and not re.fullmatch(r"[\w.-]{1,60}/[\w.:/@-]{1,120}", model):
            model = ""
        doc = self._hosted(cid)
        folder, req, sent = self._find(doc, step)
        if folder is None:
            return {"t": "ok", "ok": True, "repeated": True}
        if not sent or sent.get("to") != peer:
            raise PermissionError("that step is not yours")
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
        self._line(doc, f"{name}'s Haskap finished {_label(req, lower=True)}." if
                   status == "completed" else
                   f"{_label(req)} did not finish on {name}'s Haskap: {detail[:300]}")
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
                raise PermissionError("you are not in that crew")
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
        self._line(doc, f"{name} said yes to plan version {version}." if yes else
                   f"{name} took back their yes to plan version {version}.")

    def _h_vote(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", _CREW)
        version = wire.whole(msg, "version", 1, 10**6)
        self.host_vote(cid, peer, version, msg.get("yes") is True)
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
                raise store.CrewsError(f"In this crew Crew work goes at most to "
                                       f"{crew_rules.words('max_auto', top)}.")
            doc["work_mode"] = mode
            self.place.write_crew(doc)
        self.node.kick()
        return self.node.crew_view(cid)

    def _h_offer(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", _CREW)
        step = wire.token(msg, "step", _STEP)
        doc = self.node._crew(cid)
        if doc.get("role") != "member" or doc.get("host") != peer or doc.get("state") != "open":
            raise PermissionError("only the crew's host offers its steps")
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
        with self.mu:
            have = self._read_offer(step)
            if have is not None and have.get("state") not in ("cancelled",):
                return {"t": "ok", "ok": True, "repeated": True}
            d = self._offer_dir(step)
            shutil.rmtree(d, ignore_errors=True)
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
        if self.mode_of(doc) != "ask" and not _confirm_of(off["entry"]):
            with contextlib.suppress(store.CrewsError):
                self.accept(step, auto=True)

    # Starts step ``step`` offered to you (Accept, or your Crew work mode): a run of your own
    #   from a copy of the work. Returns: the offer as it is now.
    # Errors: store.CrewsError when it cannot start, said; the host hears why.
    def accept(self, step: str, auto: bool = False) -> dict:
        with self.mu:
            off = self._read_offer(step)
            if off is None:
                raise store.CrewsError("There is no such step offered to you.")
            if off.get("state") not in ("asked", "held"):
                raise store.CrewsError("That step is already decided.")
            off["state"] = "starting"
            self._save_offer(off)
        doc = self.place.crew_doc(off["crew"]) or {}
        try:
            run_id = self._start(off, doc)
        except store.CrewsError as exc:
            off.update(state="failed", why=str(exc))
            self._save_offer(off)
            self._tell(off, "result", status="failed", detail=str(exc))
            raise
        off.update(state="running", run_id=run_id, auto=auto)
        self._save_offer(off)
        self._tell(off, "status", state="accepted",
                   words="started by their Crew work mode" if auto else "")
        return off

    # Declines step ``step``. Returns: the offer.
    def decline(self, step: str, why: str = "") -> dict:
        with self.mu:
            off = self._read_offer(step)
            if off is None:
                raise store.CrewsError("There is no such step offered to you.")
            if off.get("state") not in ("asked", "held"):
                raise store.CrewsError("That step is already decided.")
            off.update(state="declined", why=str(why or "")[:500])
            self._save_offer(off)
        self._tell(off, "status", state="declined", words=off["why"])
        shutil.rmtree(self._offer_dir(step) / "work", ignore_errors=True)
        return off

    # Tells the crew's host about offer ``off`` (a step.status or a step.result without a
    #   body); kept to be told again when the host cannot be reached.
    def _tell(self, off: dict, what: str, **fields) -> bool:
        msg = {"t": f"step.{what}", "crew": off["crew"], "step": off["step"], **fields}
        try:
            out = self.node.send(off["from"], msg, seconds=30)
        except (transport.Unreachable, store.CrewsError):
            self.node.unreachable[off["from"]] = self.node.clock()
            return False
        return out.get("ok") is not False

    # Starts the run of offer ``off``. Returns: its run id.
    # Errors: store.CrewsError, said in the person's words.
    def _start(self, off: dict, doc: dict) -> str:
        from harness.ui import host_runs

        state = self.node.state
        if state is None:
            raise store.CrewsError("Haskap's runs are not ready on this computer.")
        status, form = host_runs.start_form(state, off["entry"])
        if status != 200:
            raise store.CrewsError(str(form.get("error") or "Its entry cannot run here."))
        if form["blockers"]:
            raise store.CrewsError(form["blockers"][0])
        e, _err = host_runs._entry(off["entry"])
        m = e.manifest
        p = next((x for x in m.entry_points if x.id == (off["entry_point"] or (
            m.entry_points[0].id if m.entry_points else ""))), None)
        if off["type"] == "extracted":
            from harness.host import extracted as hx

            try:
                p = next((x for x in m.entry_points
                          if x.id == hx.find(off["entry"], off["agent"]).entry_point), None)
            except ValueError as exc:
                raise store.CrewsError(str(exc)) from None
        if p is None:
            raise store.CrewsError(f"{m.name} has no such way of working here.")
        model = ""
        if form["needs_model"]:
            pick = next((c for c in form["connections"] if c["works"]), None)
            if pick is None:
                raise store.CrewsError("None of your connections can run it now.")
            model = pick["ref"]
        repo = ""
        work = self._offer_dir(off["step"]) / "work"
        if off["shared"]:
            shutil.rmtree(work, ignore_errors=True)
            try:
                copies.unpack(self._offer_dir(off["step"]) / "base.tar", work)
            except copies.CopyError as exc:
                raise store.CrewsError(f"The work could not be unpacked: {exc}") from None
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
            if off["type"] == "extracted":
                node = wf["nodes"][0]
                node.update(type="extracted", agent=off["agent"])
                node.pop("entry_point", None)
            from harness.host import workflow as hw

            hw.parse(wf)
            host_runs._write(ui / "workflow.json", wf)
        except (ValueError, OSError) as exc:
            raise store.CrewsError(f"The step could not be prepared: {exc}") from None
        modifiers = [{"kind": "approval_mode", "step": "", "settings": {"mode": mode}}]
        code, out = host_runs.launch(state, run_id, record, model=model or host_runs.NO_MODEL,
                                     usd=host_runs.DEFAULT_USD,
                                     goal=(off["label"] or off["goal"] or m.name)[:200],
                                     repo=repo, modifiers=modifiers)
        if code != 202:
            raise store.CrewsError(str(out.get("error") or "The step could not start."))
        return str(out.get("run_id") or run_id)

    def _h_cancel(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", _CREW)
        step = wire.token(msg, "step", _STEP)
        why = wire.text(msg, "why", 300, "")
        doc = self.node._crew(cid)
        if doc.get("role") != "member" or doc.get("host") != peer:
            raise PermissionError("only the crew's host takes back its steps")
        with self.mu:
            off = self._read_offer(step)
            if off is None or off.get("crew") != cid:
                return {"t": "ok", "ok": True}
            was = off.get("state")
            off.update(state="cancelled", why=why)
            self._save_offer(off)
        if was == "running" and off.get("run_id") and self.node.state is not None:
            from harness.ui import host_runs

            with contextlib.suppress(Exception):
                host_runs.stop(self.node.state, off["run_id"])
        return {"t": "ok", "ok": True}

    # Follows this Haskap's runs of crew ``doc``'s steps: says to the host when one waits for
    #   you or ran out of usage, and sends back what each made once it ends.
    def _member_round(self, doc: dict) -> None:
        state = self.node.state
        for off in self.offers(doc["id"]):
            st = off.get("state")
            if st == "held":
                pause = doc.get("pause") or {}
                if not pause.get("all") and self.place.my_id() not in (pause.get("people") or []):
                    off["state"] = "asked"
                    self._save_offer(off)
                    threading.Thread(target=self._decide, args=(off["step"],), daemon=True,
                                     name="crews-offer").start()
                continue
            if st == "failed" and "failed" not in off.get("said", []):
                if self._tell(off, "result", status="failed", detail=off.get("why") or ""):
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

    def _follow(self, off: dict, doc: dict, state) -> None:
        from harness.ui import host_runs

        run_dir = host_runs.root_of(state) / off["run_id"]
        d = host_runs._describe(run_dir) or {}
        status = d.get("status") or {}
        said = list(off.get("said") or [])
        if d.get("state") == "paused" and status.get("reason") == "budget":
            if "out_of_usage" not in said and self._tell(
                    off, "status", state="out_of_usage",
                    words=str(status.get("detail") or "")[:500]):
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
            detail = {"stopped": "it was stopped before it finished",
                      "target_unmet": "its person did not keep what it made"}.get(
                str(outcome), str(status.get("detail") or "it could not finish"))
            if self._tell(off, "result", status="failed", detail=detail[:3000]):
                off.update(state="failed", why=detail)
                off["said"] = [*off.get("said", []), "failed"]
                self._save_offer(off)
            return
        work = self._offer_dir(off["step"]) / "work"
        patch = b""
        if off.get("shared") and applied and applied.get("commit"):
            patch = _diff(work, str(applied["commit"]))
        elif off.get("shared"):
            # Completed with no change kept (it made none): nothing to apply.
            patch = b""
        outputs = _outputs_of(run_dir)
        tar = self._offer_dir(off["step"]) / "result.tar"
        copies.pack_result(tar, {"status": "completed"}, patch, outputs)
        msg = {"t": "step.result", "crew": off["crew"], "step": off["step"],
               "status": "completed",
               "detail": str(status.get("detail") or "")[:3000],
               "model": str(d.get("model") or "")}
        off["state"] = "sending"
        self._save_offer(off)
        try:
            out = self.node.send(off["from"], msg, tar, seconds=OFFER_SECONDS)
        except (transport.Unreachable, store.CrewsError):
            self.node.unreachable[off["from"]] = self.node.clock()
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
        for o in self.offers(cid)[:12]:
            out.append({k: o.get(k) for k in ("step", "label", "entry", "state", "run_id",
                                              "why", "at")} | {
                "open": o.get("state") in OPEN,
                "confirm": _confirm_of(str(o.get("entry") or ""))})
        return out


# ------------------------------------------------------------------ helpers

def crew_step_base() -> str:
    from harness.host import crew_step

    return crew_step.BASE


def _read(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _write(path: Path, data) -> None:
    from harness.runtime import private_json

    private_json.write_json(Path(path), data)


# Returns: How a step's request is named in the chat ("Step "write the tests"").
def _label(req: dict, lower: bool = False) -> str:
    label = str(req.get("label") or req.get("entry") or "a step")[:120]
    return f"{'the' if lower else 'The'} step “{label}”"


# Returns: What entry ``eid``'s manifest asks the person to confirm before it runs ("" for
#   nothing): such a step is never started for them by their Crew work mode.
def _confirm_of(eid: str) -> str:
    with contextlib.suppress(Exception):
        from harness.entries import registry

        e = registry.get(eid)
        if e is not None:
            return " ".join(str(e.manifest.risk.confirm or "").split())
    return ""


# Writes what came back for the step in ``folder``: ``meta`` and, from ``body`` (a result tar),
#   its patch and outputs, unpacked beside it and moved into place whole, result.json last.
# Errors: copies.CopyError for a body that is not a result.
def _put_result(folder: Path, meta: dict, body: Path | None) -> None:
    part = folder / "result.part"
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    outputs: list = []
    try:
        if body is not None:
            _meta, outputs, _patch = copies.unpack_result(body, part)
        doc = {k: meta.get(k) for k in ("status", "detail", "model", "by", "by_name")}
        doc["outputs"] = outputs
        _write(part / "result.json", doc)
        final = folder / "result"
        shutil.rmtree(final, ignore_errors=True)
        part.rename(final)
    finally:
        shutil.rmtree(part, ignore_errors=True)


# Makes folder ``work`` a Git repository whose one commit is the copy as it came.
def _git_base(work: Path) -> None:
    from harness.runtime import host_git

    ident = ("-c", "user.name=Haskap", "-c", "user.email=crews@haskap.invalid")
    for args in (("init", "-q"), ("add", "-A"),
                 (*ident, "commit", "-q", "--allow-empty", "--no-verify", "-m",
                  "The crew's work as it came")):
        proc = host_git.run_confined(work, *args, writable=[work])
        if proc.returncode != 0:
            raise store.CrewsError(f"The copy could not be prepared: {proc.stderr.strip()[:300]}")


# Returns: The change from the copy's first commit to ``commit`` in ``work``, as a binary patch.
def _diff(work: Path, commit: str) -> bytes:
    from harness.runtime import host_git

    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        return b""
    base = host_git.run_confined(work, "rev-list", "--max-parents=0", "HEAD").stdout.split()
    if not base:
        return b""
    proc = host_git.run_confined_bytes(work, "diff", "--binary", "--no-color", "--no-ext-diff",
                                       "--no-renames", base[-1], commit)
    return proc.stdout if proc.returncode == 0 else b""


# Returns: The outputs the run in ``run_dir`` made in its last finished step ("run"):
#   [{"name", "kind", "path"}] (paths on this computer).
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
                        "path": str(p)})
    return out
