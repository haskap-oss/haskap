# harness/runtime/realtime.py
# Purpose: OpenAI's Realtime API (a websocket session: GET /v1/realtime?model=..., upgraded) for
#   an entry's own client, through Haskap's proxy on an OpenAI grant, paid by the OpenAI API key:
#   the websocket framing both ways (RFC 6455, no extensions), the pinned prices
#   (config/realtime-prices.yaml), and the session's meter. Each response is counted against the
#   run's request limit and reserved before it is let run: a response the client asks for
#   (response.create) is given an output limit (max_output_tokens, lowered to the bound) and
#   reserved at its worst case (everything the conversation holds so far, as Haskap bounds it,
#   at the highest input rate, and its output limit at the highest output rate); one the server
#   starts itself (its turn detection) is reserved when it is created, and cancelled when it
#   cannot be. Each is charged from its response.done usage and recorded.
# Used by: harness.runtime.proxy (_Handler._realtime), tests/providers/test_realtime.py.

from __future__ import annotations

import base64
import functools
import hashlib
import os
import struct
from pathlib import Path

import yaml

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
    return yaml.safe_load(PRICES_FILE.read_text(encoding="utf-8")) or {}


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
