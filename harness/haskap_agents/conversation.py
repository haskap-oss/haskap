# harness/haskap_agents/conversation.py
# Purpose: One conversation with Haskap's own agent (the planner, named "Haskap" to the
#   person): a host agent's session on the chosen connection, given the agent's short
#   skill file as its instructions and Haskap's MCP tools as its only tools. Keeps the
#   conversation on disk (messages, questions, task, plan and workflow, guests and their
#   verdict cards), runs one turn at a time, and checks every action the agent takes
#   through its tools (harness.haskap_agents.tools) before it is recorded.
# Used by: harness.haskap_agents.planner,
#   harness.haskap_agents.groupchat, harness.ui.server (the idle-session Reaper),
#   tests/haskap_agents.
#
# A conversation's session stays open in this process between turns (``_LIVE``), so the
# host agent keeps its own thread. After a restart, or a failed turn, the next turn opens a
# new session and gives it the conversation so far first: the kept summary of its older part
# and its most recent messages (HANDOFF_MESSAGES). Every turn starts with the conversation's
# ledger (harness.haskap_agents.ledger: its task, decisions, standing requests, plan, runs,
# deliverables, pull request, open questions and who is in the chat), whole for a new session and
# then what changed since the last turn (ledger.for_turn), which every save brings
# up to the record; each turn also archives what was said (harness.haskap_agents.recall, for
# Haskap's search_memory) and folds what slid out of the recent window into the summary. Only one speaker
# at a time: a turn (the agent's, or a guest's in groupchat) holds the conversation's lock,
# and another asked for meanwhile is refused (Busy), never queued.
#
# A session left idle for IDLE_SECONDS (no turn running and none started: since the end of the
# conversation's last turn, a guest's included, or the session's opening) is closed by the
# reaper (``Reaper``, one daemon thread the UI server runs, ``close_idle`` once a minute), so a
# host agent's runtime does not hold memory for days. Nothing the person sees changes: the next
# turn opens a new session and is given the conversation so far, as after a restart. A session
# is never closed while anyone holds the conversation's lock (a turn, a guest's turn, an edit),
# while a Stop waits for a turn starting, or while a voice call on the conversation is live
# (harness.voice.call); the reaper closes it holding the lock, and a turn asked for meanwhile
# waits for the close (``_TurnLock``) and opens a new session, never told someone is speaking.
#
# A turn that does not finish is kept as the conversation's "stop" (``_stop``), in the
# person's words, with its text to retry (``retry``): a plan's usage limit (with the
# provider's reset time when it gave one; while a recorded limit stands, nothing is sent),
# the conversation's model requests (Settings, Execution's "Model requests per conversation";
# each turn is bounded by what is left, and ``approve_more`` doubles it), the person's Stop
# (``request_stop``: the runtime is interrupted, and its session ended if it does not stop),
# a sign-in to renew, or any other failure. A finished turn clears it.
#
# On a connection that is not a plan (an API key, OpenRouter: harness.haskap_agents.gateway)
# the conversation also keeps to a spending limit of its own (the planning ceiling, or the
# larger one the person approved, ``approve_more``); at it a turn pauses before sending, as at
# its model requests. A turn in progress is noted on the record (``pending``) before anything
# is sent, so a turn a restart cut off is said as stopped, with its message to retry.

from __future__ import annotations

import contextlib
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from harness.haskap_agents import activity, declined, drafts, hosting, keeping, tools
from harness.platform import native
from harness.record import redaction
from harness.runtime.data_copy import deepcopy
from harness.ui.words import saying_text

SKILLS = Path(__file__).resolve().parent / "skills"
# The most clarifying questions one conversation may ask (spec-kit's rule).
MAX_QUESTIONS = 5
# How long one turn may take.
TURN_SECONDS = 900.0
# How many models one turn moves through when its model fails (its own first), and the stops that
# are the person's or their limits, never a reason to move (_fall_back).
MOST_TRIES = 4
KEEP_STOPS = ("stopped", "planning_requests", "planning_spend")
# How long a stopped turn's runtime has to end it before its session is ended.
STOP_GRACE = 5.0
# The transcript a new session is given: at most this many messages, and characters.
HANDOFF_MESSAGES = 40
HANDOFF_CHARS = 30_000
# How long a session may stay open with no turn running or started before it is closed (the
# owner's choice; not a setting).
IDLE_SECONDS = 30 * 60
# How often the reaper looks for idle sessions.
REAP_SECONDS = 60.0
# The longest a turn asked for while the reaper closes its session waits for the close.
REAP_WAIT = 120.0
# How often the requests of a summary wait for the turn that goes on to have saved them.
BESIDE_SECONDS = 0.5
_HEADS = native.part("heads")
_ID = re.compile(r"^[a-z]{1,10}-[0-9a-f]{16}$")
_log = logging.getLogger(__name__)
# The clock idle time is measured on (tests give a fake one).
_clock = time.monotonic


# A conversation's request cannot be carried out (unknown id, failed turn, bad answer).
class AgentError(RuntimeError):
    pass


# Someone is already speaking in the conversation.
class Busy(AgentError):
    pass


# A turn that did not finish and is kept as the conversation's "stop" (a plan's usage limit,
# the conversation's request allowance, the person's Stop, or a failure), to retry.
class TurnStopped(AgentError):
    pass


# How each agent is named to the person: the planner is Haskap itself; the help assistant
# (harness.haskap_agents.helper) is Help.
AGENT_NAMES = {"planner": "Haskap", "helper": "Help"}
# The failure kinds (harness.subscription.classify) that are a plan's usage limit.
LIMIT_KINDS = frozenset({"allowance_exhausted", "rate_limited", "rate_limit_unknown"})
# The most "Approve the larger budget" raises a conversation's request allowance to, and its
# spending limit through Haskap's proxy (USD).
MOST_REQUESTS = 10000
MOST_USD = 200.0


# Returns: A skill file's text without its header comment(s).
def skill(name: str) -> str:
    text = (SKILLS / name).read_text(encoding="utf-8")
    return re.sub(r"<!--.*?-->\s*", "", text, flags=re.DOTALL).strip() + "\n"


# Returns: The folder conversations are kept in (``root`` when given).
def store(root: Path | None = None) -> Path:
    if root is not None:
        return Path(root)
    from harness.runtime import private_json

    return private_json.config_dir() / "haskap-agents"


# Returns: Conversation records of this kind. Crews keeps translations beside the record
#   under the same name with ".translations" before ".json".
def record_files(kind: str, root: Path | None = None) -> list[Path]:
    return [f for f in store(root).glob(f"{kind}-*.json")
            if not f.name.endswith(".translations.json")]


# Returns: (file, head) for each conversation record of this kind that can be read: of the record only what the
#   lists of conversations need ("id", "kind", "state", "connection", "created", "updated", "request",
#   "started_on_call", "stop", "pending" (empty), "task"'s title, "workflow"'s name, "project"'s
#   path, each of "runs", the ids of "guests" and the "guest" of each message), read again only when its
#   file changed (harness/platform/shared/native/src/haskap_agents/heads.rs). Not to be changed: they are kept.
def heads(kind: str, root: Path | None = None) -> list[tuple[Path, dict]]:
    files = record_files(kind, root)
    return [(f, h) for f, h in zip(files, _HEADS.heads(files), strict=True) if h is not None]


# Returns: The head (heads) of conversation ``cid``'s record, None when it cannot be read.
def head(cid: str, root: Path | None = None) -> dict | None:
    return _HEADS.heads([store(root) / f"{cid}.json"])[0]


def _now() -> float:
    return round(time.time(), 3)


