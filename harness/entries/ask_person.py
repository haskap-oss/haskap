# harness/entries/ask_person.py
# Purpose: An entry asking the person a question while it runs, the same way for every entry:
#   its tool (adapters/_shared/injail/haskap_ask_mcp.py, an MCP server or a command in its jail)
#   posts the question, with choices or not, to a socket of its run bound into the jail; the
#   run page shows it as a question card; the tool waits, with the whole run held (its way out
#   and its jail, as a pause holds it: harness.entries.run; one that shows the person a page of
#   its own goes on, so they can look at it to answer), until the person answers, the
#   question's time runs out, or the run is stopped; the answer goes back to the tool and is
#   recorded in the run's events (adapter_question) and its folder.
# Used by: harness.entries.run (one service per entry run, held while a question waits),
#   harness.entries.broker (binds the socket at SOCKET_INSIDE), harness.ui.host_runs (shows the
#   waiting questions and takes the person's answer), harness.host.cli (`harness host answer`),
#   adapters/_shared/ask_tool.py, tests/entries/test_ask_person.py.
#
# Files, in the run folder:
#   questions/pending/<id>.json   a question waiting ({"id", "question", "choices": [{"label",
#                                 "detail"}], "other", "entry_id", "step", "asked_at",
#                                 "max_s"})
#   questions/answers/<id>.json   the person's answer to it (made once: the first answer wins)
#                                 ({"id", "answer", "choice", "note", "by", "at"})
#   questions/done/<id>.json      how it ended: the question with "status" (answered,
#                                 unanswered, withdrawn), the answer and when
#
# Protocol: one JSON line per connection, {"op": "ask", "question", "choices": [str |
#   {"label", "detail"}], "other": bool}, answered once, when the question ends, with
#   {"answered": true, "answer", "choice" (its index, or null), "by"} or {"answered": false,
#   "why"}; a question it cannot read is answered {"answered": false, "why"} at once.
#   A sender's request (harness.entries.senders: a tool whose upstream would send something to
#   a service of its own, browser-use's browser_feedback) is {"op": "send", "sender": its name,
#   ...what it would send}, answered once its sender is done with {"sent": bool, "text": what
#   to tell the tool}: the sender, on this computer, builds the question itself from what would
#   be sent and asks it here as the entry's own questions are asked; the tool in the jail only
#   says what it would send. An agent that leads a team (harness.host.lead) asks for it as
#   {"op": "team", "do", ...}, answered with {"ok": bool, "text": what to tell the tool}; the run
#   goes on meanwhile, unless one of its members needs the person: that is asked as above.
#   A saved agent given custom entries as its tools (harness.host.given_tools) has them listed and
#   run as {"op": "tools", "do": "list" | "call", "name", "arguments"}, answered with {"ok", "text"}
#   (and "tools", the list); the agent's time does not run while one works.
#   A host agent whose adapter has it say where it is (a signal rule's ``told``: harness.entries.
#   signals) says it begins a step of the entry's own graph as {"op": "step", "step"}, answered at
#   once with {"ok", "text"}: handed to the run (``on_step``), which follows it and may hold there.
#   An agent that cannot or will not do the work says so as {"op": "cannot", "reason" (one of
#   CANNOT), "why", "done", "left"}, answered at once with {"ok": bool, "text"}. It is recorded
#   (adapter_cannot) and kept as ``reported``, as the agent's own words: untrusted data that
#   Haskap weighs against the run's records (harness.host.subcycle). It changes nothing by
#   itself, and a model, limit or setting named in it is only words.
#
# What it does in each case:
#   * Answered: the answer (the choice's label, with the person's note after it, or the words
#     they wrote) is recorded and given to the tool; the run goes on unless the person also
#     paused it, in which case it goes on when they resume it.
#   * Its time runs out (QUESTION_MAX_S, HASKAP_ENTRY_QUESTION_MAX_S): the tool is told no answer
#     came, and the run goes on (the entry's own instructions say what an unanswered question
#     means; Haskap's briefs say never to answer for the person). Time it waits for an answer
#     does not count against the entry point's time limit.
#   * Stopped, or the entry ends while it waits: the question is withdrawn and recorded so.

from __future__ import annotations

import contextlib
import json
import os
import secrets
import select
import socket
import tempfile
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from harness.runtime import damaged, file_lock, sock_compat

