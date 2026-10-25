# harness/decide/turn_stream.py
# Purpose: Writes and reads the per-turn stream file that shows the Task Planner's reply while it is written.
# Used by: harness.agents.reply_stream (Writer, FieldText, HiddenSections), harness.ui.server (read).
# The turn's process (`harness spec-turn`) writes the user-facing part of the streamed
# answer here as it arrives, and the UI server reads it back (GET
# /api/session/<sid>/stream). File: <tickets root>/sessions/streams/<session id>/<turn
# id>.jsonl; the turn id is the session operation's id, so a reload, a second tab or a
# retried request reads the same file. Only the latest turn's file is kept. Format: JSON
# Lines, each with seq (1, 2, 3, ... without gaps), turn and type: start {v, session, ts};
# attempt {streamed, reason, ts} (the text so far is discarded; streamed false means this
# route does not stream and the reply arrives whole in the session); delta {text}; end
# {outcome, ts} with outcome answered (the reply is saved in the session first),
# unanswered, failed or stopped. A turn whose process ended without an end line is read as
# ended by the server from the session's record. Never written here: reasoning or thinking,
# tool calls other than finish, or any field of finish but `reply`. A draft is not a reply
# until the session has it. No SDK, litellm or HTTP imports.

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from harness.decide.spec_session import sessions_root

FORMAT = 1
STREAMS = "streams"
OUTCOMES = ("answered", "unanswered", "failed", "stopped")
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# JSON's one-character escapes.
_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n",
            "r": "\r", "t": "\t"}


# A session or turn id that is not usable as a path part.
class StreamError(ValueError):
    pass


# Returns: The current UTC time in ISO 8601.
def _now() -> str:
    return datetime.now(UTC).isoformat()


# Returns: The stream file of one turn.
# Errors: StreamError when either id is not 1 to 64 letters, digits, "_" or "-".
def path_for(tickets_root: Path, session_id: str, turn_id: str) -> Path:
    if not (_ID.match(session_id or "") and _ID.match(turn_id or "")):
        raise StreamError(f"not a usable session or turn id: {session_id!r} {turn_id!r}")
    return sessions_root(tickets_root) / STREAMS / session_id / f"{turn_id}.jsonl"


# Appends one turn's lines from the process taking the turn; the file is held open for the
# turn. Text deltas are gathered for up to `every` seconds or `most` characters and written as
# one line, and anything gathered is written before an attempt, the end, and each flush.
# Each line is flushed as it is written; `ended` stops later deltas and ends.
class Writer:
    # Opens the turn's file. A new file gets its start line and the session's other stream files
    #   are removed; an existing one continues its seq.
    # Errors: StreamError through path_for; OSError when the file cannot be opened.
    def __init__(self, tickets_root: Path, session_id: str, turn_id: str, *,
                 every: float = 0.05, most: int = 400, clock=time.monotonic):
        self.path = path_for(tickets_root, session_id, turn_id)
        self.turn = turn_id
        self.every, self.most, self._clock = every, most, clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not self.path.exists()
        self.seq = 0 if fresh else _last_seq(self.path)
        self._fh = open(self.path, "a", encoding="utf-8")  # noqa: SIM115 - held for the turn
        self._pending: list[str] = []
        self._since = clock()
        self.ended = False
        if fresh:
            for old in self.path.parent.glob("*.jsonl"):
                if old != self.path:
                    old.unlink(missing_ok=True)
            self._line({"v": FORMAT, "type": "start", "session": session_id, "ts": _now()})

    # Writes one line with the next seq and flushes it.
    def _line(self, fields: dict) -> None:
        self.seq += 1
        self._fh.write(json.dumps({"seq": self.seq, "turn": self.turn, **fields}) + "\n")
        self._fh.flush()

    # Writes what was gathered, then an attempt line.
    def attempt(self, streamed: bool, reason: str = "") -> None:
        self.flush()
        self._line({"type": "attempt", "streamed": bool(streamed), "reason": reason,
                    "ts": _now()})

    # Gathers user-facing text, writing it when `every` seconds passed or `most` characters
    #   gathered; ignored when empty or after the end.
    def delta(self, text: str) -> None:
        if not text or self.ended:
            return
        self._pending.append(text)
        if (self._clock() - self._since >= self.every
                or sum(len(t) for t in self._pending) >= self.most):
            self.flush()

    # Writes the gathered text as one delta line, if any, and restarts the timer.
    def flush(self) -> None:
        if self._pending:
            text, self._pending = "".join(self._pending), []
            self._line({"type": "delta", "text": text})
        self._since = self._clock()

    # Writes the end line once and fsyncs the file; later calls do nothing.
    # Errors: ValueError for an outcome not in OUTCOMES.
    def end(self, outcome: str) -> None:
        if self.ended:
            return
        if outcome not in OUTCOMES:
            raise ValueError(f"not an outcome: {outcome!r}")
        self.flush()
        self._line({"type": "end", "outcome": outcome, "ts": _now()})
        os.fsync(self._fh.fileno())
        self.ended = True

    # Writes what was gathered and closes the file.
    def close(self) -> None:
        self.flush()
        self._fh.close()