# A conversation's lock: one speaker at a time (a turn, a guest's turn, an edit of its record),
#   as a threading.Lock, with two additions for closing idle sessions. ``released`` is when a
#   speaker last let go of it (the end of the last turn). The reaper takes it with ``reap`` and
#   lets go with ``unreap``, which leaves ``released`` alone: while the reaper holds it, it is
#   not ``locked`` (no one is speaking), and a speaker asking for it, even without waiting,
#   waits for the close (at most REAP_WAIT) and then takes it, never refused for it.
class _TurnLock:
    def __init__(self):
        self._lock = threading.Lock()
        self._mu = threading.Lock()
        self._reaping: threading.Event | None = None   # set once the reaper lets go
        self.released = 0.0

    # Returns: Whether the lock was taken, as threading.Lock.acquire.
    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if self._lock.acquire(blocking, timeout) if blocking else self._lock.acquire(False):
            return True
        with self._mu:
            reaping = self._reaping
            if reaping is None:
                # Not the reaper: someone speaks (or the reaper let go just now).
                return self._lock.acquire(False)
        reaping.wait(REAP_WAIT)
        return self._lock.acquire(False)

    def release(self) -> None:
        self.released = _clock()
        self._lock.release()

    # Returns: Whether a speaker holds it (the reaper does not count).
    def locked(self) -> bool:
        with self._mu:
            return self._lock.locked() and self._reaping is None

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_exc) -> None:
        self.release()

    # The reaper's take: only when no one holds it, at once. Returns: Whether it was taken.
    def reap(self) -> bool:
        with self._mu:
            if not self._lock.acquire(False):
                return False
            self._reaping = threading.Event()
            return True

    # The reaper lets go; a speaker waiting for it takes it now.
    def unreap(self) -> None:
        with self._mu:
            ev, self._reaping = self._reaping, None
            self._lock.release()
        if ev is not None:
            ev.set()


# Process-wide: each conversation's lock, and its open session.
_LOCKS: dict[str, _TurnLock] = {}
_LOCKS_MU = threading.Lock()
_LIVE: dict[str, Conversation] = {}
# The person's Stop of a turn, by conversation: set while (or just before) its turn runs, and
# dropped when the turn ends, so a Stop never reaches a later turn.
_STOPS: dict[str, threading.Event] = {}
_STOP_MU = threading.Lock()


def _lock(cid: str) -> _TurnLock:
    with _LOCKS_MU:
        got = _LOCKS.get(cid)
        if got is None:
            got = _LOCKS[cid] = _TurnLock()
        return got


# Returns: The conversations someone speaks in now, in order.
def speaking() -> list[str]:
    with _LOCKS_MU:
        locks = list(_LOCKS.items())
    return sorted(cid for cid, lock in locks if lock.locked())


# Returns: Whether someone speaks in conversation ``cid`` now.
def speaks(cid: str) -> bool:
    return _lock(cid).locked()


# Returns: Conversation ``cid`` as it is open in this process, or None.
def open_now(cid: str) -> Conversation | None:
    return _LIVE.get(cid)


# Asks the turn of conversation ``cid`` that runs now to stop: the runtime is interrupted and
#   the turn ends as stopped, its message kept to retry. ``starting`` says the caller has asked
#   for a turn that has not taken the conversation yet (it then stops before sending anything).
# Returns: True when a turn was running or starting (the Stop is taken), else False.
def request_stop(cid: str, *, starting: bool = False) -> bool:
    with _STOP_MU:
        if not (starting or _lock(cid).locked()):
            return False
        _STOPS.setdefault(cid, threading.Event()).set()
        return True


# Drops a Stop asked for a turn of ``cid`` that never ran (its start failed).
def drop_stop(cid: str) -> None:
    with _STOP_MU:
        if not _lock(cid).locked():
            _STOPS.pop(cid, None)


# Deletes conversation ``cid``'s record file, its workspace (Haskap's own folder of files,
#   harness.haskap_agents.workspace, with what is kept of it), and its ledger, its summary and
#   its messages in the searchable archive (harness.haskap_agents.recall.forget): a permanent
#   deletion, from Trash. From its start on nothing of the conversation is kept any more
#   (harness.haskap_agents.keeping), whatever still goes on for it.
# Used by: harness.ui.conversation_care (Delete forever), so the UI itself writes nothing.
# Returns: {"conversation": whether its file was removed, "workspace": whether it had one}.
def delete(cid: str, root: Path | None = None) -> dict:
    from harness.haskap_agents import recall, workspace

    keeping.delete(cid, root)
    try:
        had = workspace.remove(cid, root)
    except (OSError, ValueError):
        had = False
    with contextlib.suppress(Exception):
        activity.remove(cid, root)
    try:
        recall.forget(cid, root=root)
    except (OSError, ValueError, sqlite3.Error) as exc:
        _log.warning("what Haskap recalls of %s was not all deleted: %s", cid, exc)
    try:
        (store(root) / f"{cid}.json").unlink()
        return {"conversation": True, "workspace": had}
    except FileNotFoundError:
        return {"conversation": False, "workspace": had}
    except OSError:
        keeping.back(cid, root)      # (it is still there, and may still be used)
        raise


# Returns: Whether session ``s`` was ended for good (its ``cut``: its connection was turned off
#   or disconnected, or a Stop it missed), itself or the plan session it runs through.
def _was_cut(s) -> bool:
    return any(getattr(x, "cut_at", None) is not None
               for x in (s, getattr(s, "runtime", None)) if x is not None)


# What one session has been given: its guides, and the ledger as it was last told
#   (harness.haskap_agents.ledger.changes) and how many turns ago it was told whole.
@dataclass
class Given:
    topics: set = field(default_factory=set)
    notes: dict = field(default_factory=dict)
    ledger: str = ""
    turns: int = 0
    mu: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # A new session, or one whose client condensed its thread: nothing counts as given.
    def forget(self) -> None:
        self.topics.clear()
        self.notes.clear()
        self.ledger, self.turns = "", 0

    # Returns: ``text`` when note ``name`` was not told so in this session yet, else "".
    def once(self, name: str, text: str) -> str:
        if self.notes.get(name) == text:
            return ""
        self.notes[name] = text
        return text


