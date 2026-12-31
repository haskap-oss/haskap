# harness/runtime/realtime.py
# Purpose: OpenAI's Realtime API (a websocket session: GET /v1/realtime?model=..., upgraded) for
#   an entry's own client, through Haskap's proxy on an OpenAI grant, paid by the OpenAI API key:
#   the websocket framing both ways (RFC 6455, no extensions), the pinned prices
#   (config/realtime-prices.yaml), the session's meter, and the session itself (Session). Each
#   response is a request of its own: counted against the run's request limit and its step's cap,
#   and held at its worst case under the step's cap, the day's cap on keys and the run's spending
#   limit before it is let run. One the client asks for (response.create) is given an output limit
#   (max_output_tokens, lowered to the bound); its worst case is everything the conversation holds
#   so far, as Haskap bounds it, at the highest input rate, and its output limit at the highest
#   output rate. Each is charged from its response.done usage and recorded.
# Used by: harness.runtime.proxy (_Handler._realtime), tests/providers/test_realtime.py,
#   tests/providers/test_realtime_waits.py.
#
# A response with no room only for what other requests are held at waits for them, and the session
# goes on meanwhile: every other message passes, in its order. It is sent once there is room, for
# the conversation as it is then; a response.cancel (that names no other response) or the session's end
# ends the wait. One the server starts itself (its turn detection) runs already: without room it is
# cancelled, and, where it was only to wait, asked for again once that has ended and there is room,
# unless the person spoke again or the client cancelled or asked for one itself.
#
# Once a cap is spent, whatever others are held at, OpenAI is told to begin none by itself (each would cost
# something before it is cancelled), and the client is told why, once: what is said is still heard and written
# down. Each time the person has spoken it is looked at again, and with room OpenAI answers by itself from there on;
# what was just said Haskap asks it to answer. The client is shown the settings it asked for throughout.

from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import json
import os
import secrets
import socket
import struct
import threading
import time
from pathlib import Path

from harness.platform import native

ROUTES = ("/realtime", "/v1/realtime")
PRICES_FILE = Path(__file__).resolve().parents[2] / "config" / "realtime-prices.yaml"
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
TEXT, BINARY, CLOSE, PING, PONG, CONT = 0x1, 0x2, 0x8, 0x9, 0xA, 0x0
MAX_MESSAGE = 32 * 1024 * 1024
CONNECT = ("OpenAI's Realtime voices are made with an OpenAI API key, and none is connected: "
           "connect one in Settings, Model providers.")


class FrameError(ValueError):
    pass


@functools.lru_cache(maxsize=1)
def table() -> dict:
    return native.yaml(PRICES_FILE.read_text(encoding="utf-8")) or {}


# Returns: The pinned price of Realtime model ``model`` (a dated snapshot as its model), or None.
def price_of(model: str) -> dict | None:
    rows = table().get("models") or {}
    name = model if model in rows else next(
        (m for m in sorted(rows, key=len, reverse=True) if model.startswith(m + "-")), None)
    row = rows.get(name) if name else None
    return {k: float(v) / 1e6 for k, v in row.items()} if isinstance(row, dict) else None


# Returns: The Sec-WebSocket-Accept for a client's Sec-WebSocket-Key.
def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


# Returns: A new Sec-WebSocket-Key.
def new_key() -> str:
    return base64.b64encode(os.urandom(16)).decode()


# Returns: One frame of ``opcode`` carrying ``payload``, masked (a client's) when ``mask``.
def frame(opcode: int, payload: bytes, mask: bool) -> bytes:
    head = bytes([0x80 | opcode])
    n = len(payload)
    bit = 0x80 if mask else 0
    if n < 126:
        head += bytes([bit | n])
    elif n < 65536:
        head += bytes([bit | 126]) + struct.pack(">H", n)
    else:
        head += bytes([bit | 127]) + struct.pack(">Q", n)
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


