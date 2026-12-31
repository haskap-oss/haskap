# tests/support/terminal_talk.py
# Purpose: Uses a program's terminal in a run's live preview as a person does: waits until a text
#   is on the screen, types, and waits for the next one, so a slow computer makes a test slower
#   and never wrong. It speaks to the page's terminal (ttyd's websocket) over the preview's own
#   bridge (tests/support/preview_run.py) and answers what a browser's terminal answers.
# Used by: tests/entries/test_crewai_terminal.py and the other terminal tests of the
#   agent-framework entries.

from __future__ import annotations

import base64
import json
import os
import re
import struct
import time

from harness.entries import terminal_words
from tests.support import preview_run

# What a program writes to colour and place its text.
CONTROLS = re.compile(rb"\x1b\[[0-9;?<>=]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]")


# Returns: ``drawn`` without its colours and cursor moves.
def plain(drawn: bytes) -> str:
    return CONTROLS.sub(b"", drawn).decode("utf-8", "replace")


# One websocket frame of ``payload``, masked as a browser's is.
def _frame(payload: bytes, opcode: int = 2) -> bytes:
    mask, n = os.urandom(4), len(payload)
    head = bytes([0x80 | opcode]) + (bytes([0x80 | n]) if n < 126 else
                                     bytes([0x80 | 126]) + struct.pack(">H", n))
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


# Types in the terminal on ``port`` of the run ``served``: for each (text, keys) of ``steps``, once
# ``text`` was drawn after the last keys, ``keys`` are sent (b"" only waits). ``may_end``: the program may
# end by itself before the last step, which is then left out.
# Returns: Everything drawn.
# Errors: AssertionError naming the text that did not come in ``wait`` seconds.
def talk(served, port: int, steps, wait: float = 90.0, size=(120, 40), may_end: bool = False) -> bytes:
    # (As Haskap's preview opens it: with the word only the person's page brings.)
    s = terminal_words.bridge(served.where, port) or preview_run.bridge_socket(served.where)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall(f"{port}\n".encode() + terminal_words.head_for(served.where, port, (
        f"GET /ws HTTP/1.1\r\nHost: localhost:{port}\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: tty\r\n\r\n").encode()))
    s.settimeout(0.5)
    buf, end = b"", time.monotonic() + wait
    while b"\r\n\r\n" not in buf and time.monotonic() < end:
        try:
            buf += s.recv(65536)
        except TimeoutError:
            pass
    head, _, buf = buf.partition(b"\r\n\r\n")
    assert b" 101 " in head.split(b"\r\n", 1)[0], head
    s.sendall(_frame(json.dumps({"AuthToken": "", "columns": size[0],
                                 "rows": size[1]}).encode()))
    out, seen = b"", 0
    for step, (text, keys) in enumerate(steps, 1):
        end = time.monotonic() + wait
        while text not in plain(out[seen:]).encode():
            assert time.monotonic() < end, (
                f"{text!r} did not come; drawn since the last keys: {plain(out[seen:])[-3000:]}")
            try:
                got = s.recv(65536)
                if not got and may_end and step == len(steps):
                    s.close()
                    return out
                assert got, f"the terminal closed before {text!r}: {plain(out[seen:])[-3000:]}"
                buf += got
            except TimeoutError:
                pass
            while len(buf) >= 2:
                n, at = buf[1] & 0x7F, 2
                if n in (126, 127):
                    size_of = {126: (">H", 4), 127: (">Q", 10)}[n]
                    if len(buf) < size_of[1]:
                        break
                    n, at = struct.unpack(size_of[0], buf[2:size_of[1]])[0], size_of[1]
                if len(buf) < at + n:
                    break
                opcode, payload, buf = buf[0] & 0x0F, buf[at:at + n], buf[at + n:]
                if opcode == 9:
                    s.sendall(_frame(payload, opcode=10))
                elif payload[:1] == b"0":
                    out += payload[1:]
                    if b"\x1b[6n" in payload:
                        s.sendall(_frame(b"0\x1b[1;1R"))
        if keys:
            time.sleep(0.4)
            seen = len(out)
            s.sendall(_frame(b"0" + keys))
    # The last keys reach the program before the page is left.
    end = time.monotonic() + 3
    while time.monotonic() < end:
        try:
            if not s.recv(65536):
                break
        except (TimeoutError, OSError):
            pass
    s.close()
    return out