# One conversation: its record (``doc``) and, while open, its session and tool server.
class Conversation:
    KIND = ""          # "planner"
    SKILL = ""         # its skill file
    AGENT = ""         # how its messages are marked ("planner")

    def __init__(self, doc: dict, root: Path | None = None):
        self.doc = doc
        self.root = store(root)
        self.mu = threading.RLock()
        self.session = None
        self.experiments = False   # whether the Experiments were on when it opened
        self.server: tools.Server | None = None
        self.opened = 0.0          # when its session opened (_clock), for the idle reaper
        self._this_turn: dict = {}
        self._at_work = False      # whether a turn of it runs, which writes its record as it ends
        self.moved_to = ""         # the model its turn moved to by itself (_fall_back), until the person chooses one
        self._closes = 0           # how often it was closed, for one closed while its session opens
        self.given = Given()       # what its session was given
        self._counted = 0          # the requests made beside it (keeping) its record has
        with contextlib.suppress(keeping.Deleted), keeping.kept(self.id, self.root) as kept:
            self._counted = kept.written

    # ---- the record

    @property
    def id(self) -> str:
        return self.doc["id"]

    # Returns: A new conversation of this kind on ``connection``, saved.
    # Errors: hosting.HostUnavailable when the connection cannot host the agent.
    @classmethod
    def new(cls, connection: str, root: Path | None = None, **fields) -> Conversation:
        why = hosting.refusal(connection)
        if why:
            raise hosting.HostUnavailable(why)
        doc = {"version": 1, "id": f"{cls.KIND}-{secrets.token_hex(8)}", "kind": cls.KIND,
               "created": _now(), "updated": _now(), "connection": connection,
               "host": hosting.host_of(connection), "state": "open", "messages": [],
               "guests": [], "cards": [], "suggestions": [],
               "usage": {"turns": 0, "input_tokens": 0, "output_tokens": 0}}
        doc.update(fields)
        conv = cls(doc, root)
        conv.save()
        return conv

    # Writes the record (0600, atomically); nothing of a conversation deleted for good.
    def save(self) -> None:
        with self.mu:
            self.doc["updated"] = _now()
            if not self._write():
                return
        self._written()

    # What follows a write of the record: its ledger, and its crew's members.
    def _written(self) -> None:
        self._sync_ledger()
        if self.doc.get("crew"):
            # A crew's conversation hosted here: what changed goes to its members
            # (harness.crews.hooks; never fails the save).
            from harness.crews import hooks

            with self.mu:
                doc = deepcopy(self.doc)
            hooks.saved(doc, self.root)

    # Returns: Whether the record was written: not when the conversation was deleted for good.
    def _write(self) -> bool:
        from harness.runtime import private_json

        with self.mu:
            try:
                with keeping.kept(self.id, self.root) as kept:
                    self.count_beside()
                    private_json.write_json(self.root / f"{self.id}.json", self.doc)
                    kept.written = self._counted
            except keeping.Deleted:
                return False
        return True

    # Adds to this record the model requests made beside the conversation (its summaries) that it has not yet.
    def count_beside(self) -> None:
        with self.mu, contextlib.suppress(keeping.Deleted), keeping.kept(self.id, self.root) as kept:
            more, self._counted = kept.asked - self._counted, kept.asked
            if more:
                usage = self.doc.setdefault("usage", {})
                for name in ("requests", "summary_requests"):
                    usage[name] = int(usage.get(name) or 0) + more

    # Brings the conversation's ledger up to its record (harness.haskap_agents.ledger.sync);
    #   a ledger that cannot be written never fails the conversation.
    def _sync_ledger(self) -> None:
        from harness.haskap_agents import ledger

        with contextlib.suppress(Exception):
            ledger.sync(self)

    # Returns: What a turn is given before anything else: the ledger (what changed in it, once the
    #   session was given it whole), then (for a new session,
    #   ``fresh``) the kept summary of the older conversation. Archives what was said and brings
    #   the ledger up to the plan's runs first, and for a new session folds the older messages into
    #   the summary (memory_after does it for the others). None of it ever fails the turn.
    def memory_head(self, fresh: bool, opener=None) -> str:
        from harness.haskap_agents import ledger, recall

        for step in (lambda: recall.archive_new(self), lambda: ledger.sync_runs(self),
                     lambda: fresh and recall.fold(self, opener, force=True)):
            with contextlib.suppress(Exception):
                step()
        head = ""
        with contextlib.suppress(Exception):
            head = ledger.for_turn(ledger.text(self.id, root=self.root), self.given)
            head = head + "\n\n" if head else ""
        if fresh:
            with contextlib.suppress(Exception):
                head += recall.summary_block(self)
        return head

    # After a turn's answer: the older messages go into the kept summary when it is due, beside the
    #   conversation, as only a new session is given it.
    def memory_after(self, opener=None) -> None:
        from harness.haskap_agents import recall

        with contextlib.suppress(Exception):
            recall.fold_behind(self, opener)

    # Returns: What this turn is told just before the person's words about their standing
    #   requests (by subclass); "" when nothing.
    def memory_note(self) -> str:
        return ""

    # Returns: A copy of the record for a caller, with whether a turn is running now, its model
    #   requests and, through Haskap's proxy, its spending; and "drafts", {who: text}, the replies
    #   being written now (harness.haskap_agents.drafts: for the page only, never in the record).
    #   A turn noted as in progress that no one is running (a restart cut it off) becomes the
    #   conversation's stop first.
    # ``did``: with "activity", what Haskap and its guests did (which a plan's form or the model picker does not show).
    def view(self, did: bool = True) -> dict:
        speaking = _lock(self.id).locked()
        if not speaking:
            self._cut_off()
        with self.mu:
            out = deepcopy(self.doc)
            # Read under the lock a finished turn holds while it swaps its draft for its message.
            out["drafts"] = drafts.of(self.id)
        # (What Haskap keeps as a saying is said in the person's language.)
        for m in out.get("messages") or []:
            if isinstance(m, dict) and isinstance(m.get("say"), dict):
                m["text"] = saying_text(m["say"])
        if isinstance((out.get("stop") or {}).get("say"), dict):
            out["stop"]["error"] = saying_text(out["stop"]["say"])
        out["speaking"] = speaking
        out["live"] = self.session is not None
        # What Haskap and its guests did, call by call, by turn (the running one too).
        if did:
            with contextlib.suppress(Exception):
                out["activity"] = activity.view(self.id, self.root)
        out["requests"] = {"used": self.requests_used(), "limit": self.request_allowance()}
        if hosting.through_gateway(self.doc.get("connection") or ""):
            out["spending"] = {"usd": self._spent(), "limit": self.spend_allowance()}
        return out

    # The conversation's folder for a session through Haskap's proxy (its spending ledger, and
    # each agent's Claude Code directory).
    def place(self) -> Path:
        return self.root / f"{self.id}.gateway"

    # Returns: What the conversation spent on keys: its sessions through Haskap's proxy, and the
    #   agents' searches on a key (harness.haskap_agents.paid_search); its whole limit when
    #   what its searches spent cannot be read.
    def _spent(self) -> float:
        from harness.haskap_agents import gateway, paid_search

        searches = paid_search.spent(self.place())
        return self.spend_allowance() if searches == float("inf") \
            else gateway.spending(self.place())["usd"] + searches

    # Returns: The conversation's spending limit through Haskap's proxy (USD): the larger one
    #   the person approved, else the planning ceiling (gateway.planning_usd).
    def spend_allowance(self) -> float:
        got = self.doc.get("spend_limit")
        if isinstance(got, int | float) and not isinstance(got, bool) and got > 0:
            return float(got)
        from harness.haskap_agents import gateway

        return gateway.planning_usd()

    # A turn noted as in progress (``pending``) while none runs: it was cut off (Haskap was
    #   stopped or restarted while it ran). It becomes the conversation's stop, its message kept
    #   to retry, and is said once.
    def _cut_off(self) -> None:
        with self.mu:
            pending = self.doc.get("pending")
            if not isinstance(pending, dict) or _lock(self.id).locked():
                return
            self.doc["pending"] = None
            stop = self._stop("failed", sent=True,
                              why="Haskap was stopped while it was answering")
            self.doc["stop"] = {**stop, "prompt": str(pending.get("prompt") or ""),
                                "images": list(pending.get("images") or [])}
            self.add("haskap", stop["error"], stop="failed")
        with contextlib.suppress(OSError):
            self.save()

    # Appends a message ``who`` said; one said during an agent's turn carries that turn's id
    #   ("turn": harness.haskap_agents.activity), so the page shows what the turn did with it.
    def add(self, who: str, text: str, **extra) -> dict:
        msg = {"who": who, "text": str(text or ""), "at": _now(), **extra}
        if who != "person" and "turn" not in msg:
            tid = activity.running_turn(self.id)
            if tid:
                msg["turn"] = tid
        with self.mu:
            self.doc["messages"].append(msg)
        return msg

    # ---- what the agent is told

    # Returns: The tools this agent's session is offered (by subclass).
    def specs(self) -> list[tools.Spec]:
        raise NotImplementedError

    # Returns: What this turn is told before the person's words beyond the conversation (by
    #   subclass: a voice call's note); "" when nothing.
    def turn_note(self) -> str:
        return ""

    # Waits, before a turn sends anything, for what it must not begin without (by subclass:
    #   the installs the person chose, harness.haskap_agents.planner); returns at once once
    #   ``stop_ev`` is set. Returns: What the turn is told of it after the person's words; "".
    def before_turn(self, stop_ev: threading.Event) -> str:
        return ""

    # Returns: The connection kind entries are judged for (the conversation's own).
    def connection_kind(self) -> str:
        from harness.entries import support

        return support.connection_of(hosting.split(self.doc["connection"])[0])

    # Returns: What the agent holds now (its task, plan and workflow), for a transcript.
    def holding(self) -> str:
        return ""

    # Returns: The conversation so far, for a new session (the most recent part).
    def transcript(self) -> str:
        lines = []
        for m in self.doc["messages"][-HANDOFF_MESSAGES:]:
            who = m["who"]
            if who == "guest" or m.get("stop") or m.get("declined"):
                continue                 # only a guest's card reaches the agent; a stop is Haskap's
            if who == "card":
                lines.append(f"[Guest verdict] {m['text']}")
            elif who == "sources":
                lines.append(f"[Research report] {m['text'][:1500]}")
            else:
                label = {"person": "Person", "haskap": "Haskap", "system": "System"}.get(
                    who, "You")
                if who == "person" and m.get("from") and m.get("name"):
                    # A teammate's message in a crew's conversation (harness.crews).
                    label = f"{m['name']} (teammate)"
                lines.append(f"[{label}] {m['text']}")
        text = redaction.hiding()("\n\n".join(lines))[-HANDOFF_CHARS:]
        hold = self.holding()
        summed = False
        with contextlib.suppress(Exception):
            from harness.haskap_agents import recall

            summed = bool(recall.summary(self.id, root=self.root)["text"])
        return (("This conversation was started earlier; the summary above holds its older "
                 "part, and here are its most recent messages.\n\n" if summed else
                 "This conversation was started earlier; here it is so far.\n\n") + text
                + (f"\n\nWhat you proposed last:\n{hold}" if hold else "")
                + "\n\n--- The conversation goes on ---\n\n")

    # Returns: The verdict cards the agent has not been given yet, as text; marks them given.
    def unseen_cards(self) -> str:
        out, answers = [], []
        with self.mu:
            for c in self.doc["cards"]:
                if not c.get("given_to_agent"):
                    c["given_to_agent"] = True
                    out.append(card_text(c))
            # The reports made here (their Sources cards), as they read.
            for a in self.doc.get("answers") or []:
                if not a.get("given_to_agent") and a.get("status") == "answered":
                    a["given_to_agent"] = True
                    answers.append(f"Q: {a.get('question')} A: {str(a.get('answer'))[:1500]}")
        return "\n".join([f"[Guest verdict] {t}" for t in out]
                         + [f"[Research report] {t}" for t in answers])

    # ---- one turn

    def _open(self, opener) -> bool:
        from harness import experiments

        if self.session is not None and (_was_cut(self.session) or self.experiments != experiments.on()):
            # Ended while it was idle (its connection turned off, even if on again now, or a
            # Stop it missed), or the Experiments were turned on or off, which changes its tools and what
            # it is told: never used again; a new one opens, on the switches as they are now.
            self.close()
        if self.session is not None:
            return False
        self._opener = opener
        while self.session is None:
            closes = self._closes
            self._open_new(opener)
            with self.mu:
                if self._closes == closes:
                    break
            # (Closed while it opened: what it opened with, a model or the memory, is not what the person has now.)
            self.close()
        return True

    # Opens a session with its tool server, on the record as it is now.
    def _open_new(self, opener) -> None:
        from harness import experiments

        self.experiments = experiments.on()
        self.given.forget()
        server = tools.Server(self.specs(), recorder=activity.Recorder(
            self.id, self.root, "haskap", AGENT_NAMES.get(self.AGENT, self.AGENT)), marked=self.key_marked)
        try:
            session = hosting.open_session(self.doc["connection"], self.told(), server.path, opener, place=self.place(),
                                           limit=self.spend_allowance(), agent=self.KIND, marked=self.key_marked)
        except BaseException:
            server.close()
            raise
        with self.mu:
            self.session, self.server = session, server
            self.opened = _clock()
            _LIVE[self.id] = self

    # Notes that an agent of this conversation was told a mark in the place of a key (workspace.Workspace.marked).
    def key_marked(self) -> None:
        from harness.haskap_agents import workspace

        workspace.Workspace(self.id, self.root).mark()

    # Returns: The instructions its session is given (its skill file).
    def told(self) -> str:
        return skill(self.SKILL)

    # Returns: Whether the turn under way is to stop (the person's Stop).
    def stopping(self) -> bool:
        with _STOP_MU:
            ev = _STOPS.get(self.id)
        return bool(ev is not None and ev.is_set())

    # Moves the conversation to another model, ``connection`` ("route/model"), with the
    #   client's reasoning ``effort`` ("" for its default): its next turn opens a session there
    #   and is given the conversation so far. The record keeps its messages.
    # Errors: hosting.HostUnavailable when ``connection`` cannot host the agent.
    def set_model(self, connection: str, effort: str = "") -> None:
        why = hosting.refusal(connection)
        if why:
            raise hosting.HostUnavailable(why)
        with self.mu:
            moved = connection != self.doc.get("connection")
            self.doc["connection"] = connection
            self.doc["host"] = hosting.host_of(connection)
            self.doc["effort"] = str(effort or "") or None
            self.moved_to = ""
            # (In one step with the choice: no turn finds the new model beside the old one's session.)
            ended = self._take_session() if moved else (None, None)
        self._end_session(*ended)
        self.save()

    # Ends the session (the record stays); its runtime is ended even when its tool server's
    #   close raises (which is then raised). While a turn runs the conversation stays among the open ones: that turn
    #   writes the record, so what is changed meanwhile is changed here, never in a copy read from the disk.
    def close(self) -> None:
        with self.mu:
            ended = self._take_session()
        self._end_session(*ended)

    # Returns: The session and its tool server, no longer this conversation's: for _end_session. (Hold ``mu``.)
    def _take_session(self) -> tuple:
        ended, self.session, self.server = (self.session, self.server), None, None
        self._closes += 1
        self._rest()
        return ended

    # Ends session ``s`` and its tool server ``srv`` (None for none).
    @staticmethod
    def _end_session(s, srv) -> None:
        try:
            if srv is not None:
                srv.close()
        finally:
            if s is not None:
                with contextlib.suppress(Exception):   # closing never fails the conversation
                    s.close()

    # Takes the conversation out of the open ones when it has neither a session nor a turn. (Hold ``mu``.)
    def _rest(self) -> None:
        if self.session is None and not self._at_work and _LIVE.get(self.id) is self:
            del _LIVE[self.id]

    # The conversation for a with-block that holds its lock and writes its record as it ends (a turn, a guest's): open
    #   in this process until then, with a session or without.
    @contextlib.contextmanager
    def at_work(self):
        with self.mu:
            was, self._at_work = self._at_work, True
            _LIVE[self.id] = self
        try:
            yield self
        finally:
            with self.mu:
                self._at_work = was
                self._rest()

    # Returns: How long this conversation's session has been idle (seconds on _clock): since
    #   the end of its last turn (anyone's: the conversation's lock was let go) or the session's
    #   opening, whichever came later.
    def idle_for(self) -> float:
        return _clock() - max(self.opened, _lock(self.id).released)

    # Returns: How many model requests this conversation may make in all: run-requests.json's
    #   "planning" (harness.runtime.request_settings: Haskap's allowance, default 100), or the
    #   larger budget the person approved for it.
    def request_allowance(self) -> int:
        got = self.doc.get("request_limit")
        if isinstance(got, int) and not isinstance(got, bool) and got > 0:
            return got
        try:
            from harness.runtime import request_settings

            return int(request_settings.current().planning)
        except Exception:  # noqa: BLE001 - unreadable settings: the documented default
            return 100

    # Returns: Whether this conversation runs on a plan (a subscription), whose use Haskap does not
    #   cap; False for a key or a connection that cannot be told.
    def on_plan(self) -> bool:
        try:
            from harness.runtime import dispatch_gate

            route = hosting.split(self.doc.get("connection") or "")[0]
            return dispatch_gate.billing_class(route) == dispatch_gate.SUBSCRIPTION
        except Exception:  # noqa: BLE001 - not known: held as a key is
            return False

    # Returns: The model requests this conversation's turns made so far.
    def requests_used(self) -> int:
        return int((self.doc.get("usage") or {}).get("requests") or 0)

    # Returns: Why a turn may not send now, as a stop (see _stop), or None: the person's Stop
    #   came first, the plan's usage limit stands (nothing is sent to a plan that would refuse
    #   it), or the conversation used its request allowance.
    def _held(self, stopping: bool) -> dict | None:
        if stopping:
            return self._stop("stopped", sent=False)
        held = hosting.limit_now(self.doc["connection"])
        if held is not None:
            st = held["limit"]
            return self._stop("plan_limit", sent=False, route=held["route"],
                              route_name=held["route_name"], reset_at=st.get("reset_at"),
                              unknown_reset=bool(st.get("unknown_reset")))
        # A plan's conversation is not held to a number of requests (Haskap does not cap a plan's
        # use); a key's is, besides its spending limit below.
        if not self.on_plan() and self.requests_used() >= self.request_allowance():
            return self._stop("planning_requests", sent=False)
        if hosting.through_gateway(self.doc["connection"]) \
                and self._spent() >= self.spend_allowance():
            return self._stop("planning_spend", sent=False)
        return None

    # Returns: The stop a turn's failed result ``r`` makes (see _stop).
    def _stop_of(self, r, stopping: bool) -> dict:
        fail = (r.get("failure") or {}) if isinstance(r, dict) else {}
        fail = fail if isinstance(fail, dict) else {"detail": str(fail)}
        if stopping:
            return self._stop("stopped", sent=True)
        kind = str(fail.get("kind") or "")
        if kind in LIMIT_KINDS:
            route = hosting.split(self.doc["connection"])[0]
            from harness import providers

            a = providers.adapter(route)
            reset = fail.get("reset_at")
            return self._stop("plan_limit", sent=True, route=route,
                              route_name=a.name if a else route,
                              reset_at=reset if isinstance(reset, int | float) else None,
                              unknown_reset=not isinstance(reset, int | float))
        if kind == "request_bound" and str(fail.get("code") or "") == "haskapRequestBound":
            return self._stop("planning_requests", sent=True)
        if str(fail.get("code") or "") == "haskapPlanningSpend":
            return self._stop("planning_spend", sent=True)
        if kind == "auth_expired":
            route = hosting.split(self.doc["connection"])[0]
            from harness import providers

            a = providers.adapter(route)
            return self._stop("plan_auth", sent=True, route=route,
                              route_name=a.name if a else route,
                              card=a.card if a else "")
        why = (fail.get("detail") or fail.get("message") or fail.get("label") or "no detail")
        return self._stop("failed", sent=True, why=str(why)[:600])

    # Returns: A stop of ``kind`` in the person's words: {"kind", "error" (what happened, one
    #   sentence), "recovery" (what to do), "sent" (whether the turn reached the provider), "at",
    #   and the kind's own fields: route, route_name, reset_at, unknown_reset for a plan_limit;
    #   used and limit for planning_requests; route, route_name, card for plan_auth}.
    def _stop(self, kind: str, *, sent: bool, why: str = "", **fields) -> dict:
        who = AGENT_NAMES.get(self.AGENT, self.AGENT)
        # The plan as a sentence names it ("the ChatGPT plan", but "Kimi Code").
        name = fields.get("route_name") or "plan"
        the = "" if fields.get("route") == "kimi-code" else "the "
        if kind == "plan_limit":
            error = f"{who} could not answer: {the}{name} has reached its usage limit."
            recovery = ("Retry this saved message after the limit resets, or choose another "
                        f"model for {who} in Agents & workflows."
                        if not fields.get("unknown_reset") else
                        f"{(the + name)[:1].upper()}{(the + name)[1:]} did not say when it "
                        "resets. Choose Try again when you are ready: it allows one attempt, "
                        "then retry this saved message.")
        elif kind == "planning_requests":
            used, limit = self.requests_used(), self.request_allowance()
            fields.update(used=used, limit=limit, new_limit=min(limit * 2, MOST_REQUESTS))
            error = (f"{who} paused before sending: this conversation used {used} of its "
                     f"{limit} model requests.")
            recovery = (f"Approve the larger budget ({fields['new_limit']} requests in all, for "
                        "this conversation only) to retry this saved message, or leave it "
                        "stopped.")
        elif kind == "planning_spend":
            limit = self.spend_allowance()
            used = self._spent()
            fields.update(used_usd=round(used, 4), limit_usd=limit,
                          new_limit_usd=min(limit * 2, MOST_USD))
            error = (f"{who} paused before sending: this conversation spent ${used:.2f} of "
                     f"its ${limit:.2f} spending limit on the connection's key.")
            recovery = (f"Approve the larger budget (${fields['new_limit_usd']:.2f} in all, for "
                        "this conversation only) to retry this saved message, or leave it "
                        "stopped.")
        elif kind == "stopped":
            error = f"You stopped {who}’s turn before it answered."
            recovery = "Your message is kept. Retry this saved message when you are ready."
        elif kind == "declined":
            error, recovery = saying_text(fields["say"], english=True), "Your message is kept."
        elif kind == "plan_auth":
            error = f"{who} could not answer: {the}{name} needs to be signed in again."
            recovery = f"Reconnect {the}{name} in Model providers, then retry this saved message."
        else:
            error = f"{who}’s turn did not finish: {why or 'no detail'}"
            recovery = "Retry this saved message."
        if not sent and kind != "stopped":
            recovery += " Nothing was sent."
        return {"kind": kind, "error": error, "recovery": recovery, "sent": sent, "at": _now(),
                **fields}

    # Records ``stop`` on the conversation (with the turn's text, ``prompt``, to retry) and a
    #   Haskap message saying it, closes the session when the turn reached it, and saves.
    # Errors: TurnStopped, always, with the stop's words.
    def _stopped(self, stop: dict, prompt: str, images: list[str] | None = None) -> None:
        if stop["sent"]:
            self.close()
        with self.mu:
            self.doc["pending"] = None
            self.doc["stop"] = {**stop, "prompt": prompt, "images": list(images or [])}
        self.add("haskap", stop["error"], stop=stop["kind"])
        self._end_turn("stopped")
        self.save()
        raise TurnStopped(stop["error"])

    # Returns: Whether this turn did something already (a call recorded besides a move to another
    #   model): then it is not run again on another model, which would do it twice.
    def _acted(self) -> bool:
        t = getattr(self, "_turn", None) or {}
        return any(a.get("kind") != "model_switch" for a in t.get("actions") or [])

    # Moves this turn to the next model on Haskap's list (spread.backup: its profile's models,
    #   then the other connected plans; at most MOST_TRIES in all) after its model failed with
    #   ``why``: said as a step of its turn ("Moved to another model: Opus 5.5 → GPT-6.2 · at
    #   capacity"), never a message; the conversation stays on the model that answers.
    # Inputs: to, the model it goes to, when that is decided (harness.haskap_agents.declined).
    # Returns: Whether it moved (``tried`` gains the new model).
    def _fall_back(self, tried: list[str], why: str, to: str = "") -> bool:
        from harness.haskap_agents import spread

        if self._chosen_since(tried):
            return True
        if len(tried) >= MOST_TRIES:
            return False
        with self.mu:
            nxt = to or spread.backup(self.doc, "haskap", tried)
        if not nxt or hosting.refusal(nxt):
            return False
        with contextlib.suppress(Exception):
            rec = activity.Recorder(self.id, self.root, "haskap",
                                    AGENT_NAMES.get(self.AGENT, self.AGENT))
            a = rec.start("model_switch", {
                "from": spread.name_of(tried[-1]), "to": spread.name_of(nxt),
                "why": " ".join(str(why).split())[:120]})
            rec.finish(a, str(why), False)
        self.close()
        with self.mu:
            if self._chosen_since(tried):
                return True
            self.doc["connection"] = self.moved_to = nxt
            self.doc["host"] = hosting.host_of(nxt)
            self.doc["effort"] = None
        tried.append(nxt)
        return True

    # Returns: Whether the person chose another model since the last of ``tried`` was: the turn goes to that one (now in
    #   ``tried``), and to no other.
    def _chosen_since(self, tried: list[str]) -> bool:
        with self.mu:
            chosen = str(self.doc["connection"])
        if chosen == tried[-1]:
            return False
        tried.append(chosen)
        return True

    # Opens the turn's session (see _open), moving to the next model while one does not open.
    # Inputs: ``noted``, whether the turn is on the record already ("pending").
    # Returns: Whether the session is new.  Errors: as _open; TurnStopped when none opens.
    def _open_or_fall_back(self, opener, tried: list[str], stop_ev, text: str, images, noted: bool) -> bool:
        while True:
            try:
                return self._open(opener)
            except hosting.HostUnavailable as exc:
                if self._chosen_since(tried):
                    continue
                if not noted and len(tried) == 1:
                    raise
                # (The person chose it while this turn was on its way: their message is kept, and why is said.)
                self._stopped(self._stop("failed", sent=False, why=str(exc)), text, images)
            except Exception as exc:  # noqa: BLE001 - a session that did not open is a stop too
                fail = getattr(exc, "failure", None)
                failure = (fail.view() if hasattr(fail, "view")
                           else {"detail": f"{type(exc).__name__}: {exc}"})
                why = str((failure or {}).get("detail") or exc)
                if not stop_ev.is_set() and self._fall_back(tried, why):
                    continue
                self._stopped(self._stop_of({"status": "failed", "failure": failure}, False),
                              text, images)

    # Ends the turn this conversation records now (activity), as ``state``; once.
    def _end_turn(self, state: str) -> None:
        t, self._turn = getattr(self, "_turn", None), None
        if t:
            with contextlib.suppress(Exception):
                activity.end_turn(self.id, self.root, t, state)

    # Runs one turn of the agent with ``text`` (what the person said, already recorded).
    # Inputs: ``opener`` a session opener (broker.session's signature) or None; ``held``, whether the caller holds it
    #   already (hold).
    # Returns: The view after the turn.
    # Errors: Busy while another turn runs; TurnStopped (an AgentError) when the turn did not
    #   finish or was not sent: kept as the conversation's "stop" with ``text`` to retry, and said
    #   as a Haskap message; the next turn opens a new session.
    def run(self, text: str, opener=None, images: list[str] | None = None, *,
            held: bool = False) -> dict:
        if held:
            return self._run(text, opener, images)
        lock = _lock(self.id)
        if not lock.acquire(blocking=False):
            raise Busy("Someone is speaking in this conversation; wait for them to finish.")
        try:
            with self.at_work():
                return self._run(text, opener, images)
        finally:
            lock.release()

    # Runs the turn run says. (Hold the conversation's lock.)
    def _run(self, text: str, opener, images: list[str] | None) -> dict:
        with _STOP_MU:
            stop_ev = _STOPS.setdefault(self.id, threading.Event())
        # What this turn does is recorded call by call while it runs (activity).
        self._turn = None
        with contextlib.suppress(Exception):
            self._turn = activity.begin_turn(self.id, self.root, "haskap",
                                             AGENT_NAMES.get(self.AGENT, self.AGENT))
        # Haskap's reply as it is written, for the page (drafts): given to its session as
        # ``on_text``; a session that streams nothing leaves it empty. Closed when the turn ends.
        draft = drafts.Writer(self.id, "haskap")
        try:
            # The models it tried this turn: one that fails moves it to the next on its list
            # (_fall_back), said only as a step of its turn.
            tried = [str(self.doc["connection"])]
            # (One that declines to answer: by its own rules, harness.haskap_agents.declined.)
            turned, self.moved_to = declined.Turn(self, "haskap"), ""
            while True:
                held = self._held(stop_ev.is_set())
                if held is not None and held["kind"] == "plan_limit" \
                        and self._fall_back(tried, "its plan is at its usage limit"):
                    continue
                if held is not None:
                    self._stopped(held, text, images)
                break
            waited = self.before_turn(stop_ev)
            if stop_ev.is_set():
                # Stopped while it waited: nothing is sent.
                self._stopped(self._stop("stopped", sent=False), text, images)
            noted = False
            while True:
                fresh = self._open_or_fall_back(opener, tried, stop_ev, text, images, noted)
                session = self.session
                spoken = [m for m in self.doc["messages"] if not m.get("stop")]
                first = fresh and len(spoken) > 1
                cards = self.unseen_cards()
                if first:
                    cards = ""          # the transcript already holds every card, in order
                from harness.crews import chat as crew_chat
                from harness.crews import planning as crew_planning

                # (A teammate's message in a crew's conversation is given as theirs; in a crew
                # this Haskap hosts, the crew note says who is in it and what each Haskap can
                # run.)
                try:
                    crew_note = crew_planning.note(self.doc)
                except Exception:  # noqa: BLE001 - a note that cannot be made is left out
                    crew_note = ""
                # (What the person said is on the disk before the archive has it, and before a summary that may take
                # minutes is written for a new session.)
                with self.mu:
                    self.doc["pending"] = {"prompt": text, "images": list(images or []),
                                           "at": _now()}
                    self.doc["updated"] = _now()
                    self._write()
                noted = True
                prompt = (self.memory_head(first, opener) + (self.transcript() if first else "")
                          + (cards + "\n\n" if cards else "") + self.turn_note()
                          + self.memory_note() + crew_note + crew_chat.prompt_text(text)
                          + (f"\n\n{waited}" if waited else ""))
                self._this_turn = {"asked": False}
                left = None if self.on_plan() else max(self.request_allowance()
                                                       - self.requests_used(), 1)
                if stop_ev.is_set():
                    # Stopped while the session opened: nothing is sent.
                    self._stopped(self._stop("stopped", sent=False), text, images)
                if fresh:
                    self.save()
                else:
                    self._written()
                chosen = self._chosen_since(tried)
                closed = session is None or self.session is not session
                if chosen or closed:
                    # Before anything was sent the person chose another model, or closed its session (files to read, the
                    # memory on or off): the turn goes on in a new session, as the next one would.
                    held = self._held(stop_ev.is_set())
                    if held is not None:
                        self._stopped(held, text, images)
                if closed:
                    continue
                done = threading.Event()
                threading.Thread(target=self._stop_watch, args=(stop_ev, done, session), daemon=True,
                                 name=f"stop-{self.id}").start()
                # (A model tried after another failed writes its own reply from the start.)
                draft.reset()
                try:
                    r = session.turn(text=prompt, images=list(images or []),
                                     output_schema=None,
                                     effort=self.doc.get("effort") or None,
                                     timeout=TURN_SECONDS, cancelled=stop_ev.is_set,
                                     max_requests=left, on_text=draft)
                except Exception as exc:  # noqa: BLE001 - every failure is recorded and said
                    r = {"status": "failed",
                         "failure": {"detail": f"{type(exc).__name__}: {exc}"}}
                finally:
                    done.set()
                with self.mu:
                    usage = self.doc["usage"]
                    usage["requests"] = self.requests_used() + int(
                        (r.get("requests") if isinstance(r, dict) else 0) or 0)
                    if isinstance(r, dict) and isinstance(r.get("usd"), int | float):
                        usage["usd"] = round(float(r["usd"]), 6)
                if isinstance(r, dict) and (r.get("context") or {}).get("compactions"):
                    # Its client condensed the thread: what it was given is given again.
                    self.given.forget()
                status = r.get("status") if isinstance(r, dict) else ""
                if status != "completed" and not stop_ev.is_set():
                    # Not the person's Stop, and no failure of its model's, which stays the one the person chose.
                    why = ("its session was closed while it answered" if self.session is not session else
                           "it was interrupted while it answered" if status == "interrupted" else "")
                    if why:
                        self._stopped(self._stop("failed", sent=True, why=f"{why}. Your message is kept."), text, images)
                to = None if stop_ev.is_set() else turned.next(r, tried, acted=self._acted())
                if to and self._fall_back(tried, "it declined to answer", to):
                    continue
                if status == "completed":
                    break
                # (A turn that completed as Stop was pressed keeps its answer.)
                stop = self._stop_of(r, stop_ev.is_set())
                if to is not None:
                    # (Its provider gave no words to keep: what happened is said in their place.)
                    if declined.of(r) is not None:
                        stop = self._stop("declined", sent=True, say=turned.words())
                    turned.back()
                elif stop["kind"] not in KEEP_STOPS and not self._acted() \
                        and self._fall_back(tried, stop.get("why") or stop["error"]):
                    continue
                self._stopped(stop, text, images)
            u = r.get("usage") or {}
            with self.mu:
                usage["turns"] += 1
                usage["input_tokens"] += int(u.get("input_tokens") or u.get("inputTokens") or 0)
                usage["output_tokens"] += int(u.get("output_tokens") or u.get("outputTokens")
                                              or 0)
                # (Kept until here, also while it went from one model to another: a Haskap that ends before says so, with Retry.)
                self.doc["pending"] = self.doc["stop"] = None
                turned.tell(tried[-1])
                # Its message takes its draft's place in one step (drafts): the finished text is
                # what is kept, never the draft.
                self.add(self.AGENT, str(r.get("text") or "").strip())
                draft.close()
            self.after_turn()
            turned.back()
            self._end_turn("done")
            self.save()
            self.memory_after(opener)
            return self.view()
        finally:
            # (Finished, failed or stopped: no draft outlives its turn.)
            draft.close()
            self._end_turn("stopped")
            with _STOP_MU:
                _STOPS.pop(self.id, None)

    # While a turn runs: once the person's Stop (``stop_ev``) is set, the runtime is asked to
    #   interrupt the turn (the session's ``cancelled``); a turn still running STOP_GRACE
    #   seconds later (a runtime that missed the interrupt, as one sent while its turn was
    #   starting) has its session's runtime ended, which ends the turn. Returns once ``done``.
    def _stop_watch(self, stop_ev: threading.Event, done: threading.Event, s) -> None:
        while not done.is_set():
            if stop_ev.wait(0.2):
                break
        if done.is_set() or done.wait(STOP_GRACE):
            return
        with contextlib.suppress(Exception):   # ending it never fails the conversation
            (s.cut if hasattr(s, "cut") else s.close)()

    # Runs again the turn kept as the conversation's stop, with its saved text (the person's
    #   message is not recorded twice).
    # Returns: The view after the turn.  Errors: AgentError when no turn is waiting to be
    #   retried; as run.
    def retry(self, opener=None) -> dict:
        self._cut_off()
        stop = self.doc.get("stop") or {}
        if not stop.get("prompt"):
            raise AgentError("there is no stopped turn to retry")
        return self.run(stop["prompt"], opener,
                        images=[p for p in stop.get("images") or [] if Path(p).is_file()])

    # Approves the larger budget for a conversation paused at its request allowance (twice the
    #   allowance, at most MOST_REQUESTS), and retries the saved turn.
    # Returns: The view after the turn.  Errors: AgentError when it is not paused there; as run.
    def approve_more(self, opener=None) -> dict:
        stop = self.doc.get("stop") or {}
        if stop.get("kind") not in ("planning_requests", "planning_spend"):
            raise AgentError("this conversation is not paused at its model requests or its "
                             "spending limit")
        with contextlib.suppress(Exception):     # the ledger never stops the approval
            from harness.haskap_agents import ledger

            n = len(ledger.of(self.id, root=self.root)["approvals"])
            ledger.update(self.id, {
                "kind": "approval", "key": f"budget:{n + 1}", "decision": "approved",
                "what": "The larger budget for this conversation ("
                + ("spending limit" if stop["kind"] == "planning_spend" else "model requests")
                + ")"}, root=self.root)
        if stop.get("kind") == "planning_spend":
            with self.mu:
                self.doc["spend_limit"] = min(self.spend_allowance() * 2, MOST_USD)
            self.add("haskap", f"You approved the larger budget: ${self.doc['spend_limit']:.2f} "
                               "in all on the connection's key, for this conversation.",
                     stop="approved")
            self.save()
            return self.retry(opener)
        with self.mu:
            self.doc["request_limit"] = min(self.request_allowance() * 2, MOST_REQUESTS)
        self.add("haskap", f"You approved the larger budget: {self.doc['request_limit']} model "
                           "requests in all, for this conversation.", stop="approved")
        self.save()
        return self.retry(opener)

    # Called after a turn's reply is recorded (by subclass).
    def after_turn(self) -> None:
        pass