def _exact(f, n: int) -> bytes:
    data = f.read(n)
    if data is None or len(data) < n:
        raise EOFError("the websocket ended")
    return data


# Returns: (fin, opcode, payload) of the next frame read from binary file ``f`` (unmasked).
# Errors: EOFError when the stream ends; FrameError for a frame past MAX_MESSAGE or with
#   reserved bits set (no extension is negotiated).
def read_frame(f) -> tuple[bool, int, bytes]:
    b0, b1 = _exact(f, 2)
    if b0 & 0x70:
        raise FrameError("a websocket frame uses an extension none was agreed for")
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack(">H", _exact(f, 2))[0]
    elif n == 127:
        n = struct.unpack(">Q", _exact(f, 8))[0]
    if n > MAX_MESSAGE:
        raise FrameError("a websocket frame is too large")
    key = _exact(f, 4) if b1 & 0x80 else b""
    data = _exact(f, n) if n else b""
    if key:
        data = bytes(b ^ key[i % 4] for i, b in enumerate(data))
    return bool(b0 & 0x80), b0 & 0x0F, data


# Returns: (opcode, payload) of the next whole message read from ``f``: control frames as they
#   come, a fragmented message joined.
def read_message(f) -> tuple[int, bytes]:
    fin, op, data = read_frame(f)
    if op >= 0x8 or fin:
        return op, data
    parts = [data]
    while True:
        fin, nxt, more = read_frame(f)
        if nxt >= 0x8:
            # (A control frame between fragments is answered by the caller; rare enough that
            # it is passed on as the message here.)
            return nxt, more
        parts.append(more)
        if sum(len(p) for p in parts) > MAX_MESSAGE:
            raise FrameError("a websocket message is too large")
        if fin:
            return op, b"".join(parts)


# Returns: What one response's ``usage`` (its response.done's) costs at ``price``.
def cost(price: dict, usage: dict) -> float:
    i = usage.get("input_token_details") if isinstance(usage.get("input_token_details"),
                                                       dict) else {}
    o = usage.get("output_token_details") if isinstance(usage.get("output_token_details"),
                                                        dict) else {}
    cached = i.get("cached_tokens_details") if isinstance(i.get("cached_tokens_details"),
                                                          dict) else {}
    text_in, audio_in = int(i.get("text_tokens") or 0), int(i.get("audio_tokens") or 0)
    image_in = int(i.get("image_tokens") or 0)
    ctext, caudio = int(cached.get("text_tokens") or 0), int(cached.get("audio_tokens") or 0)
    if not i and usage.get("input_tokens"):
        text_in = int(usage["input_tokens"])          # no detail: all at the text rate...
        audio_in = 0
    text_out, audio_out = int(o.get("text_tokens") or 0), int(o.get("audio_tokens") or 0)
    if not o and usage.get("output_tokens"):
        audio_out = int(usage["output_tokens"])       # ...and all output at the audio rate
    return (max(0, text_in - ctext) * price["text_input"]
            + ctext * price["cached_text_input"]
            + max(0, audio_in - caudio) * price["audio_input"]
            + caudio * price["cached_audio_input"]
            + image_in * price.get("image_input", price["text_input"])
            + text_out * price["text_output"] + audio_out * price["audio_output"])


