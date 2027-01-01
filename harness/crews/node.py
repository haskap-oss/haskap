# harness/crews/node.py
# Purpose: Crews running on this Haskap: the connection (harness.crews.transport) while Crews is
#   on, adding a person (harness.crews.invite), and every crew this Haskap is in
#   (harness.crews.crew): starting one on a conversation, bringing people in, sending the
#   crew's conversation from its host to every member as events and keeping each member's
#   mirror (harness.crews.chat), a member's messages to the host, rules, the lead, taking
#   someone out, leaving (kept here at once, the host told once it can be reached), and ending.
#   One Node runs in Haskap's UI server process (current(), started by start_current());
#   tests make several in one process, each with its own Place and conversation store.
# Used by: harness.ui.crews_routes, harness.ui.server (starts and stops it),
#   harness.crews.hooks (a crew conversation saved on its host), harness.crews.runs,
#   tests/crews.
#
# Who may ask this Haskap what (authorize, then each handler):
#   * a person you added (store.Place.people): "trusted": hello, crew invites and
#     introductions, and everything a crew they are in allows them;
#   * someone in a crew with you whom you did not add yourself (its host, when another member
#     brought you in; a member someone else brought in, on the host): "crew", only for the
#     crews you share, only what their place in the crew allows;
#   * a Crew ID with a link of yours open, or one adding you right now: "adding", only add.*;
#   * anyone else: the connection is closed before anything is read.
# Only the host sends a crew's events; a member's Haskap applies them only from the host the
# crew's record names. Every field is checked (harness.crews.wire) before it is used, and a
# teammate's words reach Haskap as theirs (harness.crews.chat.prompt_text), never as yours.
#
# Delivery: the host numbers every change of the crew (``seq``) and keeps the latest
# RECENT events in memory; a worker sends each member what they have not acknowledged (the
# missing events, or a snapshot when those are no longer kept), at once and every RETRY
# seconds for a member who could not be reached. A member's message waits in the crew's outbox
# until the host takes it, and shows as sending meanwhile.

from __future__ import annotations

import collections
import contextlib
import logging
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

from harness.crews import capabilities, chat, invite, store, transport, wire
from harness.crews import crew as crew_mod
from harness.crews import rules as crew_rules
from harness.runtime.data_copy import deepcopy
from harness.ui.words import saying, saying_text, tr, tr_known

_log = logging.getLogger(__name__)
# Events the host keeps in memory per crew, for members who missed some.
RECENT = 400
# How often a member who could not be reached is tried again; after more misses, the wait
# doubles, up to RETRY_MOST (until it is reached, or it reaches this Haskap).
RETRY = 15.0
RETRY_MOST = 600.0
# The shapes of a catalog entry's id and a connection's name (a teammate's hello).
ENTRY_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")
CONNECTION = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
# How long a Haskap that left a crew keeps trying to tell its host.
LEAVING_SECONDS = 7 * 86400
# The most introductions to crews waiting at once.
MAX_INTROS = 50
# How long someone's introduction to a crew waits for its host's invite.
INTRO_SECONDS = 3600
# The most message ids remembered per crew, so a message sent twice is taken once.
SEEN_MIDS = 500
# How often each of your people is said hello to (what their Haskap can run), and how soon
# again when they could not be reached.
HELLO_EVERY = 600.0
HELLO_RETRY = 120.0
# How long before a crew ends for inactivity (its "When the crew is inactive" rule) everyone is
# told, in seconds.
IDLE_WARN = 86400.0
# How long a crew can sit with no activity before your Crew work in it goes back to Ask (your
# own safeguard, on your Haskap, whatever the crew allows), in seconds.
IDLE_ASK = 7 * 86400.0

_CURRENT: Node | None = None
_CURRENT_MU = threading.Lock()


# Returns: Whether crew event ``ev`` is activity: everything but a quiet crew line (who joined,
#   that the crew ends tomorrow), a notice, and the crew's end; a message, a plan change, a step,
#   the rules or the members are.
def counts(ev: dict) -> bool:
    k = ev.get("k")
    if k in ("notice", "ended"):
        return False
    if k == "msg":
        return not (ev.get("msg") or {}).get("crew_notice")
    return True


# Returns: Message ``msg`` of a crew as it leaves this Haskap: without the secrets in what was said, planned or done. What adds
#   a person is as it is (its codes are meant for them), and a crew's events are cleaned before they are made to fit
#   (crew.as_sent).
def _without_secrets(msg):
    if not isinstance(msg, dict) or not str(msg.get("t")).startswith(("crew.", "step.")) or msg["t"] == "crew.events":
        return msg
    from harness.record import redaction

    return redaction.for_others(msg)


# Returns: What appends ``line`` (a saying, or plain text) to a conversation's messages as a
#   quiet crew line said at ``at``: its English, and the saying for each reader's language.
def _line_adder(line, at: float):
    text = saying_text(line, english=True)
    say = line if isinstance(line, dict) else None

    def fn(c):
        c.setdefault("messages", []).append({"who": "system", "text": text, "at": at,
                                             "crew_notice": True,
                                             **({"say": say} if say else {})})
    return fn


# Returns: Another Haskap's refusal ``error`` as this page shows it: "Their Haskap refused it:
#   <their words>." (their words cut, with no control or direction characters).
def refused(error, say=None) -> dict:
    inner = _their_saying(say)
    if inner is not None:
        return saying("Their Haskap refused it: {words}", words=inner)
    words = store.plain_text(error)[:300].rstrip(". ").strip()
    return saying("Their Haskap refused it: {words}.", words=words) if words else \
        saying("Their Haskap refused it.")


# Returns: A saying another Haskap sent with its refusal, checked (crew.read_saying), or None
#   when there is none or it is not well formed.
def _their_saying(say):
    if not isinstance(say, dict):
        return None
    try:
        return crew_mod.read_saying(say)
    except wire.BadMessage:
        return None


# Returns: The error of another Haskap's answer ``out`` as a refusal of its own words (its
#   saying when it sent one), or ``fallback`` (a saying) when it gave none.
def _their_error(out: dict, fallback: dict) -> store.CrewsError:
    inner = _their_saying(out.get("say"))
    if inner is not None:
        return store.CrewsError(inner)
    text = str(out.get("error") or "")
    return store.CrewsError(text) if text else store.CrewsError(fallback)



# Returns: An adding's nonce sent as ``text`` (base64url of invite.NONCE_BYTES bytes), or None.
def _nonce(text):
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", text):
        return None
    try:
        raw = invite._unb64(text)
    except ValueError:
        return None
    return raw if len(raw) == invite.NONCE_BYTES else None