# Returns: A verdict card as one line of text (what the agent is given).
def card_text(c: dict) -> str:
    pts = "; ".join(c.get("points") or [])
    return (f"{c['name']} ({c['verdict']}, on task version {c.get('task_version', 0)}): "
            f"{c['summary']}" + (f" Points: {pts}" if pts else ""))


# Returns: The conversation ``cid`` of class ``cls``: the open one in this process, else
#   read from the store.
# Errors: AgentError for an id that is not one, or a record that cannot be read.
def load(cls, cid: str, root: Path | None = None) -> Conversation:
    live = _LIVE.get(cid)
    if live is not None and isinstance(live, cls):
        return live
    if not isinstance(cid, str) or not _ID.match(cid) or not cid.startswith(cls.KIND + "-"):
        raise AgentError(f"{cid!r} is not a {cls.KIND} conversation")
    path = store(root) / f"{cid}.json"
    # (Nobody writes the record between its reading and what it is said to hold: Conversation._counted.)
    with contextlib.suppress(keeping.Deleted), keeping.kept(cid, root):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AgentError(f"conversation {cid} cannot be read: {exc}") from None
        if not isinstance(doc, dict) or doc.get("id") != cid or doc.get("kind") != cls.KIND:
            raise AgentError(f"conversation {cid} is not one this version reads")
        return cls(doc, root)
    raise AgentError(f"conversation {cid} cannot be read: it was deleted")