# One session's meter: how much input its conversation may hold (Haskap's bound: a token a
# character of text, audio_tokens_per_second a second of audio, the output so far), and the
# responses reserved and not yet done.
class Meter:
    def __init__(self, model: str, price: dict):
        self.model, self.price = model, price
        self.held = 0                 # the conversation's input bound, tokens
        self.instructions = 0
        t = table()
        self.max_out = int(t.get("max_output_tokens") or 4096)
        self.tps = float(t.get("audio_tokens_per_second") or 20)

    def _audio(self, b64: str) -> int:
        seconds = len(b64) * 3 / 4 / 48_000
        return int(seconds * self.tps) + 1

    def _content(self, parts) -> int:
        n = 0
        for p in parts or []:
            if not isinstance(p, dict):
                continue
            for k in ("text", "transcript"):
                if isinstance(p.get(k), str):
                    n += len(p[k])
            if isinstance(p.get("audio"), str):
                n += self._audio(p["audio"])
            if p.get("type") == "input_image":
                n += 1600
        return n

    # Reads a client event (its JSON ``doc``): what it adds to the conversation, and for a
    # response it asks for, its output limit set within the bound.
    # Returns: The output tokens of a response it asks for (the event changed in place), or 0.
    def client(self, doc: dict) -> int:
        kind = doc.get("type")
        if kind == "session.update":
            s = doc.get("session") if isinstance(doc.get("session"), dict) else {}
            if isinstance(s.get("instructions"), str):
                self.instructions = len(s["instructions"])
        elif kind == "conversation.item.create":
            item = doc.get("item") if isinstance(doc.get("item"), dict) else {}
            self.held += self._content(item.get("content")) + len(str(item.get("output") or ""))
        elif kind == "input_audio_buffer.append" and isinstance(doc.get("audio"), str):
            self.held += self._audio(doc["audio"])
        elif kind == "response.create":
            r = doc.setdefault("response", {}) if isinstance(doc.get("response", {}), dict) \
                else {}
            given = r.get("max_output_tokens", r.get("max_response_output_tokens"))
            limit = given if isinstance(given, int) and 0 < given <= self.max_out else self.max_out
            r.pop("max_response_output_tokens", None)
            r["max_output_tokens"] = limit
            if isinstance(r.get("instructions"), str):
                self.held += len(r["instructions"])
            self.held += self._content(r.get("input"))
            return limit
        return 0

    # Returns: The most a response with ``out`` output tokens may cost now.
    def worst(self, out: int) -> float:
        p = self.price
        rate_in = max(p["text_input"], p["audio_input"], p.get("image_input", 0.0))
        rate_out = max(p["text_output"], p["audio_output"])
        return (self.held + self.instructions + 256) * rate_in + out * rate_out

    # Notes a response's usage: its output joins the conversation.
    def done(self, usage: dict) -> float:
        self.held += int(usage.get("output_tokens") or 0)
        return cost(self.price, usage)


# Why a response is not sent, where that is no limit's refusal: what it waited for ended.
class _Ended(str):
    pass


# What a hold that may not wait says where only what others are held at is in the way.
WAITS = _Ended("it waits for room")
# What the responses of one session that wait for room may hold in memory, a small one at this much.
MAX_WAITING, SMALL = MAX_MESSAGE, 2048
POLL_S = 0.25


# One response of a session: asked for by ``doc``, a response.create, or (None) begun by the server.
class _Response:
    def __init__(self, session: Session, out: int, doc: dict | None, own: bool = False):
        from harness.runtime.proxy import CallRecord

        grant = session.grant
        self.rid = "req-" + secrets.token_hex(6)
        self.out, self.doc = out, doc
        self.own = own                  # asked for again by Haskap, for one of the server's
        self.size = SMALL
        self.over = ""                  # why it is not wanted any more
        self.refused = ""               # why the server's was cancelled
        self.again = False              # whether that one is asked for again
        self.taken = False              # whether it counts in the run's request limit
        self.worst = 0.0
        self.held: str | None = None    # its hold under the day's cap
        self.reserved: float | None = None
        self.asked = self.began = time.monotonic()
        self.rec = CallRecord(
            grant_id=grant.grant_id, role=grant.role, builder_id=grant.builder_id, provider="openai",
            route=session.route, status=0, model=session.model, call_id=grant.call_id,
            request_id=self.rid, billing="api")