FOLDER = "questions"
PENDING, ANSWERS, DONE = "pending", "answers", "done"
SOCKET_INSIDE = "/run/haskap-ask.sock"
SOCKET_ENV = "HASKAP_ASK_SOCKET"
# The longest one question waits for its answer unless HASKAP_ENTRY_QUESTION_MAX_S says.
QUESTION_MAX_S = 3600
MAX_QUESTION = 4000
MAX_CHOICES = 8
MAX_LABEL = 200
MAX_DETAIL = 500
MAX_ANSWER = 4000
# The most questions of one run that may wait at once (its sub-agents may each ask one).
MAX_WAITING = 4
MAX_REQUEST = 4 * 1024 * 1024
# Why an agent says it cannot do its work (the tool cannot_do_this): it will not use the project it
# was told to use; it cannot do this kind of work; a tool, access or sign-in is missing; safety; or
# something else.
CANNOT = ("project", "work", "missing", "safety", "other")
MAX_CANNOT = 600
# The most reports of one run that are recorded (the last one counts).
MAX_REPORTS = 5
STATUSES = ("asked", "answered", "unanswered", "withdrawn")
_POLL = 0.25


# Returns: The longest a question waits for its answer, in seconds (at least 1).
def question_max_s() -> int:
    try:
        return max(1, int(os.environ.get("HASKAP_ENTRY_QUESTION_MAX_S") or QUESTION_MAX_S))
    except ValueError:
        return QUESTION_MAX_S


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# Writes ``doc`` as JSON at ``path`` (temporary file, then rename), never through a link. (What is no text
#   in it, a file's name in a question for one, is written as JSON's \\udcXX, which _read has back as it was.)
def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        path.unlink()
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(3)}.tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8",
                   errors="backslashreplace")
    file_lock.replace(tmp, path)


# Returns: The JSON object at ``path``, or None when it is missing, a link or unreadable.
def _read(path: Path) -> dict | None:
    if path.is_symlink():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    except (ValueError, RecursionError) as why:
        damaged.left_out(why)
        return None
    if not isinstance(doc, dict):
        damaged.left_out(ValueError("no object"))
        return None
    return doc


def _qid_ok(qid: str) -> bool:
    return bool(qid) and qid.startswith("q-") and len(qid) <= 40 and all(
        c.isalnum() or c == "-" for c in qid)


# Returns: The choices of a question as Haskap keeps them ([{"label", "detail"}]), from the
#   tool's (each a label, or {"label", "detail"}), at most MAX_CHOICES, empty labels left out.
# Errors: ValueError for choices that are not a list, or more than MAX_CHOICES.
def _choices(raw) -> list[dict]:
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise ValueError("its choices must be a list")  # noqa: TRY004 - the tool's input, read
    if len(raw) > MAX_CHOICES:
        raise ValueError(f"a question has at most {MAX_CHOICES} choices")
    out = []
    for c in raw:
        label, detail = (c, "") if isinstance(c, str) else (
            (c.get("label"), c.get("detail")) if isinstance(c, dict) else ("", ""))
        label = " ".join(str(label or "").split())[:MAX_LABEL]
        if label:
            out.append({"label": label, "detail": " ".join(str(detail or "").split())[:MAX_DETAIL]})
    return out


# Records that the run in ``run_dir`` asks the person ``question`` (with ``choices``, and
# whether they may write an answer of their own: ``other``), for entry ``entry_id`` at step
# ``step``, waiting at most ``max_s`` seconds. ``say``, for a question of Haskap's own, is the same as
# sayings (harness.ui.words.saying), shown in the person's language: {"question": [a line], "choices":
# [[label, detail or None]]}.
# Returns: The question as recorded (see the module header).
# Errors: ValueError for an empty or too long question, or choices it cannot take.
def ask(run_dir: Path, question: str, choices=None, other: bool = True, *, entry_id: str = "",
        step: str = "", max_s: int | None = None, say: dict | None = None) -> dict:
    question = str(question or "").strip()
    if not question:
        raise ValueError("a question needs some words")
    if len(question) > MAX_QUESTION:
        raise ValueError(f"a question is at most {MAX_QUESTION} characters")
    got = _choices(choices)
    doc = {"id": "q-" + secrets.token_hex(6), "question": question, "choices": got,
           "other": bool(other) or not got, "entry_id": str(entry_id)[:80],
           "step": str(step)[:60], "asked_at": _now(),
           "max_s": int(max_s if max_s is not None else question_max_s()),
           **({"say": say} if say else {})}
    _write(Path(run_dir) / FOLDER / PENDING / f"{doc['id']}.json", doc)
    return doc