# Conversation ``cid`` of ``cls`` for a with-block that notes something and then runs its turn (Conversation.run, ``held``),
#   however long the noting takes: read once nobody speaks in it, the block's alone, and open in this process until it ends
#   (Conversation.at_work), so what is changed meanwhile is changed in it, never in a copy read from the disk.
# Yields: It, or None when someone still speaks in it after ``wait`` seconds.  Errors: as load.
@contextlib.contextmanager
def hold(cls, cid: str, root: Path | None = None, *, wait: float = 0.0):
    lock = _lock(cid)
    if not lock.acquire(timeout=wait):
        yield None
        return
    try:
        conv = load(cls, cid, root)
        with conv.at_work():
            yield conv
    finally:
        # (A Stop of a block that ended before its turn reaches no later turn.)
        with _STOP_MU:
            _STOPS.pop(cid, None)
        lock.release()


# Applies ``fn(conv)`` to conversation ``cid`` of ``cls`` and saves it, also while someone speaks in it: then to the open one,
#   which that turn writes too. Where neither can be had, someone holds it who has not opened it; waited for, at most ``wait``
#   seconds.  Returns: Whether it was applied.  Errors: as load.
def note_in(cls, cid: str, root: Path | None, fn, *, wait: float) -> bool:
    lock, end = _lock(cid), time.monotonic() + wait
    while True:
        mine = lock.acquire(timeout=0.05)
        try:
            conv = load(cls, cid, root) if mine else open_now(cid)
            if conv is not None:
                # (Under ``mu`` an open conversation stays the open one: Conversation._rest.)
                with conv.mu:
                    here = mine or open_now(cid) is conv
                    if here:
                        fn(conv)
                        conv.doc["updated"] = _now()
                        wrote = conv._write()
                if here:
                    if wrote:
                        conv._written()
                    return True
        finally:
            if mine:
                lock.release()
        if time.monotonic() > end:
            return False