# Returns: The highest seq in a stream file (lines that do not parse are skipped).
def _last_seq(path: Path) -> int:
    seq = 0
    for ln in path.read_text(encoding="utf-8").splitlines():
        try:
            seq = max(seq, int(json.loads(ln).get("seq") or 0))
        except (ValueError, AttributeError):
            continue
    return seq


# ------------------------------------------------------------------ reading

# A stream file as read so far: inode, byte offset, last seq, the current attempt's seq and
# streamed flag, its text parts, and the outcome.
class _State:
    # Starts an empty state for the file with inode `ino`.
    def __init__(self, ino: int):
        self.ino = ino
        self.offset = 0
        self.seq = 0
        self.since = 0                      # seq of the current attempt's line
        self.streamed = False
        self.parts: list[tuple[int, str]] = []
        self.outcome = ""

    # Applies one event in seq order (older or repeated seqs are ignored): an attempt resets the
    #   text, a delta adds to it, an end sets the outcome.
    def take(self, ev: dict) -> None:
        seq = int(ev.get("seq") or 0)
        if seq <= self.seq:
            return
        self.seq = seq
        kind = ev.get("type")
        if kind == "attempt":
            self.since, self.streamed, self.parts = seq, bool(ev.get("streamed")), []
        elif kind == "delta" and isinstance(ev.get("text"), str):
            self.parts.append((seq, ev["text"]))
        elif kind == "end":
            self.outcome = str(ev.get("outcome") or "ended")


_CACHE: dict[Path, _State] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 64


# Returns: The file's state, reading only what was appended since the last read (cached per
#   path, at most _CACHE_MAX entries; a replaced or shrunk file is read again) and only
#   complete lines; None when it cannot be read.
def _state(path: Path) -> _State | None:
    try:
        st = path.stat()
    except OSError:
        return None
    with _CACHE_LOCK:
        cur = _CACHE.get(path)
        if cur is None or cur.ino != st.st_ino or st.st_size < cur.offset:
            cur = _State(st.st_ino)
        if st.st_size > cur.offset:
            try:
                with open(path, "rb") as fh:
                    fh.seek(cur.offset)
                    data = fh.read(st.st_size - cur.offset)
            except OSError:
                return None
            # Only complete lines: a line being written is read next time.
            end = data.rfind(b"\n") + 1
            for ln in data[:end].splitlines():
                try:
                    ev = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(ev, dict):
                    cur.take(ev)
            cur.offset += end
        _CACHE.pop(path, None)
        _CACHE[path] = cur
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
        return cur


# Returns: What a page needs to show a turn's draft: seq, the current attempt's text so far,
#   the deltas after `after` (the page's last seq), `reset` when the page's text predates the
#   current attempt, streamed, started, done and outcome. Started False when there is no file.
# Errors: StreamError through path_for.
def read(tickets_root: Path, session_id: str, turn_id: str, *, after: int = 0) -> dict:
    st = _state(path_for(tickets_root, session_id, turn_id))
    if st is None:
        return {"turn": turn_id, "seq": 0, "since": 0, "reset": after > 0, "text": "",
                "deltas": [], "streamed": False, "started": False, "done": False,
                "outcome": ""}
    after = max(int(after), 0)
    return {"turn": turn_id, "seq": st.seq, "since": st.since, "reset": after < st.since,
            "text": "".join(t for _, t in st.parts),
            "deltas": [{"seq": s, "text": t} for s, t in st.parts if s > after],
            "streamed": st.streamed, "started": True, "done": bool(st.outcome),
            "outcome": st.outcome}


# ----------------------------------------------------- the reply, as it streams