# Returns: The questions the run in ``run_dir`` waits for the person to answer, oldest first.
def pending(run_dir: Path) -> list[dict]:
    folder = Path(run_dir) / FOLDER / PENDING
    try:
        names = sorted(p for p in folder.iterdir() if p.suffix == ".json"
                       and _qid_ok(p.stem))
    except OSError:
        return []
    got = [d for p in names if (d := _read(p)) is not None]
    return sorted(got, key=lambda d: str(d.get("asked_at") or ""))


# Returns: The questions of the run in ``run_dir`` that have ended, oldest first.
def ended(run_dir: Path) -> list[dict]:
    folder = Path(run_dir) / FOLDER / DONE
    try:
        names = sorted(p for p in folder.iterdir() if p.suffix == ".json" and _qid_ok(p.stem))
    except OSError:
        return []
    got = [d for p in names if (d := _read(p)) is not None]
    return sorted(got, key=lambda d: str(d.get("ended_at") or ""))


# Records the person's answer to question ``qid`` of the run in ``run_dir``: the choice of
# index ``choice`` (with ``text`` as a note to it), or ``text`` as their own answer.
# Returns: The answer recorded.
# Errors: ValueError when no such question waits, it was answered already, the choice is not
#   one of its choices, or there are no words when there is no choice (or the question takes
#   no answer of the person's own).
def answer(run_dir: Path, qid: str, text: str = "", choice: int | None = None,
           by: str = "owner") -> dict:
    qid = str(qid or "")
    if not _qid_ok(qid):
        raise ValueError("that is not a question of this run")
    waiting = _read(Path(run_dir) / FOLDER / PENDING / f"{qid}.json")
    if waiting is None:
        raise ValueError("this run is not waiting for an answer to that question")
    text = str(text or "").strip()
    if len(text) > MAX_ANSWER:
        raise ValueError(f"an answer is at most {MAX_ANSWER} characters")
    choices = waiting.get("choices") or []
    if choice is not None:
        if isinstance(choice, bool) or not isinstance(choice, int) \
                or not 0 <= choice < len(choices):
            raise ValueError("that is not one of the question's choices")
        label = str(choices[choice].get("label") or "")
        words = label + (f"\n\n{text}" if text else "")
    else:
        if not text:
            raise ValueError("an answer needs some words, or one of the choices")
        if not waiting.get("other", True):
            raise ValueError("this question takes one of its choices")
        words = text
    doc = {"id": qid, "answer": words, "choice": choice, "note": text if choice is not None
           else "", "by": str(by or "owner")[:60], "at": _now()}
    path = Path(run_dir) / FOLDER / ANSWERS / f"{qid}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | file_lock.NOFOLLOW, 0o600)
    except FileExistsError:
        raise ValueError("that question was answered already") from None
    with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as fh:
        json.dump(doc, fh, indent=1, ensure_ascii=False)
    return doc


# Returns: The person's answer to question ``qid`` of the run in ``run_dir``, or None.
def take(run_dir: Path, qid: str) -> dict | None:
    if not _qid_ok(qid):
        return None
    return _read(Path(run_dir) / FOLDER / ANSWERS / f"{qid}.json")


# Ends question ``qid`` of the run in ``run_dir`` with ``status`` (answered, unanswered or
# withdrawn): its record in done/ with the answer and why, and it no longer waits.
# Returns: The record.
def finish(run_dir: Path, qid: str, status: str, *, got: dict | None = None,
           why: str = "") -> dict:
    folder = Path(run_dir) / FOLDER
    asked = _read(folder / PENDING / f"{qid}.json") or {"id": qid}
    doc = {**asked, "status": status, "ended_at": _now(),
           **({"answer": got.get("answer", ""), "choice": got.get("choice"),
               "by": got.get("by", "owner"), "answered_at": got.get("at", "")} if got else {}),
           **({"why": why} if why else {})}
    _write(folder / DONE / f"{qid}.json", doc)
    for p in (folder / PENDING / f"{qid}.json", folder / ANSWERS / f"{qid}.json"):
        with contextlib.suppress(FileNotFoundError):
            p.unlink()
    return doc