# Counts ``n`` model requests made beside conversation ``conv`` (its summary's) in its record as it is now: ``conv`` may
#   be closed, and its record an old one, which is never written. A turn that goes on has them in what it saves.
def count_requests(conv: Conversation, n: int) -> None:
    with contextlib.suppress(keeping.Deleted, AgentError):
        with keeping.kept(conv.id, conv.root) as kept:
            kept.asked += n
        for one in {conv, _LIVE.get(conv.id) or conv}:
            one.count_beside()
        _keep_requests(conv)


# Writes the requests counted beside conversation ``conv`` in its record, unless a turn goes on, which saves them.
# Returns: Whether they are on the disk.  Errors: keeping.Deleted; AgentError for a record that cannot be read.
def _keep_requests(conv: Conversation) -> bool:
    cid, root = conv.id, conv.root
    with keeping.kept(cid, root) as kept:
        if kept.written >= kept.asked:
            return True
    lock = _lock(cid)
    if not lock.reap():
        return False
    try:
        live = _LIVE.get(cid)
        if live is not None:
            live._write()
        else:
            # (Without a session it is read, changed and written in one go.)
            with keeping.kept(cid, root):
                load(type(conv), cid, root)._write()
    finally:
        lock.unreap()
    return True


# Returns once the requests counted beside conversation ``conv`` are on the disk, whoever wrote them: a turn may have been
#   about to end as they came. (For a thread of its own.)
def await_requests(conv: Conversation) -> None:
    with contextlib.suppress(keeping.Deleted, AgentError):
        while not _keep_requests(conv):
            time.sleep(BESIDE_SECONDS)