# Decodes the value of one top-level string field of a JSON object as the object's text
# arrives in pieces of any size: how the `reply` of the finish tool call is read from its
# streamed arguments. A character scanner, not a parser: it tracks strings, escapes (\uXXXX
# and surrogate pairs included, wherever a piece ends), nesting and the current top-level
# key. A value that is not a string yields nothing; `done` is set after the field's string.
class FieldText:
    # Starts scanning for `field`.
    def __init__(self, field: str):
        self.field = field
        self._stack: list[str] = []
        self._in_str = False
        self._is_key = False
        self._capture = False
        self._esc: str | None = None
        self._high: int | None = None
        self._key: list[str] = []
        self._last_key = ""
        self._expect_key = False
        self.done = False

    # Returns: The newly decoded text of the field in this piece ("" otherwise).
    def feed(self, text: str) -> str:
        out: list[str] = []
        for ch in text:
            if self._in_str:
                self._string_char(ch, out)
            elif ch == '"':
                top = self._stack == ["{"]
                self._in_str = True
                self._is_key = top and self._expect_key
                self._capture = (top and not self._is_key and not self.done
                                 and self._last_key == self.field)
                self._key = []
            elif ch in "{[":
                self._stack.append(ch)
                self._expect_key = ch == "{" and len(self._stack) == 1
            elif ch in "}]":
                if self._stack:
                    self._stack.pop()
            elif self._stack == ["{"]:
                if ch == ",":
                    self._expect_key = True
                elif ch == ":":
                    self._expect_key = False
        return "".join(out)

    # Handles one character inside a string: escapes, the closing quote, or text.
    def _string_char(self, ch: str, out: list[str]) -> None:
        if self._esc is not None:
            if self._esc == "":
                if ch == "u":
                    self._esc = "u"
                    return
                self._esc = None
                self._put(_ESCAPES.get(ch, ch), out)
                return
            self._esc += ch
            if len(self._esc) < 5:
                return
            try:
                unit = int(self._esc[1:], 16)
            except ValueError:
                unit = 0xFFFD
            self._esc = None
            self._unit(unit, out)
            return
        if ch == "\\":
            self._esc = ""
        elif ch == '"':
            self._lone_high(out)
            self._in_str = False
            if self._is_key:
                self._last_key = "".join(self._key)
            if self._capture:
                self._capture, self.done = False, True
        else:
            self._put(ch, out)

    # Handles one \u code unit, joining surrogate pairs; a lone surrogate becomes U+FFFD.
    def _unit(self, unit: int, out: list[str]) -> None:
        if 0xD800 <= unit <= 0xDBFF:
            self._lone_high(out)
            self._high = unit
        elif 0xDC00 <= unit <= 0xDFFF and self._high is not None:
            pair = 0x10000 + ((self._high - 0xD800) << 10) + (unit - 0xDC00)
            self._high = None
            self._emit(chr(pair), out)
        elif 0xDC00 <= unit <= 0xDFFF:
            self._put("�", out)
        else:
            self._put(chr(unit), out)

    # Emits U+FFFD for a pending high surrogate that was not followed by a low one.
    def _lone_high(self, out: list[str]) -> None:
        if self._high is not None:
            self._high = None
            self._emit("�", out)

    # Emits decoded text after resolving a pending high surrogate.
    def _put(self, s: str, out: list[str]) -> None:
        self._lone_high(out)
        self._emit(s, out)

    # Adds text to the key being read or to the captured output.
    def _emit(self, s: str, out: list[str]) -> None:
        if self._is_key:
            self._key.append(s)
        elif self._capture:
            out.append(s)


# Removes <think>...</think> sections from plain text as it arrives in pieces (some models
# write reasoning inline; it is never shown). A piece that ends part-way through a tag is
# held until the next piece says what it is.
class HiddenSections:
    OPEN, CLOSE = "<think>", "</think>"

    # Starts outside any hidden section.
    def __init__(self):
        self._held = ""
        self._hidden = False

    # Returns: The visible text of this piece.
    def feed(self, text: str) -> str:
        buf, out = self._held + text, []
        self._held = ""
        while buf:
            tag = self.CLOSE if self._hidden else self.OPEN
            at = buf.find(tag)
            if at >= 0:
                if not self._hidden:
                    out.append(buf[:at])
                buf, self._hidden = buf[at + len(tag):], not self._hidden
                continue
            keep = next((n for n in range(min(len(tag) - 1, len(buf)), 0, -1)
                         if tag.startswith(buf[-n:])), 0)
            if not self._hidden:
                out.append(buf[:len(buf) - keep])
            self._held = buf[len(buf) - keep:] if keep else ""
            break
        return "".join(out)

    # Returns: At the end of an answer, the text held for a tag that never came ("" when it was
    #   inside a hidden section).
    def end(self) -> str:
        held, self._held = self._held, ""
        hidden, self._hidden = self._hidden, False
        return "" if hidden else held