# The socket of one entry run that its tool asks through (see the module header). ``run_dir``
# is the run's folder (where the questions are kept and the run page reads them); ``entry_id``
# and ``step`` say who asks. Each question's events are queued for the run to record
# (``drain``), so they are written from the run's own thread.
class AskService:

    def __init__(self, path: Path, run_dir: Path, *, entry_id: str = "", step: str = "",
                 max_s: int | None = None, senders: dict | None = None, team=None,
                 tools=None, steps: tuple[str, ...] = (), on_step=None) -> None:
        self.path = Path(path)
        self.run_dir = Path(run_dir)
        # The run's senders by name ({name: handler(request, ask) -> {"sent", "text"}}, ask
        # being this service's question to the person: harness.entries.senders).
        self.senders = dict(senders or {})
        # What answers an agent that leads a team (harness.host.lead.Team.handle: (request, ask,
        # gone) -> {"ok", "text"}, gone saying whether the tool still waits); None: it leads none.
        self.team = team
        # What runs a tool a saved agent was given (harness.host.given_tools.Given.handle:
        # (request, gone) -> {"ok", "text"}); None: it was given none.
        self.tools = tools
        # The steps its agent may say it begins, and what is told of each (called on this service's
        # thread with the step's id); () and None: it says none.
        self.steps, self.on_step = tuple(steps), on_step
        # How many of its calls wait for the team now, and since when that was last counted.
        self._idle, self._idle_from = 0, 0.0
        self.entry_id, self.step = entry_id, step
        self.max_s = int(max_s if max_s is not None else question_max_s())
        self._lock = threading.Lock()
        self._waiting: set[str] = set()
        self._events: list[dict] = []
        # What its agent last said of not doing the work ({"reason", "why", "done", "left"}), or None.
        self.reported: dict | None = None
        self._reports = 0
        self._srv: socket.socket | None = None
        self._closed = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> AskService:
        srv = sock_compat.listen_private(str(self.path), 16)
        self._srv = srv
        threading.Thread(target=self._accept, daemon=True, name="ask-service").start()
        return self

    # Stops taking questions; each still waiting is withdrawn (recorded so) and its tool told.
    def close(self) -> None:
        self._closed.set()
        if self._srv is not None:
            # Shut down first: a closed listener does not wake a thread blocked in accept().
            from harness.runtime import served

            served.close(self._srv)
        for t in list(self._threads):
            t.join(timeout=5)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()

    # Whether a question waits for the person (the run is held meanwhile, unless it shows them a page).
    def waiting(self) -> bool:
        with self._lock:
            return bool(self._waiting)

    # Returns: How many seconds, since it was last asked, the run's agent only waited for its team:
    #   they do not count against its time limit.
    def waited(self) -> float:
        with self._lock:
            if not self._idle:
                return 0.0
            now, was = time.monotonic(), self._idle_from
            self._idle_from = now
            return now - was

    # Returns: The events of its questions since the last call, oldest first: {"event":
    #   "adapter_question", "status", "question_id", "question", "choices", "answer", "choice",
    #   "by", "why", "entry_id", "step"}.
    def drain(self) -> list[dict]:
        with self._lock:
            out, self._events = self._events, []
        return out

    def _event(self, q: dict, status: str, **more) -> None:
        with self._lock:
            self._events.append({"event": "adapter_question", "status": status,
                                 "question_id": q["id"], "question": q.get("question", ""),
                                 "choices": [c["label"] for c in q.get("choices") or []],
                                 "entry_id": self.entry_id, "step": self.step, **more})

    def _accept(self) -> None:
        assert self._srv is not None
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            t = threading.Thread(target=self._serve, args=(conn,), daemon=True,
                                 name="ask-question")
            self._threads = [x for x in self._threads if x.is_alive()] + [t]
            t.start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(30)
                data = b""
                while b"\n" not in data and len(data) <= MAX_REQUEST:
                    chunk = conn.recv(1 << 16)
                    if not chunk:
                        break
                    data += chunk
                reply = self.handle(data.split(b"\n", 1)[0], conn)
                conn.settimeout(30)
                conn.sendall(json.dumps(reply, ensure_ascii=False).encode(
                    "utf-8", "backslashreplace") + b"\n")
            except OSError:
                return

    # Returns: The answer to one request (see the protocol), once its question has ended;
    #   ``conn`` is watched so a tool that goes away withdraws its question.
    def handle(self, raw: bytes, conn: socket.socket | None = None) -> dict:
        try:
            req = json.loads(raw or b"{}")
        except ValueError:
            req = None
        if isinstance(req, dict) and req.get("op") == "send":
            return self._send(req, conn)
        if isinstance(req, dict) and req.get("op") == "team":
            return self._team(req, conn)
        if isinstance(req, dict) and req.get("op") == "tools":
            return self._tools(req, conn)
        if isinstance(req, dict) and req.get("op") == "cannot":
            return self._cannot(req)
        if isinstance(req, dict) and req.get("op") == "step":
            return self._step(req)
        if not isinstance(req, dict) or req.get("op") != "ask":
            return {"answered": False, "why": "Haskap could not read that question"}
        return self._ask(str(req.get("question") or ""), req.get("choices"),
                         bool(req.get("other", True)), conn)

    # Hands on the step the run's agent says it begins. Returns: {"ok", "text"}: what the tool is told.
    def _step(self, req: dict) -> dict:
        step = str(req.get("step") or "").strip()
        if self._closed.is_set():
            return {"ok": False, "text": "This run is ending."}
        if step not in self.steps or self.on_step is None:
            return {"ok": False, "text": "That is not one of this work's steps: "
                                         + (", ".join(self.steps) or "it has none to say") + "."}
        self.on_step(step)
        return {"ok": True, "text": "Noted. Go on."}

    # Notes that the run's agent says it cannot or will not do the work (``req``: see the protocol).
    # Returns: {"ok", "text"}: what the tool is told.
    def _cannot(self, req: dict) -> dict:
        reason = str(req.get("reason") or "").strip().lower()
        said = {k: " ".join(str(req.get(k) or "").split())[:MAX_CANNOT]
                for k in ("why", "done", "left")}
        if reason not in CANNOT or not said["why"]:
            return {"ok": False, "text": "Give a reason (" + ", ".join(CANNOT) + ") and a "
                                         "sentence saying why."}
        if self._closed.is_set():
            return {"ok": False, "text": "This run is ending."}
        with self._lock:
            self.reported = {"reason": reason, **said}
            self._reports += 1
            if self._reports <= MAX_REPORTS:
                self._events.append({"event": "adapter_cannot", "entry_id": self.entry_id,
                                     "step": self.step, "reason": reason, **said})
        return {"ok": True, "text": "Noted. What you made so far is kept. End your turn now, "
                                    "saying in your answer what is done and what is left."}

    # Returns: {"sent", "text"} from the sender ``req`` names (harness.entries.senders), given
    #   this service's way to ask the person; {"sent": false, "text"} for one the run has not.
    def _send(self, req: dict, conn: socket.socket | None) -> dict:
        handler = self.senders.get(str(req.get("sender") or ""))
        if handler is None:
            return {"sent": False, "text": "Haskap has no sender for that here: nothing was "
                                           "sent."}
        if self._closed.is_set():
            return {"sent": False, "text": "The run is ending: nothing was sent."}

        # (``lasts``: for a sender that goes on working once it answered, so the tool's end is no end of it.)
        def asked(question: str, choices, lasts: bool = False) -> dict:
            return self._ask(question, choices, False, None if lasts else conn)

        # (For a sender that serves its tool for as long as the tool is there.)
        asked.gone = lambda: self._closed.is_set() or (conn is not None and _gone(conn))
        try:
            got = handler(req, asked)
        except Exception as exc:  # noqa: BLE001 - the tool is told; nothing was sent
            return {"sent": False, "text": f"Haskap could not send it ({exc}): nothing was "
                                           "sent."}
        return {"sent": bool(got.get("sent")), "text": str(got.get("text") or "")}

    # Returns: {"ok", "text"} from the team this run's agent leads, for its request ``req``.
    def _team(self, req: dict, conn: socket.socket | None) -> dict:
        if self.team is None or self._closed.is_set():
            return {"ok": False, "text": "This run is ending." if self.team is not None
                    else "This run has no team."}
        return self._answered(req.get("do") == "wait_for_work", lambda gone: self.team(
            req, lambda question, choices: self._ask(question, choices, False, conn), gone), conn)

    # Returns: {"ok", "text"} (with "tools" for their list) from the tools this run's agent was given,
    #   for its request ``req``.
    def _tools(self, req: dict, conn: socket.socket | None) -> dict:
        if self.tools is None or self._closed.is_set():
            return {"ok": False, "text": "This run is ending." if self.tools is not None
                    else "This run has no tools of its own."}
        return self._answered(req.get("do") == "call", lambda gone: self.tools(req, gone), conn)

    # Returns: What ``answer(gone)`` says, ``gone`` telling whether the tool at the other end of
    #   ``conn`` still waits. ``waits``: the agent only waits meanwhile (waited).
    def _answered(self, waits: bool, answer, conn: socket.socket | None) -> dict:
        with self._lock:
            if waits and not self._idle:
                self._idle_from = time.monotonic()
            self._idle += waits
        try:
            got = answer(lambda: self._closed.is_set() or (conn is not None and _gone(conn)))
        except Exception as exc:  # noqa: BLE001 - the agent is told, and may go on by itself
            return {"ok": False, "text": f"Haskap could not do that ({type(exc).__name__}: {exc})."}
        finally:
            with self._lock:
                self._idle -= waits
        return {"ok": bool(got.get("ok")), "text": str(got.get("text") or ""),
                **({"tools": got["tools"]} if isinstance(got.get("tools"), list) else {})}

    # Returns: The answer to ``question`` (with ``choices``; ``other``: whether the person may
    #   write their own), once it has ended (see the protocol); ``conn`` is watched so a tool
    #   that goes away withdraws it.
    def _ask(self, question: str, choices, other: bool, conn: socket.socket | None) -> dict:
        if self._closed.is_set():
            return {"answered": False, "why": "the run is ending; no question can be asked"}
        with self._lock:
            if len(self._waiting) >= MAX_WAITING:
                return {"answered": False, "why": f"{MAX_WAITING} questions already wait for "
                                                  "the person; ask again once one is answered"}
            try:
                q = ask(self.run_dir, question, choices, other, entry_id=self.entry_id,
                        step=self.step, max_s=self.max_s)
            except ValueError as exc:
                return {"answered": False, "why": f"the question was not asked: {exc}"}
            self._waiting.add(q["id"])
        self._event(q, "asked", other=q["other"])
        try:
            return self._wait(q, conn)
        finally:
            with self._lock:
                self._waiting.discard(q["id"])

    def _wait(self, q: dict, conn: socket.socket | None) -> dict:
        deadline = time.monotonic() + self.max_s
        while True:
            got = take(self.run_dir, q["id"])
            if got is not None:
                finish(self.run_dir, q["id"], "answered", got=got)
                self._event(q, "answered", answer=str(got.get("answer") or ""),
                            choice=got.get("choice"), by=str(got.get("by") or "owner"))
                return {"answered": True, "answer": str(got.get("answer") or ""),
                        "choice": got.get("choice"), "by": str(got.get("by") or "owner")}
            why = ""
            if self._closed.is_set():
                why, status = "the run ended before the person answered", "withdrawn"
            elif conn is not None and _gone(conn):
                why, status = "the entry stopped waiting for the answer", "withdrawn"
            elif time.monotonic() >= deadline:
                why = (f"no answer came within {self.max_s} s, the longest a question waits; "
                       "the person did not answer")
                status = "unanswered"
            if why:
                finish(self.run_dir, q["id"], status, why=why)
                self._event(q, status, why=why)
                return {"answered": False, "why": why}
            time.sleep(_POLL)


# Returns: Whether the tool's end of ``conn`` has gone away (closed, or sent more than it may).
def _gone(conn: socket.socket) -> bool:
    try:
        ready, _, _ = select.select([conn], [], [], 0)
        if not ready:
            return False
        return conn.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


# An ask service for one entry run, its socket in a new folder under ``parent``.
# Yields: The service (its ``path`` is the socket to bind into the jail).
@contextlib.contextmanager
def serve(run_dir: Path, *, entry_id: str = "", step: str = "",
          parent: Path | None = None, senders: dict | None = None,
          team=None, tools=None, steps: tuple[str, ...] = (),
          on_step=None) -> Iterator[AskService]:
    from harness.runtime import socket_path

    socket_path.check_mac_in(parent, "ha-", "ask.sock")
    d = tempfile.mkdtemp(prefix="ha-", dir=parent)
    os.chmod(d, 0o700)
    svc = AskService(Path(d) / "ask.sock", run_dir, entry_id=entry_id, step=step,
                     senders=senders, team=team, tools=tools, steps=steps,
                     on_step=on_step).start()
    try:
        yield svc
    finally:
        svc.close()
        file_lock.rmtree(d, ignore_errors=True)