# Returns: Every saved conversation of ``kind`` (newest first): id, kind, title, state,
#   connection, created, updated, speaking (a turn runs in this process now), stop (the kind of
#   the turn kept to retry, or ""),
#   runs (the runs started from its plan: [{run_id, at}]).
def listing(kind: str, root: Path | None = None) -> list[dict]:
    out = []
    for _f, doc in heads(kind, root):
        # (A conversation a voice call started is "Voice call" until the person says something.)
        title = ((doc.get("task") or {}).get("title") or (doc.get("workflow") or {}).get("name")
                 or str(doc.get("request") or "")[:80]
                 or ("Voice call" if doc.get("started_on_call") else ""))
        cid = str(doc.get("id") or "")
        stop = doc.get("stop") if isinstance(doc.get("stop"), dict) else {}
        if not stop and isinstance(doc.get("pending"), dict) and not _lock(cid).locked():
            stop = {"kind": "failed"}            # cut off by a restart (Conversation._cut_off)
        out.append({"id": cid, "kind": doc.get("kind"), "title": title,
                    "state": doc.get("state"), "connection": doc.get("connection"),
                    "created": doc.get("created"), "updated": doc.get("updated"),
                    "speaking": _lock(cid).locked(), "stop": str(stop.get("kind") or ""),
                    "runs": [{"run_id": str(r.get("run_id") or ""), "at": r.get("at")}
                             for r in doc.get("runs") or [] if isinstance(r, dict)]})
    return sorted(out, key=lambda r: -(r.get("updated") or 0))