# One session between its two sockets, both upgraded: the client's (``handler``'s) and OpenAI's (``up``, read
# through ``uf``). ``gate`` keeps what goes to OpenAI in order, ``wire`` what goes to the client; ``book`` is held
# for the meter and the lists of responses alone, never while waiting or asking for another lock.
class Session:
    def __init__(self, handler, grant, model: str, route: str, meter: Meter, up, uf):
        self.handler, self.grant, self.model, self.route = handler, grant, model, route
        self.state, self.ledger = handler.state, handler.state.ledger
        self.meter, self.up, self.uf = meter, up, uf
        self.gate, self.wire, self.book = threading.RLock(), threading.Lock(), threading.Lock()
        self.closed = threading.Event()
        self.waiting: list[_Response] = []      # in the order they were asked for
        self.pending: list[_Response] = []      # sent, in order, until each is created
        self.by_id: dict[str, _Response] = {}   # created, until each is done
        self.waiter: threading.Thread | None = None
        # How OpenAI notices that the person has spoken (the session's turn_detection, as OpenAI has it; None: it does
        # not), whether the session names that outside its "audio", and what the client has it do by itself then.
        self.turns: dict | None = None
        self.flat = False
        self.itself: dict = {}
        self.quiet = False              # whether it was told to begin no response by itself, and whether ever
        self.hushed = False
        self.commits = 0                # what the client says ends a turn, not yet confirmed

    # Runs it until either side ends it.
    def run(self) -> None:
        reader = threading.Thread(target=self._from_client, daemon=True)
        reader.start()
        try:
            while not self.closed.is_set():
                op, data = read_message(self.uf)
                if op == PING:
                    self._to_up(PONG, data)
                    continue
                if op == TEXT:
                    data = self._from_openai(data)
                self._to_client(op, data)
                if op == CLOSE:
                    break
        except (EOFError, OSError, FrameError, ValueError):
            pass
        finally:
            self._end()
            reader.join(timeout=5)
            with self.book:
                waiter = self.waiter
            if waiter is not None:
                waiter.join(timeout=5)
            with contextlib.suppress(OSError):
                self.up.close()
            # Responses sent and not done: what OpenAI billed is unknown, so each keeps its
            # reservation.
            with self.book:
                left, waiting = [*self.by_id.values(), *self.pending], self.waiting
                self.by_id, self.pending, self.waiting = {}, [], []
            for r in left:
                if r.refused:
                    self._drop(r)
                else:
                    self._settle(r, None, why="the session ended before the response was done")
            for r in waiting:
                self._drop(r)

    # Ends it: whoever reads either socket sees it end.
    def _end(self) -> None:
        self.closed.set()
        for s in (self.up, self.handler.connection):
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)

    def _to_client(self, op: int, data: bytes) -> None:
        with self.wire, contextlib.suppress(OSError):
            self.handler.connection.sendall(frame(op, data, mask=False))

    def _to_up(self, op: int, data: bytes) -> None:
        with self.gate, contextlib.suppress(OSError):
            self.up.sendall(frame(op, data, mask=True))

    def _tell(self, words: str) -> None:
        self._to_client(TEXT, json.dumps({"type": "error", "error": {
            "type": "haskap_refused", "message": words}}).encode())

    # ---- what the client says

    def _from_client(self) -> None:
        try:
            while not self.closed.is_set():
                op, data = read_message(self.handler.rfile)
                if op == PING:
                    self._to_client(PONG, data)
                    continue
                doc = _event(data) if op == TEXT else None
                with self.gate:
                    if doc is not None:
                        with self.book:
                            out = self.meter.client(doc)
                        kind = doc.get("type")
                        if kind == "response.create":
                            self._ask(_Response(self, out, doc), len(data))
                            continue
                        if kind == "response.cancel":
                            self._cancelled(str(doc.get("response_id") or ""))
                        elif kind == "session.update":
                            self._new_settings(doc)
                        elif kind == "input_audio_buffer.commit":
                            self.commits += 1
                        data = json.dumps(doc).encode()
                    self._to_up(op, data)
                if op == CLOSE:
                    break
        except (EOFError, OSError, FrameError, ValueError):
            pass
        finally:
            self._end()

    # Sends the response ``r`` asks for, puts it with those that wait for room, or refuses it. ``gate`` is held.
    def _ask(self, r: _Response, size: int = 0) -> None:
        r.size = max(size, SMALL)
        if not r.own:
            self._not_again()
        why = self._admit(r)
        with self.book:
            behind = bool(self.waiting)
        if not why:
            why = WAITS if behind else self._take(r, wait=False)
        if why is not WAITS:
            return self._refuse(r, why) if why else self._send(r)
        with self.book:
            full = sum(w.size for w in self.waiting) + r.size > MAX_WAITING
            if not full:
                self.waiting.append(r)
                if self.waiter is None:
                    self.waiter = threading.Thread(target=self._serve, daemon=True)
                    self.waiter.start()
        if full:
            self._refuse(r, _Ended("too many responses of this session wait for room under a spending cap"))

    # The client cancels response ``rid``, or ("") what runs or waits now. ``gate`` is held.
    def _cancelled(self, rid: str) -> None:
        if rid:
            with self.book:
                if rid in self.by_id:
                    self.by_id[rid].again = False
            return
        self._not_again()
        with self.book:
            gone, self.waiting = self.waiting, []
            for r in gone:
                r.over = "it was cancelled while it waited for room under a spending cap"
        for r in gone:
            self._refuse(r, _Ended(r.over))

    # What Haskap was to ask for again is not wanted any more: the person speaks, or the client asks itself.
    def _not_again(self) -> None:
        with self.book:
            for r in self.by_id.values():
                r.again = False
            gone = [r for r in self.waiting if r.own]
            self.waiting = [r for r in self.waiting if not r.own]
            for r in gone:
                r.over = "another response takes its place"
        for r in gone:
            self._drop(r)

    # ---- what OpenAI says

    # Returns: Its event ``data`` as the client is given it.
    def _from_openai(self, data: bytes) -> bytes:
        doc = _event(data)
        if doc is None:
            return data
        kind = doc.get("type")
        resp = doc.get("response") if isinstance(doc.get("response"), dict) else {}
        rid = str(resp.get("id") or "")
        if kind == "response.created":
            with self.book:
                r = self.pending.pop(0) if self.pending else None
                if r is not None:
                    self.by_id[rid] = r
            if r is None:
                self._begun(rid)
        elif kind == "response.done":
            with self.book:
                r = self.by_id.pop(rid, None)
            if r is not None:
                self._done(r, resp.get("usage") if isinstance(resp.get("usage"), dict) else None)
        elif kind == "input_audio_buffer.speech_started":
            self._not_again()
        elif kind == "input_audio_buffer.committed":
            if self.commits:
                self.commits -= 1
            elif self.quiet and not self._spent():
                self._speak_again()
        elif kind in ("session.created", "session.updated"):
            told = self._settings(doc)
            if not self.quiet and self._by_itself() and (why := self._spent()):
                self._hush(why)
            return json.dumps(doc).encode() if told else data
        elif kind == "error" and isinstance(doc.get("error"), dict):
            # One it did not start (another runs already, say): nothing is billed for it.
            if str(doc["error"].get("code") or "").startswith("input_audio_buffer_commit") and self.commits:
                self.commits -= 1       # (The client ended a turn in which nothing was said.)
            named = doc["error"].get("event_id")
            with self.book:
                r = next((r for r in self.pending if named and r.doc["event_id"] == named), None)
                if r is not None:
                    self.pending.remove(r)
            if r is not None:
                self._drop(r)
                if named == r.rid:
                    doc["error"]["event_id"] = None     # (Haskap's own name for it)
                    return json.dumps(doc).encode()
        return data

    # Response ``rid``, begun by the server itself (its turn detection): held now, or cancelled.
    def _begun(self, rid: str) -> None:
        r = _Response(self, self.meter.max_out, None)
        why = self._admit(r) or self._take(r, wait=False)
        r.refused, r.again = why, why is WAITS
        with self.book:
            self.by_id[rid] = r
        if not why:
            self._not_again()
            return self._note(r)
        self._to_up(TEXT, json.dumps({"type": "response.cancel", "response_id": rid}).encode())
        if isinstance(why, _Ended) or not self._by_itself():
            if why is not WAITS:
                self._tell(f"{why}; the response was cancelled")
                if self.ledger is not None and not isinstance(why, _Ended):
                    self.ledger.refuse(self.grant.call_id, why)
        elif not self.quiet:
            self._hush(why)

    # Response ``r`` is done. One that was cancelled for want of room is charged what it cost until then.
    def _done(self, r: _Response, usage: dict | None) -> None:
        if not r.refused:
            self._settle(r, usage)
            if not self.quiet and self._by_itself() and (why := self._spent()):
                self._hush(why)
            return
        if usage is not None and cost(self.meter.price, usage) > 0:
            self._settle(r, usage)
        else:
            self._drop(r)
        with self.gate:
            with self.book:
                again = r.again and not self.waiting
            if again and not self.closed.is_set():
                self._ask_itself()

    # Asks for a response in the server's place. ``gate`` is held.
    def _ask_itself(self) -> None:
        doc = {"type": "response.create"}
        with self.book:
            out = self.meter.client(doc)
        self._ask(_Response(self, out, doc, own=True))

    # ---- what the server begins by itself

    # Returns: Whether it would begin a response by itself.
    def _by_itself(self) -> bool:
        return self.turns is not None and (self.itself.get("create_response") is not False
                                           or bool(self.itself.get("idle_timeout_ms")))

    # Returns: Why no response has room now, whatever others are held at, or "".
    def _spent(self) -> str:
        from harness.runtime import key_spend_cap

        with self.book:
            worst = self.meter.worst(self.meter.max_out)
        return (self.state.cap_refusal(self.grant) or key_spend_cap.refusal(worst)
                or (self.ledger.used_up(worst) if self.ledger is not None else ""))

    # Has the server begin none by itself from now on, for ``why``, and tells the client.
    def _hush(self, why: str) -> None:
        with self.gate:
            self.quiet = self.hushed = True
            self._tell_turns(create_response=False, idle_timeout_ms=None)
        if self.ledger is not None:
            self.ledger.refuse(self.grant.call_id, why)
        self._tell(f"{why}; what you say is still heard, and answered again once there is room under the cap")

    # There is room again as the person has spoken: this is answered at Haskap's asking, what comes by itself.
    def _speak_again(self) -> None:
        with self.gate:
            self.quiet = False
            self._tell_turns(**self.itself)
            if self.itself.get("create_response") is not False:
                self._ask_itself()

    # Sends the server its turn_detection with ``more`` in it. ``gate`` is held.
    def _tell_turns(self, **more) -> None:
        turns = {**(self.turns or {}), **{k: v for k, v in more.items() if k == "create_response" or k in self.itself}}
        session = {"turn_detection": turns} if self.flat else {
            "type": "realtime", "audio": {"input": {"turn_detection": turns}}}
        self._to_up(TEXT, json.dumps({"type": "session.update", "session": session}).encode())

    # Reads the session's settings from the server's event ``doc``. Returns: Whether ``doc`` was changed, to show the
    #   client what it asked for in place of what the server was told.
    def _settings(self, doc: dict) -> bool:
        at, self.flat = _turns_of(doc)
        if at is None:
            return False
        turns = at["turn_detection"]
        self.turns = dict(turns) if isinstance(turns, dict) else None
        if self.turns is None:
            return False
        if self.hushed:
            turns.update(self.itself)
            return True
        self.itself = {k: turns[k] for k in ITSELF if k in turns}
        return False

    # Notes what the client asks for in its session.update ``doc``; while the server is to begin none, that is kept out
    # of it.
    def _new_settings(self, doc: dict) -> None:
        at, _flat = _turns_of(doc)
        turns = at["turn_detection"] if at is not None else None
        if not self.hushed or not isinstance(turns, dict):
            return
        self.turns = dict(turns)
        self.itself = {"create_response": True, **{k: turns[k] for k in ITSELF if k in turns}}
        if self.quiet:
            turns["create_response"] = False
            turns.pop("idle_timeout_ms", None)

    # ---- what a response is held at

    # Counts it. Returns: Why it is not to be sent at all, or "".
    def _admit(self, r: _Response) -> str:
        from harness.subscription import request_limit

        why = self.state.refusal_of(self.grant)
        why = _Ended(why) if why else self.state.cap_admit(self.grant, r.rec)
        if not why:
            r.taken = True
            why = request_limit.take_one(r.rid, note=self.grant.note)
        return why

    # Holds it at the most it can cost now, under its step's cap, the day's cap on keys and the run's limit: in that
    # order, as every request is. ``wait``: until there is room; else WAITS says there may be some later.
    # Returns: Why it may not be sent, nothing held, or "".
    def _take(self, r: _Response, wait: bool) -> str:
        from harness.runtime import key_spend_cap

        def stop() -> str:
            return self._over(r) if wait else WAITS

        def ended() -> str:     # (asked under the ledger's lock, so it takes none)
            return "" if wait and not r.over and not self.closed.is_set() else WAITS

        with self.book:
            r.worst = self.meter.worst(r.out)
        why = WAITS
        try:
            while (got := self.state.cap_hold(r.rec, r.worst)) is None:
                if why := stop():
                    return why
                self.state.cap_wait(POLL_S)
                if why := stop():
                    return why
            why = got
            if not why:
                r.held, why = key_spend_cap.hold(r.worst, False, stop)
            if not why:
                r.reserved = r.worst
                if self.ledger is not None:
                    _l, r.reserved, why, _w = self.ledger.reserve_request(
                        call_id=self.grant.call_id, request_id=r.rid, input_usd=r.worst,
                        output_rate=0.0, requested=1, minimum=1, stop=ended)
            return why
        except BaseException:
            why = WAITS
            raise
        finally:
            if why:
                self._give_back(r)

    # Lets go of what it is held at; it counts as a request still.
    def _give_back(self, r: _Response) -> None:
        from harness.runtime import key_spend_cap

        if r.reserved and self.ledger is not None:
            self.ledger.request_done(self.grant.call_id, r.rid, 0.0)
        r.reserved = None
        key_spend_cap.settle(r.held, 0.0)
        r.held = None
        self.state.cap_hold(r.rec, 0.0)

    # It is not sent, and nothing of it is left.
    def _drop(self, r: _Response) -> None:
        from harness.subscription import request_limit

        self._give_back(r)
        self.state.cap_release(r.rec)
        with self.book:     # (Whoever cancels it and whoever it waits in may both come here.)
            taken, r.taken = r.taken, False
        if taken:
            request_limit.untake(r.rid)

    # Drops it for ``why``, and tells the client.
    def _refuse(self, r: _Response, why: str) -> None:
        self._drop(r)
        if self.ledger is not None and not isinstance(why, _Ended):
            self.ledger.refuse(self.grant.call_id, why)
        self._tell(f"{why}; the response was not started")

    # Sends the response it asks for. ``gate`` is held, and it is held at its worst case.
    def _send(self, r: _Response) -> None:
        if not isinstance(r.doc.get("event_id"), str):
            r.doc["event_id"] = r.rid       # (an error that it was not started names it)
        with self.book:
            self.pending.append(r)
        self._note(r)
        self._to_up(TEXT, json.dumps(r.doc).encode())

    def _note(self, r: _Response) -> None:
        r.began = time.monotonic()
        self.state.record_sent({
            "request_id": r.rid, "call_id": self.grant.call_id, "grant_id": self.grant.grant_id,
            "role": self.grant.role, "provider": "openai", "model": self.model,
            "kind": "realtime", "forwarded_output": r.out, "bound_usd": round(r.reserved or 0.0, 6),
            "waited_s": round(r.began - r.asked, 2), "refused": ""})

    # Charges it what ``usage`` says it cost (None: unknown, so what it was held at), and records it.
    def _settle(self, r: _Response, usage: dict | None, why: str = "") -> None:
        from harness.runtime import key_spend_cap
        from harness.subscription import request_limit

        if not r.taken:         # (the server's own, past its step's cap: it cost something all the same)
            request_limit.take_one(r.rid, note=self.grant.note)
        rec, spent = r.rec, None
        rec.status, rec.reason, rec._t0 = 200, why, r.began     # type: ignore[attr-defined]
        rec.reserved_usd = None if r.reserved is None else round(r.reserved, 6)
        if usage is not None:
            with self.book:
                spent = self.meter.done(usage)
            rec.usage = {"prompt": int(usage.get("input_tokens") or 0), "cache_read": 0,
                         "cache_write": 0, "output": int(usage.get("output_tokens") or 0)}
            rec.calculated_usd = round(spent, 6)
            rec.exceeded = r.reserved is not None and spent > r.reserved + 1e-9
        else:
            rec.usage_unknown = True
        if self.ledger is not None:
            self.ledger.request_done(self.grant.call_id, r.rid, spent, self.grant.role, self.model)
        key_spend_cap.settle(r.held, spent if spent is not None else r.reserved)
        self.state.record(rec)

    # ---- those that wait

    # Returns: Why a response that waits is not to be sent any more, or "" when it may go on; not before its
    #   entry does, where that is paused.
    def _over(self, r: _Response) -> str:
        while True:
            why = r.over or ("the session ended" if self.closed.is_set() else
                             "the run ended; not sent" if self.state.stopping else
                             self.state.refusal_of(self.grant))
            if why or not self.grant.held:
                return _Ended(why)
            self.closed.wait(POLL_S)

    # Sends those that wait, each once there is room, until none does.
    def _serve(self) -> None:
        try:
            while True:
                with self.book:
                    if not self.waiting:
                        self.waiter = None
                        return
                    r = self.waiting[0]
                why = self._over(r) or self._take(r, wait=True) or self._over(r)
                with self.gate:
                    with self.book:
                        more = self.meter.worst(r.out) > r.worst
                    if not why and more:
                        # The conversation grew meanwhile (nothing is added to it while ``gate`` is held).
                        self._give_back(r)
                        why = self._take(r, wait=False)
                        if why is WAITS:
                            continue
                    with self.book:
                        wanted = r in self.waiting
                        if wanted:
                            self.waiting.remove(r)
                    if not wanted:
                        self._drop(r)
                    elif why:
                        self._refuse(r, why)
                    else:
                        self._send(r)
        except BaseException:
            self._end()
            raise


# What a turn_detection has the server do by itself: answer what was said, and speak after a silence.
ITSELF = ("create_response", "idle_timeout_ms")


# Returns: (what holds "turn_detection" in the session ``doc`` tells of, or None; whether that is the session itself,
#   as in the interface's first form, not its "audio").
def _turns_of(doc: dict) -> tuple[dict | None, bool]:
    session = doc.get("session")
    if not isinstance(session, dict):
        return None, False
    if "turn_detection" in session:
        return session, True
    audio = session.get("audio")
    heard = audio.get("input") if isinstance(audio, dict) else None
    return (heard if isinstance(heard, dict) and "turn_detection" in heard else None), False


# Returns: The JSON object a text message holds, or None.
def _event(data: bytes) -> dict | None:
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) else None
