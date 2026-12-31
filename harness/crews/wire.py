# harness/crews/wire.py
# Purpose: What one Haskap sends another over Crews: each request is a frame (a 4-byte
#   big-endian length, then UTF-8 JSON, an object with its kind in "t"), optionally followed by
#   a body of raw bytes (a working copy or a step's change) whose length and SHA-256 the frame
#   gives in "body" and "sha256"; each answer is one frame. And the checks every field from a
#   teammate goes through before anything uses it: a teammate's Haskap is trusted to be theirs,
#   never to send well-formed or honest data.
# Used by: harness.crews.transport, harness.crews.node, harness.crews.crew, tests/crews.
# No network here.

from __future__ import annotations

import json
import math
import re
import struct

# The largest frame (a request's or an answer's JSON).
MAX_FRAME = 2 * 1024 * 1024
# The largest body (a working copy, a change).
MAX_BODY = 512 * 1024 * 1024
# The largest custom entry (harness.custom_entries.archive.MAX_ARCHIVE).
MAX_ENTRY = 257 * 1024 * 1024
# The only messages that come with a file (a step's copy, what it made, and a custom entry), and
# the most each may be.
BODY_KINDS = {"step.offer": MAX_BODY, "step.result": MAX_BODY, "crew.entry": MAX_ENTRY}
# The protocol each Haskap speaks (Iroh's ALPN).
ALPN = b"haskap/crews/1"
_KIND = re.compile(r"^[a-z][a-z0-9_.]{0,39}$")


# What came over the wire cannot be used (said back to the sender as it is).
class BadMessage(ValueError):
    pass


# Returns: ``msg`` as a frame.
# Errors: BadMessage when it is not an object with a kind, or is larger than MAX_FRAME.
def frame(msg: dict) -> bytes:
    if not isinstance(msg, dict) or not isinstance(msg.get("t"), str):
        raise BadMessage("a message is an object with its kind in t")
    raw = json.dumps(msg, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode(
        "utf-8", "backslashreplace")
    if len(raw) > MAX_FRAME:
        raise BadMessage("the message is too large")
    return struct.pack(">I", len(raw)) + raw


# Returns: The frame length a 4-byte header gives.
# Errors: BadMessage past MAX_FRAME.
def frame_length(head: bytes) -> int:
    if len(head) != 4:
        raise BadMessage("the message ended early")
    (n,) = struct.unpack(">I", head)
    if n > MAX_FRAME:
        raise BadMessage("the message is too large")
    return n


# Returns: The message a frame's JSON ``raw`` holds.
# Errors: BadMessage when it is not JSON, not an object or has no kind.
def parse(raw: bytes) -> dict:
    try:
        msg = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
    except (ValueError, UnicodeDecodeError):
        raise BadMessage("the message is not JSON") from None
    if not isinstance(msg, dict) or not isinstance(msg.get("t"), str) \
            or not _KIND.match(msg["t"]):
        raise BadMessage("a message is an object with its kind in t")
    return msg


def _no_constant(name):
    raise ValueError(name)


# Returns: The body length and SHA-256 a request announces, or (0, "") for none.
# Errors: BadMessage for a length that is not a whole number up to MAX_BODY, or a SHA-256
#   that is not 64 hex, or a body on a message that takes none (BODY_KINDS).
def body_of(msg: dict) -> tuple[int, str]:
    n = msg.get("body")
    if n is None:
        return 0, ""
    if msg.get("t") not in BODY_KINDS:
        raise BadMessage(f"{str(msg.get('t'))[:40]} comes with no file")
    if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= BODY_KINDS[
            msg["t"]]:
        raise BadMessage("the body's length is not one Haskap accepts")
    sha = msg.get("sha256")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise BadMessage("the body has no SHA-256")
    return n, sha


# ------------------------------------------------------------------ field checks

# Returns: ``msg[key]`` as text: control characters other than new lines and tabs taken out,
#   at most ``most`` characters; ``default`` when missing and allowed.
# Errors: BadMessage when it is not text (or missing without a default).
def text(msg: dict, key: str, most: int, default: str | None = None) -> str:
    v = msg.get(key, default)
    if not isinstance(v, str):
        raise BadMessage(f"{key} must be text")
    v = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", v)
    if len(v) > most:
        raise BadMessage(f"{key} is longer than {most} characters")
    return v


# Returns: ``msg[key]`` when it matches ``pattern``.
# Errors: BadMessage otherwise.
def token(msg: dict, key: str, pattern: str, default: str | None = None) -> str:
    v = msg.get(key, default)
    if not isinstance(v, str) or not re.fullmatch(pattern, v):
        raise BadMessage(f"{key} is not one Haskap accepts")
    return v


# Returns: ``msg[key]`` as a whole number from lo to hi.
# Errors: BadMessage otherwise (a bool is not a number).
def whole(msg: dict, key: str, lo: int, hi: int, default: int | None = None) -> int:
    v = msg.get(key, default)
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise BadMessage(f"{key} must be a whole number from {lo} to {hi}")
    return v


# Returns: ``msg[key]`` as a finite number (a time).
def number(msg: dict, key: str, default: float | None = None) -> float:
    v = msg.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        raise BadMessage(f"{key} must be a number")
    return float(v)


# Returns: ``msg[key]`` as a list of at most ``most`` items.
def items(msg: dict, key: str, most: int, default: list | None = None) -> list:
    v = msg.get(key, default)
    if not isinstance(v, list) or len(v) > most:
        raise BadMessage(f"{key} must be a list of at most {most}")
    return v


# Returns: ``msg[key]`` when it is one of ``choices``.
def one_of(msg: dict, key: str, choices, default: str | None = None) -> str:
    v = msg.get(key, default)
    if v not in choices:
        raise BadMessage(f"{key} is not one Haskap accepts")
    return v