# Returns: Whether a voice call on conversation ``cid`` is live in this process (its session
#   then counts as in use); True when that cannot be told, so nothing is closed on a guess.
def _on_call(cid: str) -> bool:
    try:
        from harness.voice import call

        return call.get(cid) is not None
    except Exception:  # noqa: BLE001 - not known: held as on a call
        _log.debug("could not tell whether %s is on a call", cid, exc_info=True)
        return True


# Closes the session of ``conv`` when it has been idle for IDLE_SECONDS: no one holds the
#   conversation's lock (no turn, guest's turn or edit), no Stop waits for a turn starting, and
#   no voice call on it is live. The close holds the lock (``_TurnLock.reap``), and what was
#   checked is checked again under it.
# Returns: Whether it was closed.  Errors: what Conversation.close raises.
def _close_if_idle(conv: Conversation) -> bool:
    cid = conv.id
    if conv.session is None or conv.idle_for() < IDLE_SECONDS or _on_call(cid):
        return False
    lock = _lock(cid)
    with _STOP_MU:
        if cid in _STOPS or not lock.reap():
            return False
    try:
        idle = conv.idle_for()
        if (_LIVE.get(cid) is not conv or conv.session is None or idle < IDLE_SECONDS
                or _on_call(cid)):
            return False
        conv.close()
        _log.debug("closed the idle session of %s (idle %.0f s)", cid, idle)
        return True
    finally:
        lock.unreap()


# Closes every session open in this process that has been idle for IDLE_SECONDS (see
#   _close_if_idle). One that cannot be closed is logged and the others go on.
# Returns: The ids of the conversations whose session was closed.
def close_idle() -> list[str]:
    closed = []
    for conv in list(_LIVE.values()):
        try:
            if _close_if_idle(conv):
                closed.append(conv.id)
        except Exception:  # noqa: BLE001 - never breaks a conversation; the next pass tries again
            _log.debug("closing the idle session of %s failed", getattr(conv, "id", "?"),
                       exc_info=True)
    return closed


# The idle-session reaper: close_idle every ``every`` seconds on one daemon thread, until
#   stopped (the UI server starts it and stops it with itself). A failure is logged and the next
#   pass tries again.
class Reaper:
    def __init__(self, every: float = REAP_SECONDS):
        self.every = every
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # Starts the thread once (its first pass after ``every`` seconds).
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="haskap-idle-sessions",
                                            daemon=True)
            self._thread.start()

    # Stops the thread after the pass in progress; waits up to ``wait`` seconds for it to end.
    def stop(self, wait: float = 0.0) -> None:
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(wait)

    # Whether its thread runs.
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            try:
                from harness.haskap_agents import recall

                close_idle()
                recall.rest(REAP_SECONDS)
            except Exception:  # noqa: BLE001 - the next pass tries again
                _log.debug("idle-session reaper pass failed", exc_info=True)


__all__ = ("IDLE_SECONDS", "MAX_QUESTIONS", "AgentError", "Busy", "Conversation", "Reaper",
           "card_text", "close_idle", "listing", "load", "skill", "store")