class Node:
    # The most Haskap turns a teammate's messages start in TURN_WINDOW seconds, on the host.
    TURNS_MOST = 20
    TURN_WINDOW = 600.0

    # place: where this Haskap's Crews state is; conversations: its conversation store
    #   (harness.haskap_agents.conversation.store); make_transport(node) -> a transport (tests:
    #   MemoryTransport); capabilities() -> what this Haskap can run, sent in hello.
    def __init__(self, place: store.Place, conversations: Path | None = None, *,
                 make_transport: Callable | None = None, local: bool = False,
                 capabilities: Callable[[], dict] | None = None, clock=time.time,
                 state=None):
        from harness.haskap_agents import conversation

        self.place = place
        self.conversations = conversation.store(conversations)
        self.make_transport = make_transport
        self.local = local
        self.capabilities = capabilities or dict
        self.clock = clock
        self.mu = threading.RLock()
        self.addings = invite.Addings(clock)
        self.transport = None
        self.recent: dict[str, collections.deque] = {}
        self.seen_mids: dict[str, collections.deque] = {}
        self.intros: dict[str, dict] = {}
        self.peers: dict[str, dict] = {}       # what each Haskap said of itself in hello
        self._greeted: dict[str, float] = {}   # when each was last said hello to
        self.unreachable: dict[str, float] = {}
        self._misses: dict[str, int] = {}      # misses in a row, counted once per RETRY
        # Haskap turns each teammate's messages started lately, per crew (turn_allowed).
        self._turns: dict[tuple[str, str], collections.deque] = {}
        self._turns_refused: dict[tuple[str, str], float] = {}
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self.handlers: dict[str, Callable] = {
            "add.open": self._h_add_open, "add.reveal": self._h_add_reveal,
            "add.match": self._h_add_match,
            "add.different": self._h_add_different, "hello": self._h_hello,
            "crew.introduce": self._h_introduce, "crew.invite": self._h_invite,
            "crew.bring": self._h_bring, "crew.events": self._h_events,
            "crew.sync": self._h_sync, "crew.say": self._h_say, "crew.leave": self._h_leave,
            "crew.removed": self._h_removed, "crew.rules": self._h_rules,
            "crew.lead": self._h_lead, "crew.pause": self._h_pause,
            "crew.remove": self._h_remove, "crew.ask": self._h_ask,
            "crew.accept": self._h_accept, "crew.decline": self._h_decline}
        # Further handlers (steps: harness.crews.runs) are added by their modules.
        self.extensions: list = []
        # The UI server's state (its runs: harness.ui.host_runs), for the steps this Haskap
        # runs for its crews; None until the server gives it (tests give their own).
        self.state = state
        from harness.crews import runs

        self.runs = runs.Runs(self)
        # Custom entries sent in a crew's chat.
        from harness.crews import entries

        self.entries = entries.Entries(self)

    # ------------------------------------------------------------------ running

    @property
    def me(self) -> dict:
        m = self.place.me()
        return {"id": m["id"], "name": m["name"] or m["id"][:8]}

    def running(self) -> bool:
        return self.transport is not None

    # Starts the connection (when Crews is on) and the delivery worker.
    # Errors: transport.Unreachable when the connection could not start.
    def start(self) -> None:
        if self.running() or not self.place.me()["on"]:
            return
        if self.make_transport is not None:
            t = self.make_transport(self)
        else:
            t = transport.IrohTransport(self.place.secret(), self.place.root / "incoming",
                                        self.authorize, self.handle,
                                        relay=self.place.me()["relay"], local=self.local)
        t.start()
        self.transport = t
        for p in self.place.people():
            if p["relay"] or p["addrs"]:
                t.hint(p["id"], p["relay"], p["addrs"])
        from harness.crews import hooks

        hooks.register(self)
        self._stop.clear()
        self._worker = threading.Thread(target=self._loop, name="crews-deliver", daemon=True)
        self._worker.start()
        self.kick()

    # Stops the connection and the worker; nothing reaches this Haskap until start().
    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        from harness.crews import hooks

        hooks.unregister(self)
        t, self.transport = self.transport, None
        if t is not None:
            t.stop()
        if self._worker is not None:
            self._worker.join(5)
            self._worker = None

    # Wakes the delivery worker.
    def kick(self) -> None:
        self._wake.set()

    # Returns: How others reach this Haskap now ({"id", "relay", "addrs"}), or None when off.
    def addr(self) -> dict | None:
        return self.transport.addr() if self.transport is not None else None

    # Returns: ``peer``'s answer to ``msg``.
    # Errors: store.CrewsError when Crews is off; transport.Unreachable.
    def send(self, peer: str, msg: dict, body: Path | None = None,
             seconds: float | None = None) -> dict:
        if self.transport is None:
            raise store.CrewsError("Crews is off on this Haskap.")
        out = self.transport.send(peer, _without_secrets(msg), body, seconds)
        self._reached(peer)
        return out

    # ``peer`` could not be reached now: tried again later, the wait growing with each miss.
    def _unreached(self, peer: str) -> None:
        now = self.clock()
        last = self.unreachable.get(peer)
        if last is None or now - last >= RETRY:
            self._misses[peer] = self._misses.get(peer, 0) + 1
        self.unreachable[peer] = now

    def _reached(self, peer: str) -> None:
        self.unreachable.pop(peer, None)
        self._misses.pop(peer, None)

    # Returns: Whether ``peer`` is due to be tried (never missed, or its wait is over: none
    #   after one miss, then RETRY doubling up to RETRY_MOST).
    def _due(self, peer: str) -> bool:
        since = self.unreachable.get(peer)
        n = self._misses.get(peer, 0)
        if since is None or n <= 1:
            return True
        return self.clock() - since >= min(RETRY * 2 ** (n - 2), RETRY_MOST)

    # Returns: ``peer``'s answer, or raises store.CrewsError with their refusal.
    def ask(self, peer: str, msg: dict, body: Path | None = None,
            seconds: float | None = None) -> dict:
        try:
            out = self.send(peer, msg, body, seconds)
        except transport.Unreachable as exc:
            raise store.CrewsError(str(exc)) from None
        if out.get("ok") is False:
            raise store.CrewsError(refused(out.get("error"), out.get("say")))
        return out

    # ------------------------------------------------------------------ who may ask

    # Returns: "trusted", "crew", "adding" or "" for a connection from ``peer``.
    def authorize(self, peer: str) -> str:
        if not store.ID.match(peer or "") or peer == self.place.my_id():
            return ""
        if self.place.person(peer) is not None:
            return "trusted"
        if any(self._shares_crew(peer, cid) for cid in self.place.crew_ids()):
            return "crew"
        if any(i["lead"] == peer and self.clock() < i["until"] for i in self.intros.values()):
            return "crew"
        # (The host of a crew you said Join to, with its invite.)
        if any(r["joining"] and r["host"] == peer for r in self.place.invites()):
            return "crew"
        with self.addings.mu:
            open_ = any((a.side == "inviter" and a.state == "waiting")
                        or (a.other_id == peer and a.state == "opened")
                        for a in self.addings.items.values())
        return "adding" if open_ else ""

    # Returns: Whether ``peer`` and you are both in crew ``cid`` as this Haskap knows it, and
    #   this Haskap should hear from them in it (the host hears every member, and those asked
    #   to join, with their yes or no; a member hears the host).
    def _shares_crew(self, peer: str, cid: str) -> bool:
        doc = self.place.crew_doc(cid)
        if not doc or doc.get("state") != "open":
            return False
        if doc.get("role") == "host":
            return crew_mod.member(doc, peer) is not None or peer in (doc.get("asked") or {})
        return doc.get("host") == peer

    # Returns: (whether teammate ``peer``'s message in crew ``cid`` may start a Haskap turn now,
    #   counting it when it may; whether this is the first refusal of this window, to be said).
    def turn_allowed(self, cid: str, peer: str) -> tuple[bool, bool]:
        now = self.clock()
        key = (cid, peer)
        with self.mu:
            q = self._turns.setdefault(key, collections.deque())
            while q and now - q[0] > self.TURN_WINDOW:
                q.popleft()
            if len(q) < self.TURNS_MOST:
                q.append(now)
                return True, False
            first = now - self._turns_refused.get(key, -self.TURN_WINDOW) >= self.TURN_WINDOW
            if first:
                self._turns_refused[key] = now
            return False, first

    # Returns: The answer to ``msg`` from ``peer``.
    def handle(self, peer: str, how: str, msg: dict, body: Path | None) -> dict:
        # (They reached this Haskap: they are up, so whatever waits for them is due again.)
        if peer in self.unreachable:
            self._reached(peer)
        fn = self.handlers.get(msg["t"])
        if fn is None:
            raise wire.BadMessage(f"{msg['t']} is not something this Haskap does")
        return _without_secrets(fn(peer, how, msg, body))

    # ------------------------------------------------------------------ adding a person

    # Returns: {"link", "adding"} for a new one-time link of yours.
    # Errors: store.CrewsError when Crews is off or too many links wait.
    def make_link(self) -> dict:
        if self.transport is None:
            raise store.CrewsError("Turn Crews on first.")
        a, secret = self.addings.make_link()
        here = self.transport.addr()
        link = invite.link_text(inviter=here["id"], relay=here["relay"], addrs=here["addrs"],
                                secret=secret, expires=a.expires, name=self.me["name"])
        return {"link": link, "adding": a.view(self.clock())}

    # Opens a link someone sent you: reaches their Haskap and shows the emoji.
    # Returns: The adding's view.
    # Errors: store.CrewsError in the person's words.
    def open_link(self, text: str) -> dict:
        if self.transport is None:
            raise store.CrewsError("Turn Crews on first.")
        link = invite.read_link(text, self.clock())
        if link.id == self.place.my_id():
            raise store.CrewsError("That is your own link: send it to the person you are adding.")
        a = self.addings.joining(link)
        self.transport.hint(link.id, link.relay, link.addrs)
        try:
            # (Its commitment to its nonce, not the nonce: revealed once theirs is here.)
            out = self.send(link.id, {"t": "add.open", "secret": invite._b64(link.secret),
                                      "name": self.me["name"],
                                      "commit": invite.commitment(a.nonce)})
        except transport.Unreachable as exc:
            self.addings.fail(a.id, str(exc))
            raise store.CrewsError("{name}'s Haskap could not be reached, or no longer takes this "
                                   "link (a link works once). Check Crews is on there, or ask "
                                   "for a new link.", name=link.name) from None
        if out.get("ok") is False:
            err = _their_error(out, saying("Their Haskap refused the link."))
            self.addings.fail(a.id, err.say)
            raise err
        try:
            a.other_name = store.clean_name(out.get("name"))
        except store.CrewsError:
            pass
        theirs = _nonce(out.get("nonce"))
        if theirs is None:
            older = saying("Their Haskap is another version. Both of you need the latest Haskap "
                           "to add each other: update, then make a new link.")
            self.addings.fail(a.id, older)
            raise store.CrewsError(older)
        try:
            back = self.send(link.id, {"t": "add.reveal", "nonce": invite._b64(a.nonce)})
        except transport.Unreachable:
            self.addings.fail(a.id, saying("Their Haskap could not be reached."))
            raise store.CrewsError("{name}'s Haskap could not be reached. Start again with a new "
                                   "link.", name=a.other_name) from None
        if back.get("ok") is False:
            err = _their_error(back, saying("Their Haskap ended the adding."))
            self.addings.fail(a.id, err.say)
            raise err
        return self.addings.joined(a.id, self.place.my_id(), theirs).view(self.clock())

    # "They match" on your side of adding ``aid``.
    # Returns: The adding's view (done once both pressed it: the person is added).
    def match(self, aid: str) -> dict:
        a = self.addings.get(aid)
        if a.state != "opened":
            if a.state == "waiting":
                raise store.CrewsError("Wait for the link to be opened first.")
            raise store.CrewsError("That adding has ended.")
        try:
            out = self.send(a.other_id, {"t": "add.match"})
        except transport.Unreachable:
            raise store.CrewsError("{name}'s Haskap could not be reached. Try again.",
                                   name=a.other_name) from None
        if out.get("ok") is False:
            err = _their_error(out, saying("They ended it."))
            self.addings.fail(aid, err.say)
            raise err
        completed = False
        if out.get("done") is True:
            completed = self.addings.confirm(aid, here=False)
        if not completed and self.addings.get(aid).state == "opened":
            completed = self.addings.confirm(aid, here=True)
        if completed:
            self._added(a.other_id, a.other_name)
        return self.addings.get(aid).view(self.clock())

    # The person ``pid`` was added: kept, and told how to reach this Haskap.
    def _added(self, pid: str, name: str) -> None:
        self.place.add_person(pid, name)
        threading.Thread(target=self.hello, args=(pid,), daemon=True, name="crews-hello").start()
        self.kick()

    # "They're different" (or Cancel) on your side of adding ``aid``: it ends on both sides.
    def different(self, aid: str, why: str = "") -> dict:
        a = self.addings.get(aid)
        self.addings.fail(aid, why or saying("You said the emoji were different, so no one was "
                                             "added. Start again with a new link."))
        if a.other_id and a.state != "done":
            with contextlib.suppress(Exception):
                self.send(a.other_id, {"t": "add.different"}, seconds=5)
        return self.addings.get(aid).view(self.clock())

    def _adding_with(self, peer: str):
        with self.addings.mu:
            return next((a for a in self.addings.items.values()
                         if a.other_id == peer and a.state == "opened"), None)

    def _h_add_open(self, peer, how, msg, body):
        secret_text = wire.token(msg, "secret", r"[A-Za-z0-9_-]{20,24}")
        name = wire.text(msg, "name", 200, "")
        # (A Haskap that sends no commitment is an older one: its emoji could be searched for.)
        if not isinstance(msg.get("commit"), str) \
                or not re.fullmatch(r"[0-9a-f]{64}", msg["commit"]):
            return {"t": "add.refused", "ok": False,
                    "error": "Your Haskap is another version. Both of you need the latest "
                             "Haskap to add each other: update, then ask for a new link."}
        try:
            a = self.addings.opened(peer, invite._unb64(secret_text), name, self.place.my_id(),
                                    msg["commit"])
        except store.CrewsError as exc:
            return {"t": "add.refused", "ok": False, "error": str(exc)}
        return {"t": "add.opened", "ok": True, "name": self.me["name"],
                "nonce": invite._b64(a.nonce)}

    def _h_add_reveal(self, peer, how, msg, body):
        nonce = _nonce(msg.get("nonce"))
        if nonce is None:
            return {"t": "add.refused", "ok": False, "error": "That check is not one Haskap "
                                                                "accepts."}
        try:
            self.addings.revealed(peer, nonce, self.place.my_id())
        except store.CrewsError as exc:
            return {"t": "add.refused", "ok": False, "error": str(exc)}
        return {"t": "add.revealed", "ok": True}

    def _h_add_match(self, peer, how, msg, body):
        a = self._adding_with(peer)
        if a is None:
            return {"t": "add.refused", "ok": False, "error": "That adding has ended."}
        done = self.addings.confirm(a.id, here=False)
        if done:
            self._added(a.other_id, a.other_name)
        return {"t": "add.matched", "ok": True, "done": a.confirmed_here}

    def _h_add_different(self, peer, how, msg, body):
        a = self._adding_with(peer)
        if a is not None:
            self.addings.fail(a.id, f"{a.other_name} said the emoji were different, so no one "
                                    "was added. Start again with a new link.")
        return {"t": "ok", "ok": True}

    # ------------------------------------------------------------------ hello

    # Returns: What this Haskap says of itself.
    def hello_body(self) -> dict:
        caps = {}
        with contextlib.suppress(Exception):
            caps = self.capabilities() or {}
        here = self.addr() or {}
        return {"name": self.me["name"], "can": caps.get("can") or [],
                "connections": caps.get("connections") or [],
                "limits": caps.get("limits") or {}, "relay": here.get("relay", ""),
                "addrs": here.get("addrs", [])}

    def _h_hello(self, peer, how, msg, body):
        self._note_peer(peer, msg)
        self.kick()
        return {"t": "hello", "ok": True, **self.hello_body()}

    def _note_peer(self, peer: str, msg: dict) -> None:
        # (What they say they have reaches the planner's crew note: only names of the shapes
        # an entry id and a connection have, nothing else.)
        can = [c for c in wire.items(msg, "can", 2000, []) if isinstance(c, str)
               and ENTRY_ID.fullmatch(c)]
        conns = [c for c in wire.items(msg, "connections", 50, []) if isinstance(c, str)
                 and CONNECTION.fullmatch(c)]
        limits = msg.get("limits") if isinstance(msg.get("limits"), dict) else {}
        info = {"name": store.plain_text(wire.text(msg, "name", 200, ""))[:200],
                "can": can, "connections": conns,
                "limits": {k: v for k, v in list(limits.items())[:100]
                           if isinstance(k, str) and ENTRY_ID.fullmatch(k)
                           and isinstance(v, dict)},
                "at": self.clock()}
        relay, addrs = msg.get("relay"), msg.get("addrs")
        if isinstance(relay, str) and isinstance(addrs, list):
            addrs = [a for a in addrs[:8] if isinstance(a, str) and len(a) <= 64]
            if self.transport is not None:
                self.transport.hint(peer, relay[:300], addrs)
            with contextlib.suppress(store.CrewsError, OSError):
                self.place.note_address(peer, relay[:300], addrs)
        self.peers[peer] = info

    # Says hello to ``peer`` and notes what they said of themselves.
    # Returns: Their hello, or None when they could not be reached.
    def hello(self, peer: str) -> dict | None:
        try:
            out = self.send(peer, {"t": "hello", **self.hello_body()}, seconds=10)
        except (transport.Unreachable, store.CrewsError):
            return None
        if out.get("ok") is not False:
            with contextlib.suppress(wire.BadMessage):
                self._note_peer(peer, out)
        return out

    # ------------------------------------------------------------------ crews: reading

    def _crew(self, cid: str) -> dict:
        doc = self.place.crew_doc(cid)
        if doc is None:
            raise store.CrewsError("This Haskap is not in that crew.")
        return doc

    # Returns: Crew ``cid`` as the page shows it.
    def crew_view(self, cid: str) -> dict:
        doc = self._crew(cid)
        me = self.place.my_id()
        people = {p["id"] for p in self.place.people()}
        out = crew_mod.public(doc)
        out.update(role=doc.get("role"), state=doc.get("state"),
                   conversation=doc.get("conversation"), you=me,
                   lead_is_you=doc.get("lead") == me, host_is_you=doc.get("host") == me,
                   rules_view=crew_rules.view(doc.get("rules") or {}),
                   may_add=crew_mod.may(doc, me, "add_people"),
                   may_pause_all=crew_mod.may(doc, me, "pause_all"),
                   outbox=len(doc.get("outbox") or []),
                   removed=bool(doc.get("removed")), leaving=bool(doc.get("leaving")),
                   # Your Crew work mode here (held to the crew's most automatic), the steps
                   # offered to you, and the yes the plan's version waits for.
                   work_mode=self.runs.mode_of(doc),
                   # Why it is Ask now, when it went back to Ask for inactivity (_ask_if_idle).
                   mode_lowered=tr("Your Crew work went back to Ask after {n} days with no "
                                   "activity.", n=round(IDLE_ASK / 86400))
                   if doc.get("mode_lowered_at") else "",
                   work_modes=[{"key": k, "words": crew_rules.words_shown("max_auto", k),
                                "says": tr_known(crew_rules.MODE_SAYS[k]),
                                "allowed": crew_rules.capped(k, doc.get("rules") or {}) == k}
                               for k in crew_rules.MODES],
                   offers=self.runs.offers_view(doc["id"]) if doc.get("role") == "member"
                   else [],
                   # A member's: whether this crew's plans install what their steps need here
                   # without asking. The host's: the steps waiting for their owner to start
                   # them (to install, sign in or accept), with Run it here and Give it to.
                   auto_install=bool(doc.get("auto_install")),
                   waiting=self.runs.waiting_view(doc) if doc.get("role") == "host" else [],
                   to_install=self._to_install(doc) if doc.get("role") == "member" else [],
                   # The host's: the people asked to join, waiting for their yes.
                   asked=[{"id": pid, "name": a.get("name") or pid[:8], "at": a.get("at")}
                          for pid, a in (doc.get("asked") or {}).items()]
                   if doc.get("role") == "host" else [])
        votes = doc.get("votes") or crew_mod.NO_VOTES
        names = {m["id"]: m["name"] for m in doc.get("members") or []}
        out["vote"] = {"version": votes.get("version") or 0,
                       "needed": [names.get(p, p[:8]) for p in votes.get("needed") or []],
                       "yes": [names.get(p, p[:8]) for p in votes.get("yes") or []],
                       "waiting": [names.get(p, p[:8]) for p in votes.get("needed") or []
                                   if p not in (votes.get("yes") or [])
                                   and p != doc.get("host")],
                       "yours": me in (votes.get("needed") or []) and me != doc.get("host"),
                       "said": me in (votes.get("yes") or [])}
        for m in out["members"]:
            m["you"] = m["id"] == me
            m["yours"] = m["id"] in people
            m["lead"] = m["id"] == doc.get("lead")
            m["host"] = m["id"] == doc.get("host")
            m["reachable"] = m["id"] == me or m["id"] not in self.unreachable
        return out

    # Returns: Every crew this Haskap is in, newest first.
    # Returns: The entries this Haskap's steps in crew ``doc``'s current plan need and that are
    #   not installed here: [{"n" (the first step), "entry", "name"}], each entry once.
    def _to_install(self, doc: dict) -> list[dict]:
        from harness.crews import planning, runs

        try:
            conv = chat._read(self.conversations, doc["conversation"])
        except (OSError, ValueError):
            return []
        plan = conv.get("plan") if isinstance(conv.get("plan"), list) else []
        plan = [x for x in plan if isinstance(x, dict)]
        out, seen = [], set()
        for n in planning.mine_to_install(doc, self, plan):
            s = next((x for x in plan if x.get("n") == n), {})
            # (A custom entry's version this Haskap does not have is shared with it, not
            # installed: its step's offer says so.)
            eid = capabilities.here((s.get("owner") or {}).get("entry") or s.get("entry"))
            if eid and eid not in seen:
                seen.add(eid)
                out.append({"n": n, "entry": eid, "name": runs._entry_name(eid)})
        return out

    def crews(self) -> list[dict]:
        out = []
        for cid in self.place.crew_ids():
            try:
                out.append(self.crew_view(cid))
            except store.CrewsError:
                # (Its record could not be read: listed as damaged, never left out quietly.)
                if self.place.crew_path(cid).exists():
                    out.append({"id": cid, "damaged": True, "name": "", "members": [],
                                "state": "damaged"})
            except Exception:  # noqa: BLE001 - one crew's trouble never hides the others
                _log.exception("crews: showing %s", cid)
                out.append({"id": cid, "damaged": True, "name": "", "members": [],
                            "state": "damaged"})
        return out

    # Returns: The crew whose conversation on this Haskap is ``conv_id``, or None.
    def crew_of_conversation(self, conv_id: str) -> dict | None:
        for cid in self.place.crew_ids():
            doc = self.place.crew_doc(cid)
            if doc and doc.get("conversation") == conv_id:
                return doc
        return None

    # ------------------------------------------------------------------ crews: the host

    # Makes conversation ``conv_id`` (yours, with Haskap) a crew named ``name`` with your
    #   defaults' rules; you host and lead it.
    # Returns: The crew's view.
    def start_crew(self, conv_id: str, name: str) -> dict:
        if not self.place.me()["on"]:
            raise store.CrewsError("Turn Crews on first (Settings, Crews).")
        conv = chat._read(self.conversations, conv_id)
        if (conv.get("crew") or {}).get("role") == "member":
            raise store.CrewsError("This is a crew someone else hosts.")
        if self.crew_of_conversation(conv_id) is not None:
            raise store.CrewsError("This conversation is already a crew's.")
        mark = conv.get("crew") if isinstance(conv.get("crew"), dict) else {}
        mark_id = str(mark.get("id") or "")
        if crew_mod._CREW_ID.match(mark_id) and self.place.crew_path(mark_id).exists() \
                and self.place.crew_doc(mark_id) is None:
            raise store.CrewsError("This conversation's crew record could not be read, so it "
                                   "is not made a new crew. Its file is in Haskap's crews "
                                   "folder.")
        defaults = crew_rules.defaults(self.place.root)["rules"]
        doc = crew_mod.new(self.me, name, defaults, conv_id)
        with self.mu:
            self.place.write_crew(doc)
        chat.mark(self.conversations, conv_id, doc["id"], "host", doc["name"])
        return self.crew_view(doc["id"])

    # Numbers ``events`` as crew ``doc``'s next ones (its lock held), keeps them for members
    #   who miss them, and wakes the worker.
    def _emit(self, doc: dict, events: list[dict]) -> None:
        if not events:
            return
        q = self.recent.setdefault(doc["id"], collections.deque(maxlen=RECENT))
        if any(counts(ev) for ev in events):
            doc["active_at"] = self.clock()
        for ev in events:
            doc["seq"] = int(doc.get("seq") or 0) + 1
            ev["seq"] = doc["seq"]
            q.append(ev)
        self.kick()

    # A crew conversation hosted here was saved: what changed in it goes to every member.
    def conversation_saved(self, cid: str, conv: dict) -> None:
        with self.mu:
            doc = self.place.crew_doc(cid)
            if not doc or doc.get("role") != "host" or doc.get("state") != "open":
                return
            events, prints, cfp = crew_mod.changes(doc, conv, self.me)
            # A new plan version waits for the yes the crew's rule asks (harness.crews.runs).
            if self.runs.update_votes(doc, conv):
                events.append({"k": "members", "crew": crew_mod.public(doc)})
            if not events:
                return
            doc["fingerprints"], doc["conv_fingerprint"] = prints, cfp
            self._emit(doc, events)
            self.place.write_crew(doc)

    # Says ``line`` in the host's conversation as a quiet crew line (who joined, a rule that
    #   changed), which reaches every member with the conversation: a saying (harness.ui.words
    #   .saying), kept as its English and as the saying, so each member's Haskap shows it in its
    #   person's language (harness.haskap_agents.conversation's view).
    def _crew_line(self, doc: dict, line) -> None:
        fn = _line_adder(line, self.clock())
        with contextlib.suppress(Exception):
            chat.edit(self.conversations, doc["conversation"], fn)

    # Brings ``pid`` into crew ``cid``. On its host: they must be one of your people (or
    #   brought by a member, ``via``). On a member's Haskap: the crew's rules must let you;
    #   they must be one of your people; your Haskap introduces them and asks the host.
    # Returns: The crew's view.
    def bring(self, cid: str, pid: str) -> dict:
        doc = self._crew(cid)
        me = self.place.my_id()
        if doc.get("state") != "open":
            raise store.CrewsError("This crew has ended.")
        if not crew_mod.may(doc, me, "add_people"):
            raise store.CrewsError("In this crew only the lead brings people in.")
        person = self.place.person(pid)
        if person is None:
            raise store.CrewsError("Add them in Settings, Crews first: only people you added can "
                                   "be brought in.")
        if crew_mod.member(doc, pid) is not None:
            return self.crew_view(cid)
        if doc.get("role") == "host":
            self._host_bring(cid, {"id": pid, "name": person["name"]}, via="")
            return self.crew_view(cid)
        host = doc["host"]
        self.ask(pid, {"t": "crew.introduce", "crew": {"id": cid, "name": doc["name"]},
                       "host": {"id": host, "name": self._name_in(doc, host)}})
        self.ask(host, {"t": "crew.bring", "crew": cid,
                        "person": {"id": pid, "name": person["name"]}})
        return self.crew_view(cid)

    def _name_in(self, doc: dict, pid: str) -> str:
        m = crew_mod.member(doc, pid)
        return m["name"] if m else pid[:8]

    # On the host: asks ``person``'s Haskap first (its person may say yes before joining a
    #   crew: Settings, Crews, "Ask before joining a crew"), then adds them to crew ``cid`` and
    #   sends them its invite; or, when they are to say yes first, keeps them as asked (not a
    #   member, so nothing waits for them) until crew.accept. ``asked``: they said yes already.
    def _host_bring(self, cid: str, person: dict, via: str, asked: bool = False) -> None:
        if not asked:
            doc = self._crew(cid)
            try:
                out = self.send(person["id"], {
                    "t": "crew.ask", "crew": {"id": cid, "name": doc["name"]},
                    "host": {"id": self.place.my_id(), "name": self.me["name"]}, "via": via},
                    seconds=10)
            except transport.Unreachable:
                # (Added as before; their Haskap asks its person when the invite arrives.)
                self._host_add(cid, person, via)
                self._unreached(person["id"])
                return
            if out.get("waiting") is True:
                with self.mu:
                    doc = self._crew(cid)
                    doc.setdefault("asked", {})[person["id"]] = {
                        "name": person["name"], "via": via, "at": self.clock()}
                    self.place.write_crew(doc)
                self._crew_line(doc, saying("{name} was asked to join {crew}: they're in once "
                                            "they say yes.", name=person["name"],
                                            crew=doc["name"]))
                return
        doc = self._host_add(cid, person, via)
        try:
            self.send(person["id"], {"t": "crew.invite", "crew": crew_mod.public(doc),
                                     "via": via})
        except transport.Unreachable:
            # They get it with the crew's next delivery (the worker sends a snapshot).
            self._unreached(person["id"])

    # On the host: adds ``person`` to crew ``cid`` and says so in its conversation.
    # Returns: The crew's record.
    def _host_add(self, cid: str, person: dict, via: str) -> dict:
        with self.mu:
            doc = self._crew(cid)
            (doc.get("asked") or {}).pop(person["id"], None)
            crew_mod.add_member(doc, person)
            doc.setdefault("sent", {})[person["id"]] = 0
            self._emit(doc, [{"k": "members", "crew": crew_mod.public(doc)}])
            self.place.write_crew(doc)
        self._crew_line(doc, saying("{name} joined {crew} (brought in by {by}).",
                                    name=person["name"], crew=doc["name"],
                                    by=self._name_in(doc, via)) if via else
                        saying("{name} joined {crew}.", name=person["name"], crew=doc["name"]))
        return doc

    # On the host: someone asked to join said yes (Join on their Haskap).
    def _h_accept(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        with self.mu:
            doc = self._crew(cid)
            if doc.get("role") != "host":
                raise store.CrewRefused("this Haskap does not host that crew")
            if doc.get("state") != "open":
                raise store.CrewRefused("that crew has ended")
            if crew_mod.member(doc, peer) is not None:
                # (Already in: the crew is sent to them again.)
                doc.setdefault("sent", {})[peer] = 0
                self.place.write_crew(doc)
                self.kick()
                return {"t": "ok", "ok": True}
            asked = (doc.get("asked") or {}).get(peer)
            if asked is None:
                raise store.CrewRefused("you were not asked to join that crew")
        person = {"id": peer, "name": asked.get("name") or peer[:8]}
        self._host_add(cid, person, asked.get("via") or "")
        self.kick()
        return {"t": "ok", "ok": True}

    # On the host: someone asked to join said no (Decline on their Haskap).
    def _h_decline(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        with self.mu:
            doc = self._crew(cid)
            if doc.get("role") != "host":
                raise store.CrewRefused("this Haskap does not host that crew")
            asked = (doc.get("asked") or {}).pop(peer, None)
            name = (asked or {}).get("name") or self._name_in(doc, peer)
            # (Added already, when their Haskap could not be asked first: taken out again.)
            out = self._take_out(doc, peer)
            if asked is None and not out:
                return {"t": "ok", "ok": True}
            self.place.write_crew(doc)
        self._crew_line(doc, saying("{name} said no to joining {crew}.", name=name,
                                    crew=doc["name"]))
        if out:
            self._gone(cid, peer, name)
        return {"t": "ok", "ok": True}

    # On a person's Haskap: a crew's host asks whether they join now. With "Ask before joining
    #   a crew" on, the invite waits for their Join or Decline (the host is told "waiting").
    def _h_ask(self, peer, how, msg, body):
        raw = msg.get("crew") if isinstance(msg.get("crew"), dict) else {}
        cid = wire.token(raw, "id", r"crew-[0-9a-f]{16}")
        intro = self.intros.get(cid)
        if how != "trusted" and not (intro and intro["lead"] == peer
                                     and self.clock() < intro["until"]):
            raise store.CrewRefused("only a person you added, or a crew a person you added "
                                  "introduced you to, can bring you into a crew")
        doc = self.place.crew_doc(cid)
        if (doc and doc.get("state") == "open") or not self.place.me()["ask_first"]:
            return {"t": "ok", "ok": True, "join": True}
        host = msg.get("host") if isinstance(msg.get("host"), dict) else {}
        try:
            host_name = store.clean_name(wire.text(host, "name", 200, ""))
        except store.CrewsError:
            host_name = peer[:8]
        self.place.keep_invite({"crew": cid, "name": crew_mod.clean_name(wire.text(raw, "name", 200)),
                                "host": peer, "host_name": host_name,
                                "via": intro["via"] if intro else "", "at": self.clock()})
        return {"t": "ok", "ok": True, "waiting": True}

    # Join on an invite waiting here: tells the crew's host yes; its invite follows.
    # Returns: The invites still waiting.
    # Errors: store.CrewsError in the person's words.
    def join_invite(self, cid: str) -> list[dict]:
        row = next((r for r in self.place.invites() if r["crew"] == cid), None)
        if row is None:
            raise store.CrewsError("That invite isn't here any more.")
        self.place.keep_invite({**row, "joining": True})
        try:
            out = self.send(row["host"], {"t": "crew.accept", "crew": cid}, seconds=10)
        except transport.Unreachable:
            if row["host_name"]:
                raise store.CrewsError("{name}'s Haskap can't be reached now. Try Join again "
                                       "later.", name=row["host_name"]) from None
            raise store.CrewsError("The host's Haskap can't be reached now. Try Join again "
                                   "later.") from None
        if out.get("ok") is False:
            self.place.drop_invite(cid)
            raise store.CrewsError("{crew} can't take you now: {why}", crew=row["name"],
                                   why=refused(out.get("error"), out.get("say")))
        return self.place.invites()

    # Decline on an invite waiting here: forgets it and tells the crew's host no (when it can
    #   be reached now; otherwise the host keeps you as asked, which waits for nothing).
    # Returns: The invites still waiting.
    def decline_invite(self, cid: str) -> list[dict]:
        row = self.place.drop_invite(cid)
        if row is not None:
            with contextlib.suppress(transport.Unreachable, store.CrewsError):
                self.send(row["host"], {"t": "crew.decline", "crew": cid}, seconds=10)
        return self.place.invites()

    def _h_bring(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        doc = self._crew(cid)
        if doc.get("role") != "host":
            raise store.CrewRefused("this Haskap does not host that crew")
        if not crew_mod.may(doc, peer, "add_people"):
            raise store.CrewRefused("in this crew only the lead brings people in")
        raw = msg.get("person") if isinstance(msg.get("person"), dict) else {}
        pid = wire.token(raw, "id", store.ID.pattern)
        try:
            name = store.clean_name(wire.text(raw, "name", 200, ""))
        except store.CrewsError:
            name = pid[:8]
        if pid == self.place.my_id():
            raise store.CrewWrong("that is this crew's host")
        self._host_bring(cid, {"id": pid, "name": name}, via=peer)
        return {"t": "ok", "ok": True}

    def _h_introduce(self, peer, how, msg, body):
        if how != "trusted":
            raise store.CrewRefused("only a person you added can introduce you to a crew")
        raw = msg.get("crew") if isinstance(msg.get("crew"), dict) else {}
        cid = wire.token(raw, "id", r"crew-[0-9a-f]{16}")
        host = msg.get("host") if isinstance(msg.get("host"), dict) else {}
        hid = wire.token(host, "id", store.ID.pattern)
        now = self.clock()
        for k in [k for k, i in self.intros.items() if now >= i["until"]]:
            del self.intros[k]
        if cid not in self.intros and len(self.intros) >= MAX_INTROS:
            raise store.CrewWrong("too many introductions are waiting on this Haskap")
        self.intros[cid] = {"crew": cid, "name": crew_mod.clean_name(wire.text(raw, "name", 200)),
                            "lead": hid, "via": peer, "until": self.clock() + INTRO_SECONDS}
        return {"t": "ok", "ok": True}

    def _h_invite(self, peer, how, msg, body):
        pub = crew_mod.read_public(msg.get("crew"))
        intro = self.intros.get(pub["id"])
        # (Join said yes to this crew's host: its invite is taken however long that took.)
        pending = next((r for r in self.place.invites() if r["crew"] == pub["id"]), None)
        joining = bool(pending and pending.get("joining") and pending["host"] == peer)
        if how != "trusted" and not joining and not (intro and intro["lead"] == peer
                                                     and self.clock() < intro["until"]):
            raise store.CrewRefused("only a person you added, or a crew a person you added "
                                  "introduced you to, can bring you into a crew")
        if pub["host"] != peer:
            raise store.CrewRefused("a crew's invite comes from its host")
        me = self.place.my_id()
        if me not in {m["id"] for m in pub["members"]}:
            raise store.CrewWrong("you are not one of that crew's members")
        with self.mu:
            doc = self.place.crew_doc(pub["id"])
            if not joining and self.place.me()["ask_first"] and (
                    doc is None or (doc.get("state") != "open" and not doc.get("leaving"))):
                # (A host that did not ask first: the invite waits for Join here too.)
                host = next((m for m in pub["members"] if m["id"] == peer), {})
                self.place.keep_invite({"crew": pub["id"], "name": pub["name"], "host": peer,
                                        "host_name": host.get("name") or peer[:8],
                                        "via": intro["via"] if intro else "",
                                        "at": self.clock()})
                raise store.CrewRefused("this Haskap's person says yes before joining a crew")
            if doc is None:
                conv_id = chat.make_mirror(self.conversations, pub)
                doc = {"version": 1, "id": pub["id"], "created": self.clock(),
                       "role": "member", "conversation": conv_id, "seq": 0, "state": "open",
                       "outbox": [], "via": intro["via"] if intro
                       else pending["via"] if pending else ""}
            elif doc.get("host") != peer:
                raise store.CrewRefused("that crew has another host")
            elif doc.get("leaving"):
                # (You left it, and the host has not heard yet: it is told again now.)
                self.kick()
                raise store.CrewRefused("this Haskap left that crew")
            doc.update({k: pub[k] for k in ("name", "host", "lead", "members", "rules",
                                             "pause", "votes")})
            doc["state"] = "open"
            doc.pop("removed", None)
            self.place.write_crew(doc)
        self.intros.pop(pub["id"], None)
        if pending is not None:
            self.place.drop_invite(pub["id"])
        threading.Thread(target=self._sync_from_host, args=(pub["id"],), daemon=True,
                         name="crews-sync").start()
        return {"t": "ok", "ok": True}

    # On the host: a member asks for the whole crew again; or, with "have", says the seq they
    #   have now that the answer is applied. Only that counts as sent to them: an answer lost on
    #   the way leaves them due what it held.
    def _h_sync(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        have = wire.whole(msg, "have", 0, 2**53) if "have" in msg else None
        with self.mu:
            doc = self._crew(cid)
            if doc.get("role") != "host" or crew_mod.member(doc, peer) is None:
                raise store.CrewRefused("you are not in that crew")
            if have is not None:
                doc.setdefault("sent", {})[peer] = min(have, int(doc.get("seq") or 0))
                self.place.write_crew(doc)
                self.kick()
                return {"t": "ok", "ok": True}
            conv = chat._read(self.conversations, doc["conversation"])
            ev = crew_mod.snapshot(doc, conv, self.me)
            ev["seq"] = int(doc.get("seq") or 0)
            # The snapshot holds the conversation as it is now: what was sent is in it.
            _events, prints, cfp = crew_mod.changes(doc, conv, self.me)
            if not doc.get("fingerprints"):
                doc["fingerprints"], doc["conv_fingerprint"] = prints, cfp
                self.place.write_crew(doc)
        from harness.record import redaction

        ev = crew_mod.as_sent(ev, redaction.cleaning())
        return {"t": "crew.events", "ok": True, "crew": cid, "events": [crew_mod.fit(ev)]}

    def _h_say(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        mid = wire.token(msg, "mid", r"[0-9a-f]{16}")
        text = wire.text(msg, "text", 20_000).strip()
        if not text:
            raise store.CrewWrong("say something")
        # (The ids taken are kept with the crew, under its lock: a message sent again, even
        # after this Haskap restarted, is said once.)
        with self.mu:
            doc = self._crew(cid)
            if doc.get("role") != "host" or crew_mod.member(doc, peer) is None \
                    or doc.get("state") != "open":
                raise store.CrewRefused("you are not in that crew")
            seen = list(doc.get("said_mids") or [])
            if mid in seen or mid in self.seen_mids.get(cid, ()):
                return {"t": "ok", "ok": True, "repeated": True}
            doc["said_mids"] = [*seen, mid][-SEEN_MIDS:]
            self.place.write_crew(doc)
            self.seen_mids.setdefault(cid, collections.deque(maxlen=SEEN_MIDS)).append(mid)
        name = self._name_in(doc, peer)
        threading.Thread(target=self._teammate_says, args=(doc, peer, name, text, mid),
                         daemon=True, name="crews-say").start()
        return {"t": "ok", "ok": True}

    # On the host: ``peer`` said ``text`` in crew ``doc``'s conversation.
    def _teammate_says(self, doc: dict, peer: str, name: str, text: str, mid: str) -> None:
        from harness.crews import hooks

        self._translate_soon(doc["conversation"])
        try:
            hooks.teammate_says(self, doc, peer, name, text, mid)
        except Exception:  # noqa: BLE001 - a turn that failed is said in the conversation
            _log.exception("crews: a teammate's message could not be taken")

    # Has crew conversation ``conv``'s new messages translated for this person in the background
    #   (harness.crews.translate; nothing when they keep it off).
    def _translate_soon(self, conv: str) -> None:
        from harness.crews import translate

        with contextlib.suppress(Exception):
            translate.soon(self.conversations, conv, self.place.my_id)

    def _h_leave(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        with self.mu:
            doc = self._crew(cid)
            if doc.get("role") != "host":
                raise store.CrewRefused("this Haskap does not host that crew")
            name = self._name_in(doc, peer)
            if not self._take_out(doc, peer):
                return {"t": "ok", "ok": True}
            self.place.write_crew(doc)
        self._crew_line(doc, saying("{name} left {crew}.", name=name, crew=doc["name"]))
        self._gone(cid, peer, name)
        return {"t": "ok", "ok": True}

    # On the host (its lock held): takes ``pid`` out of crew ``doc`` (the lead goes back to
    #   the host when it was theirs; their yes no longer waited for), emitting the change.
    # Returns: Whether they were in it.
    def _take_out(self, doc: dict, pid: str) -> bool:
        if crew_mod.member(doc, pid) is None or pid == doc.get("host"):
            return False
        if pid == doc.get("lead"):
            doc["lead"] = doc["host"]
        crew_mod.remove_member(doc, pid)
        votes = doc.get("votes")
        if isinstance(votes, dict):
            for key in ("needed", "yes"):
                votes[key] = [x for x in votes.get(key) or [] if x != pid]
        self._emit(doc, [{"k": "members", "crew": crew_mod.public(doc)}])
        return True

    # On the host: ``pid`` is no longer in crew ``cid``: their steps go on as the crew's rule
    #   for a step that waited too long says (harness.crews.runs).
    def _gone(self, cid: str, pid: str, name: str) -> None:
        for ext in self.extensions:
            fn = getattr(ext, "member_gone", None)
            if fn is not None:
                try:
                    fn(cid, pid, name)
                except Exception:  # noqa: BLE001 - the rest still goes on
                    _log.exception("crews: %s's steps in %s", pid[:8], cid)
        self.kick()

    # Takes ``pid`` out of crew ``cid`` (its lead may; on a member's Haskap the host is asked).
    #   Their Haskap is told, and gets nothing more of the crew.
    # Returns: The crew's view.
    def remove_from_crew(self, cid: str, pid: str) -> dict:
        doc = self._crew(cid)
        me = self.place.my_id()
        if doc.get("state") != "open":
            raise store.CrewsError("This crew is no longer open.")
        if doc.get("lead") != me:
            raise store.CrewsError("Only the crew's lead takes someone out of it.")
        if pid == doc.get("host"):
            raise store.CrewsError("The crew's conversation is on its host's Haskap: they end "
                                   "the crew instead.")
        if pid == me:
            raise store.CrewsError("To go, leave the crew instead.")
        if crew_mod.member(doc, pid) is None:
            raise store.CrewsError("That person is not in the crew.")
        if doc.get("role") == "host":
            self._host_remove(cid, pid, me)
        else:
            self.ask(doc["host"], {"t": "crew.remove", "crew": cid, "who": pid})
        return self.crew_view(cid)

    def _host_remove(self, cid: str, pid: str, by: str, why: str = "") -> None:
        with self.mu:
            doc = self._crew(cid)
            if doc.get("role") != "host" or doc.get("state") != "open":
                raise store.CrewRefused("this Haskap does not host that crew")
            if by != doc["host"] and doc.get("lead") != by:
                raise store.CrewRefused("only the crew's lead takes someone out of it")
            if pid == doc["host"]:
                raise store.CrewWrong("the host cannot be taken out of their own crew")
            name = self._name_in(doc, pid)
            if not self._take_out(doc, pid):
                return
            tell = [x for x in doc.get("tell_removed") or [] if x != pid]
            doc["tell_removed"] = [*tell, pid][-50:]
            self.place.write_crew(doc)
        self._crew_line(doc, why or saying("{by} took {name} out of {crew}.",
                                           by=self._name_in(doc, by), name=name,
                                           crew=doc["name"]))
        self._gone(cid, pid, name)

    def _h_remove(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        who = wire.token(msg, "who", store.ID.pattern)
        doc = self._crew(cid)
        if crew_mod.member(doc, peer) is None:
            raise store.CrewRefused("you are not in that crew")
        self._host_remove(cid, who, peer)
        return {"t": "ok", "ok": True}

    # On the host: tells each Haskap taken out of crew ``doc`` (and not told yet) that it is
    #   out; one not reached is told on a later round.
    def _tell_removed(self, doc: dict) -> None:
        for pid in list(doc.get("tell_removed") or []):
            if not self._due(pid):
                continue
            try:
                self.send(pid, {"t": "crew.removed", "crew": doc["id"]}, seconds=20)
            except transport.Unreachable:
                self._unreached(pid)
                continue
            except store.CrewsError:
                pass
            with self.mu:
                fresh = self.place.crew_doc(doc["id"])
                if fresh:
                    fresh["tell_removed"] = [x for x in fresh.get("tell_removed") or []
                                             if x != pid]
                    self.place.write_crew(fresh)

    def _h_removed(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        with self.mu:
            doc = self._crew(cid)
            if doc.get("host") != peer or doc.get("role") != "member":
                raise store.CrewRefused("only the crew's host says that")
            # (Out already, by the members event that left them out: still said, once. One
            # that left on its own, or ended, stays as it is.)
            if doc.get("removed") or doc.get("leaving") or doc.get("left_at") \
                    or doc.get("state") == "ended":
                return {"t": "ok", "ok": True}
            doc["state"] = "left"
            doc["removed"] = True
            self.place.write_crew(doc)
        self._mirror_line(doc, saying("You were taken out of {crew}.", crew=doc["name"])
                          if doc.get("name") else saying("You were taken out of this crew."))
        self._stop_mine(cid, "you were taken out of the crew")
        return {"t": "ok", "ok": True}

    # On a member's Haskap: says ``line`` (a saying) in crew ``doc``'s mirror as a crew line
    #   (never sent).
    def _mirror_line(self, doc: dict, line) -> None:
        fn = _line_adder(line, self.clock())
        with contextlib.suppress(Exception):
            chat.edit(self.conversations, doc["conversation"], fn)

    # On a member's Haskap: this Haskap's steps of crew ``cid`` stop (``why``).
    def _stop_mine(self, cid: str, why: str) -> None:
        for ext in self.extensions:
            fn = getattr(ext, "stop_mine", None)
            if fn is not None:
                try:
                    fn(cid, why)
                except Exception:  # noqa: BLE001 - leaving still goes on
                    _log.exception("crews: stopping this Haskap's steps of %s", cid)

    # Ends crew ``cid`` (its host's Haskap): everyone's copy says it ended, the steps offered to
    #   teammates are taken back, and nothing more is sent but that. The conversation stays,
    #   yours alone again.
    # Returns: The crew's view.
    # line: what the conversation says (a saying); who ended it when not given.
    def end_crew(self, cid: str, line=None) -> dict:
        doc = self._crew(cid)
        if doc.get("role") != "host":
            raise store.CrewsError("Only its host's Haskap ends a crew: leave it instead.")
        if doc.get("state") == "ended":
            return self.crew_view(cid)
        self._crew_line(doc, line or saying("{name} ended {crew}.", name=self.me["name"],
                                            crew=doc["name"]))
        with self.mu:
            doc = self._crew(cid)
            doc["state"] = "ended"
            self._emit(doc, [{"k": "ended"}])
            self.place.write_crew(doc)
        for ext in self.extensions:
            fn = getattr(ext, "crew_ended", None)
            if fn is not None:
                try:
                    fn(cid)
                except Exception:  # noqa: BLE001 - ending still goes on
                    _log.exception("crews: taking back the steps of %s", cid)
        self.kick()
        return self.crew_view(cid)

    # ------------------------------------------------------------------ rules, lead, pause

    # Changes crew ``cid``'s rules (only its lead may).
    # Returns: The crew's view.
    def set_rules(self, cid: str, changes: dict) -> dict:
        doc = self._crew(cid)
        me = self.place.my_id()
        if doc.get("lead") != me:
            raise store.CrewsError("Only the crew's lead changes its rules.")
        if doc.get("role") == "host":
            self._host_rules(cid, changes, me)
        else:
            try:
                crew_rules.changed(doc.get("rules") or {}, changes)    # checked here first
            except ValueError as exc:
                raise store.CrewsError(store.saying_of(exc)) from None
            self.ask(doc["host"], {"t": "crew.rules", "crew": cid, "changes": changes})
        return self.crew_view(cid)

    def _host_rules(self, cid: str, changes, by: str) -> None:
        with self.mu:
            doc = self._crew(cid)
            if doc.get("lead") != by:
                raise store.CrewRefused("only the crew's lead changes its rules")
            old = dict(doc.get("rules") or {})
            try:
                doc["rules"] = crew_rules.changed(old, changes)
            except ValueError as exc:
                raise store.CrewsError(store.saying_of(exc)) from None
            lines = crew_rules.change_lines(old, doc["rules"])
            if not lines:
                return
            self._emit(doc, [{"k": "rules", "crew": crew_mod.public(doc)}])
            self.place.write_crew(doc)
        self._crew_line(doc, saying("{name} changed the crew's rules: {changes}",
                                    name=self._name_in(doc, by), changes=lines))

    def _h_rules(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        changes = msg.get("changes")
        if not isinstance(changes, dict) or len(changes) > len(crew_rules.RULES):
            raise wire.BadMessage("changes must be an object of rules")
        try:
            self._host_rules(cid, changes, peer)
        except store.CrewsError as exc:
            raise store.CrewWrong(str(exc)) from None
        return {"t": "ok", "ok": True}

    # Hands crew ``cid``'s lead to member ``pid`` (only its lead may).
    def hand_over(self, cid: str, pid: str) -> dict:
        doc = self._crew(cid)
        me = self.place.my_id()
        if doc.get("lead") != me:
            raise store.CrewsError("Only the lead hands over the lead.")
        if crew_mod.member(doc, pid) is None:
            raise store.CrewsError("Hand the lead to someone in the crew.")
        if doc.get("role") == "host":
            self._host_lead(cid, pid, me)
        else:
            self.ask(doc["host"], {"t": "crew.lead", "crew": cid, "to": pid})
        return self.crew_view(cid)

    def _host_lead(self, cid: str, pid: str, by: str) -> None:
        with self.mu:
            doc = self._crew(cid)
            if doc.get("lead") != by:
                raise store.CrewRefused("only the lead hands over the lead")
            if crew_mod.member(doc, pid) is None:
                raise store.CrewWrong("that person is not in the crew")
            if pid == by:
                return
            doc["lead"] = pid
            self._emit(doc, [{"k": "members", "crew": crew_mod.public(doc)}])
            self.place.write_crew(doc)
        self._crew_line(doc, saying("{name} handed the lead to {to}.",
                                    name=self._name_in(doc, by), to=self._name_in(doc, pid)))

    def _h_lead(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        to = wire.token(msg, "to", store.ID.pattern)
        self._host_lead(cid, to, peer)
        return {"t": "ok", "ok": True}

    # Pauses or lets go on (``on``) ``scope``: "mine" (your own steps: anyone may) or "all"
    #   (everything: the lead, or anyone when the rules say so).
    def pause(self, cid: str, scope: str, on: bool) -> dict:
        doc = self._crew(cid)
        me = self.place.my_id()
        if scope not in ("mine", "all"):
            raise store.CrewsError("Pause your own steps or everything.")
        if scope == "all" and not crew_mod.may(doc, me, "pause_all"):
            raise store.CrewsError("In this crew only the lead pauses everything.")
        if doc.get("role") == "host":
            self._host_pause(cid, me, scope, on)
        else:
            self.ask(doc["host"], {"t": "crew.pause", "crew": cid, "scope": scope, "on": on})
        return self.crew_view(cid)

    def _host_pause(self, cid: str, by: str, scope: str, on: bool) -> None:
        with self.mu:
            doc = self._crew(cid)
            if crew_mod.member(doc, by) is None:
                raise store.CrewRefused("you are not in that crew")
            if scope == "all" and not crew_mod.may(doc, by, "pause_all"):
                raise store.CrewRefused("in this crew only the lead pauses everything")
            pause = doc.setdefault("pause", {"all": False, "people": []})
            if scope == "all":
                if pause.get("all") == on:
                    return
                pause["all"] = on
            else:
                people = set(pause.get("people") or [])
                if (by in people) == on:
                    return
                people.symmetric_difference_update({by})
                pause["people"] = sorted(people)
            self._emit(doc, [{"k": "members", "crew": crew_mod.public(doc)}])
            self.place.write_crew(doc)
        who = self._name_in(doc, by)
        if scope == "all":
            line = saying("{name} paused everything.", name=who) if on else \
                saying("{name} let everything go on.", name=who)
        else:
            line = saying("{name} paused their steps.", name=who) if on else \
                saying("{name} let their steps go on.", name=who)
        self._crew_line(doc, line)
        for ext in self.extensions:
            with contextlib.suppress(Exception):
                ext.paused(cid)

    def _h_pause(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        scope = wire.one_of(msg, "scope", ("mine", "all"))
        on = msg.get("on") is True
        self._host_pause(cid, peer, scope, on)
        return {"t": "ok", "ok": True}

    # ------------------------------------------------------------------ crews: a member

    # Says ``text`` in crew ``cid``'s conversation from a member's Haskap: it waits in the
    #   crew's outbox (shown as sending) until the host takes it.
    def say(self, cid: str, text: str) -> dict:
        import secrets

        text = str(text or "").strip()
        if not text:
            raise store.CrewsError("Say something.")
        if len(text) > 20_000:
            raise store.CrewsError("A message is at most 20,000 characters.")
        with self.mu:
            doc = self._crew(cid)
            if doc.get("role") != "member":
                raise store.CrewsError("This Haskap hosts that crew: say it in its conversation.")
            if doc.get("state") != "open":
                raise store.CrewsError("You are no longer in this crew.")
            row = {"mid": secrets.token_hex(8), "text": text, "at": self.clock(),
                   "from": self.place.my_id()}
            doc.setdefault("outbox", []).append(row)
            self.place.write_crew(doc)
            chat.edit(self.conversations, doc["conversation"],
                      lambda c: chat._keep_outbox(c, doc["outbox"]))
        self.kick()
        return row

    # Leaves crew ``cid`` (a member's Haskap; its lead too: the lead goes back to the host).
    #   This Haskap's steps of it stop, nothing more of it is taken, and the host is told (now,
    #   or once it can be reached).
    def leave(self, cid: str) -> dict:
        with self.mu:
            doc = self._crew(cid)
            if doc.get("role") == "host":
                raise store.CrewsError("Your Haskap hosts this crew: end it instead.")
            if doc.get("state") != "open":
                return self.crew_view(cid)
            doc["state"] = "left"
            doc["leaving"] = True
            doc["left_at"] = self.clock()
            self.place.write_crew(doc)
        self._stop_mine(cid, "you left the crew")
        self._send_leave(cid)
        return self.crew_view(cid)

    # Tells crew ``cid``'s host that this Haskap left it; tried again later when not reached.
    def _send_leave(self, cid: str) -> None:
        doc = self.place.crew_doc(cid)
        if not doc or not doc.get("leaving"):
            return
        try:
            out = self.send(doc["host"], {"t": "crew.leave", "crew": cid}, seconds=10)
        except transport.Unreachable:
            self._unreached(doc["host"])
            return
        except store.CrewsError:
            out = {}
        if out.get("ok") is False and "not in that crew" not in str(out.get("error") or "") \
                and "does not host" not in str(out.get("error") or ""):
            return
        with self.mu:
            doc = self.place.crew_doc(cid)
            if doc:
                doc.pop("leaving", None)
                self.place.write_crew(doc)

    def _h_events(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        events = wire.items(msg, "events", RECENT + 1)
        return {"t": "ok", "ok": True, "have": self._apply_events(cid, peer, events)}

    # Applies ``events`` from ``peer`` to crew ``cid``'s record and mirror. ``asked``: for the
    #   answer to a sync, the seq this Haskap had when it asked.
    # Returns: The last seq this Haskap has of it (unchanged and a sync started, on a gap;
    #   unchanged for an answer older than what the host sent since it was asked).
    def _apply_events(self, cid: str, peer: str, events: list, asked: int | None = None) -> int:
        seen: dict = {}
        got = self._apply_events_held(cid, peer, events, seen, asked)
        # What was said, in this person's language (harness.crews.translate), outside the lock.
        if seen.get("conversation"):
            self._translate_soon(seen["conversation"])
        return got

    def _apply_events_held(self, cid: str, peer: str, events: list, seen: dict,
                           asked: int | None = None) -> int:
        with self.mu:
            doc = self._crew(cid)
            if doc.get("role") != "member" or doc.get("host") != peer:
                raise store.CrewRefused("only the crew's host sends its events")
            if doc.get("state") == "left":
                if doc.get("leaving"):
                    self.kick()                 # (the host is up: it hears now)
                raise store.CrewRefused("this Haskap left that crew")
            have = int(doc.get("seq") or 0)
            # (Only one that moved on since it asked: a host put back to an earlier state is
            # followed there.)
            if asked is not None and have != asked and all(
                    isinstance(ev, dict) and wire.whole(ev, "seq", 1, 2**53) < have
                    for ev in events):
                return have
            # The mirror was deleted for good (Trash emptied): a new one, filled by a snapshot.
            if not chat._path(self.conversations, doc["conversation"]).exists():
                doc["conversation"] = chat.make_mirror(self.conversations, crew_mod.public(doc))
                doc["seq"] = have = 0
                self.place.write_crew(doc)
            try:
                new_seq = chat.apply(self.conversations, doc["conversation"], have, events,
                                     doc.get("outbox") or [])
                seen["conversation"] = doc["conversation"]
            except chat.Gap:
                threading.Thread(target=self._sync_from_host, args=(cid,), daemon=True,
                                 name="crews-sync").start()
                return have
            if any(isinstance(ev, dict) and int(ev.get("seq") or 0) > have and counts(ev)
                   for ev in events):
                doc["active_at"] = self.clock()
                self.place.write_crew(doc)
            for ev in events:
                if not isinstance(ev, dict):
                    continue
                if ev.get("k") in ("members", "rules", "snapshot") and (
                        ev.get("k") == "snapshot" or int(ev.get("seq") or 0) > have):
                    pub = crew_mod.read_public(ev.get("crew"))
                    if pub["id"] != cid or pub["host"] != peer:
                        raise wire.BadMessage("that crew is not this one")
                    doc.update({k: pub[k] for k in ("name", "lead", "members", "rules",
                                                     "pause", "votes")})
                    # In or out as the latest of the crew's events says (one taken out is
                    # sent nothing further).
                    if doc.get("state") != "ended":
                        doc["state"] = ("open" if self.place.my_id() in
                                        {m["id"] for m in pub["members"]} else "left")
                    if ev.get("k") == "snapshot" and ev.get("ended") is True:
                        doc["state"] = "ended"
                elif ev.get("k") == "ended":
                    doc["state"] = "ended"
            # A message of yours the host took (its mid is in the conversation) leaves the outbox.
            taken = set()
            with contextlib.suppress(Exception):
                conv = chat._read(self.conversations, doc["conversation"])
                taken = {m.get("mid") for m in conv.get("messages") or []
                         if m.get("mid") and not m.get("sending")}
            doc["outbox"] = [o for o in doc.get("outbox") or [] if o["mid"] not in taken]
            doc["seq"] = new_seq
            self.place.write_crew(doc)
            for ext in self.extensions:
                with contextlib.suppress(Exception):
                    ext.member_events(doc, events)
            return new_seq

    # Asks the host of crew ``cid`` for all of it again, applies it and says what it has then.
    def _sync_from_host(self, cid: str) -> None:
        doc = self.place.crew_doc(cid)
        if not doc or doc.get("role") != "member":
            return
        asked = int(doc.get("seq") or 0)
        try:
            out = self.send(doc["host"], {"t": "crew.sync", "crew": cid}, seconds=60)
        except (transport.Unreachable, store.CrewsError):
            self._unreached(doc["host"])
            return
        if out.get("ok") is False:
            return
        with contextlib.suppress(Exception):
            have = self._apply_events(cid, doc["host"], wire.items(out, "events", 1), asked)
            self.send(doc["host"], {"t": "crew.sync", "crew": cid, "have": have}, seconds=60)

    # ------------------------------------------------------------------ delivery

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(RETRY)
            self._wake.clear()
            if self._stop.is_set():
                return
            try:
                self.deliver()
            except Exception:  # noqa: BLE001 - the worker keeps going
                _log.exception("crews: delivery failed")

    # Sends what is waiting: each member what they have not acknowledged (on a crew's host),
    #   each outbox message to its host (on a member's Haskap). Members not reached are tried
    #   again on the next round.
    def deliver(self) -> None:
        if self.transport is None:
            return
        for cid in self.place.crew_ids():
            doc = self.place.crew_doc(cid)
            if not doc:
                continue
            if doc.get("role") == "host" and doc.get("tell_removed"):
                self._tell_removed(doc)
            if doc.get("state") == "open":
                try:
                    if doc.get("role") == "host":
                        self._end_if_idle(cid)
                    else:
                        self._ask_if_idle(cid)
                except Exception:  # noqa: BLE001 - one crew's trouble never stops the rest
                    _log.exception("crews: the inactivity check of %s", cid)
                doc = self.place.crew_doc(cid) or doc
            if doc.get("role") == "member" and doc.get("leaving") and self._due(doc["host"]):
                if self.clock() - float(doc.get("left_at") or self.clock()) > LEAVING_SECONDS:
                    # (A host gone for good: it is not told, and nothing of it is taken.)
                    with self.mu:
                        doc.pop("leaving", None)
                        self.place.write_crew(doc)
                else:
                    self._send_leave(cid)
            # (An ended crew still sends each member its last events: that it ended.)
            if doc.get("state") != "open" and not (doc.get("role") == "host"
                                                   and doc.get("state") == "ended"):
                continue
            if doc.get("role") == "host":
                for pid in crew_mod.others(doc, self.place.my_id()):
                    if not self._due(pid):
                        continue
                    try:
                        self._deliver_to(cid, pid)
                    except Exception:  # noqa: BLE001 - one member's trouble never stops the rest
                        _log.exception("crews: delivering %s to %s", cid, pid[:8])
            elif doc.get("outbox") and self._due(doc["host"]):
                self._send_outbox(cid)
        self._greet()
        for ext in self.extensions:
            with contextlib.suppress(Exception):
                ext.deliver()

    # Ends crew ``cid`` (hosted here) once it has had no activity for as long as its "When the
    #   crew is inactive" rule allows, after telling everyone a day before (a quiet line in its
    #   conversation, which is not activity itself), and no sooner than a day after that (a
    #   computer that was off tells first); anything that is activity after the warning keeps it
    #   open, and a later warning is given again. A crew with no activity recorded yet starts
    #   counting now.
    def _end_if_idle(self, cid: str) -> None:
        now = self.clock()
        with self.mu:
            doc = self._crew(cid)
            limit = crew_rules.IDLE_SECONDS.get(str((doc.get("rules") or {}).get("end_idle")))
            if doc.get("state") != "open" or not limit:
                return
            if not doc.get("active_at"):
                doc["active_at"] = now
                self.place.write_crew(doc)
                return
            since = float(doc["active_at"])
            if now - since < limit - IDLE_WARN:
                return
            days = round(limit / 86400)
            warned_at = float(doc.get("idle_warned_at") or 0)
            # (Told after the last activity, and a full day ago: it ends. Else it is told now,
            # and ends no sooner than a day later, even after a computer that was off.)
            ending = warned_at >= since and now - since >= limit and now - warned_at >= IDLE_WARN
            if not ending and warned_at >= since:
                return
            if not ending:
                doc["idle_warned_at"] = now
                self.place.write_crew(doc)
        if ending:
            self.end_crew(cid, saying("{crew} ended after {n} days with no activity.",
                                      crew=doc["name"], n=days))
        else:
            self._crew_line(doc, saying("{crew} ends tomorrow, after {n} days with no activity. "
                                        "Send a message to keep it open.", crew=doc["name"],
                                        n=days))

    # Puts your Crew work in crew ``cid`` (a member's copy) back to Ask once the crew has had no
    #   activity for IDLE_ASK (and you have not chosen your Crew work since): steps offered after
    #   a long quiet wait for your yes again. Said on
    #   the crew's page (crew_view "mode_lowered") until you choose your Crew work again.
    def _ask_if_idle(self, cid: str) -> None:
        now = self.clock()
        with self.mu:
            doc = self._crew(cid)
            if doc.get("state") != "open":
                return
            if not doc.get("active_at"):
                doc["active_at"] = now
                self.place.write_crew(doc)
                return
            quiet_since = max(float(doc["active_at"]), float(doc.get("mode_set_at") or 0))
            if str(doc.get("work_mode") or "ask") == "ask" or now - quiet_since < IDLE_ASK:
                return
            doc["work_mode"] = "ask"
            doc["mode_lowered_at"] = now
            self.place.write_crew(doc)

    # Says hello (in the background) to each of your people not heard from in HELLO_EVERY,
    #   at most once per HELLO_RETRY each: what their Haskap can run stays known.
    def _greet(self) -> None:
        now = self.clock()
        for p in self.place.people():
            info = self.peers.get(p["id"])
            if (info and now - info["at"] < HELLO_EVERY) or \
                    now - self._greeted.get(p["id"], -HELLO_RETRY) < HELLO_RETRY:
                continue
            self._greeted[p["id"]] = now
            threading.Thread(target=self.hello, args=(p["id"],), daemon=True,
                             name="crews-hello").start()

    def _deliver_to(self, cid: str, pid: str) -> None:
        with self.mu:
            doc = self.place.crew_doc(cid)
            if not doc:
                return
            seq = int(doc.get("seq") or 0)
            sent = int((doc.get("sent") or {}).get(pid, 0))
            if sent >= seq:
                return
            q = self.recent.get(cid) or collections.deque()
            missing = [deepcopy(e) for e in q if e["seq"] > sent]
            # Someone new gets the crew as it is now, never its earlier changes (an earlier
            # "members" event does not name them).
            if sent == 0 or not missing or missing[0]["seq"] != sent + 1:
                conv = chat._read(self.conversations, doc["conversation"])
                snap = crew_mod.snapshot(doc, conv, self.me)
                snap["seq"] = seq
                missing = [snap]
            first_time = sent == 0
            pub = crew_mod.public(doc)
        # (In batches each under the frame's limit; a snapshot or an event too large for one
        # message is cut to fit: crew_mod.fit.)
        from harness.record import redaction

        clean = redaction.cleaning()
        for batch in crew_mod.batches([crew_mod.as_sent(e, clean) for e in missing]):
            try:
                if first_time:
                    # Someone who never acknowledged anything may not have the crew yet.
                    self.send(pid, {"t": "crew.invite", "crew": pub, "via": ""})
                    first_time = False
                out = self.send(pid, {"t": "crew.events", "crew": cid, "events": batch})
            except transport.Unreachable:
                self._unreached(pid)
                return
            if out.get("ok") is False:
                self._unreached(pid)
                return
            have = out.get("have")
            if not isinstance(have, int) or isinstance(have, bool):
                return
            with self.mu:
                doc = self.place.crew_doc(cid)
                if doc:
                    doc.setdefault("sent", {})[pid] = min(max(have, 0), int(doc.get("seq") or 0))
                    self.place.write_crew(doc)
            if have < int(batch[-1].get("seq") or 0):
                return

    def _send_outbox(self, cid: str) -> None:
        doc = self.place.crew_doc(cid)
        if not doc:
            return
        for row in list(doc.get("outbox") or []):
            try:
                out = self.send(doc["host"], {"t": "crew.say", "crew": cid, "mid": row["mid"],
                                              "text": row["text"]})
            except transport.Unreachable:
                self._unreached(doc["host"])
                return
            if out.get("ok") is False:
                return
        # (The outbox empties as the host's events bring each message back.)


# ------------------------------------------------------------------ the one in this process

# Returns: The Node running in this process, or None.
def current() -> Node | None:
    return _CURRENT


# Starts this process's Node (the UI server's) when Crews is on; one already started stays.
# Returns: The Node (running or not: Crews may be off).
def start_current(place: store.Place | None = None, **kw) -> Node:
    global _CURRENT
    with _CURRENT_MU:
        if _CURRENT is None:
            if "capabilities" not in kw:
                kw["capabilities"] = capabilities.mine
            _CURRENT = Node(place or store.Place(), **kw)
        elif kw.get("state") is not None and _CURRENT.state is None:
            _CURRENT.state = kw["state"]
        node = _CURRENT
    ok, _why = store.available()
    if ok and node.place.me()["on"]:
        try:
            node.start()
        except transport.Unreachable:
            _log.exception("crews: the connection did not start")
    return node


# Stops this process's Node.
def stop_current() -> None:
    global _CURRENT
    with _CURRENT_MU:
        node, _CURRENT = _CURRENT, None
    if node is not None:
        node.stop()
