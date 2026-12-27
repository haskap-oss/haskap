# harness/entries/terminal_words.py
# Purpose: Keeps a project's own terminal (an entry point marked ``terminal``) the person's alone. Its page is
#   served inside the run's jail, where every program is the same user: without this, a command the
#   agent runs could open that page too, and type there as the person. So:
#   * each connection of the person's page to it brings a word (``HEADER``), which Haskap's preview
#     (harness.ui.previews) adds on this computer, where the jail cannot look. A word is good
#     once. The jail knows only what the next one gives when it is hashed (a hash chain), so nothing in it
#     can make one, and one seen after its use is worth nothing;
#   * the terminal (adapters/_shared/injail/terminal_program.py), which no other program of the jail can
#     read, shows and takes nothing on a connection without its word;
#   * the preview speaks only to the bridge the run began with (``pin``): a program in the jail that puts a
#     socket of its own in its place, to stand between the person and the terminal, is not spoken to.
#   What Haskap keeps for this is a file beside the run's scratch folder, outside every jail.
# Used by: harness.entries.run, adapters/_shared/terminal.py, harness.ui.previews,
#   tests/entries/test_terminal_words.py.

from __future__ import annotations

import hashlib
import json
import os
import secrets
import socket
import threading
import time
from pathlib import Path

# The header a page's connection brings its word in, and how long a word is.
HEADER, LENGTH = "X-Haskap-Terminal", 28
# How many connections one run's page may make.
WORDS = 20000
# The bridge's socket in a preview's folder (adapters/_shared/injail/preview_bridge.py).
BRIDGE = "bridge.sock"
# How long the run's bridge may take to be there, in seconds.
WAIT_S = 60.0
# What the jail knows of them, in the run's scratch folder.
KNOWN = "terminal-words.json"
_LOCK = threading.Lock()


# Returns: The word that comes before ``word`` in its chain (terminal_program.py has the same).
def hashed(word: str) -> str:
    return hashlib.sha256(word.encode()).hexdigest()[:LENGTH]


# Returns: Haskap's own file for the terminal of the run whose scratch folder is ``scratch``.
def _file(scratch: Path) -> Path:
    scratch = Path(scratch)
    return scratch.with_name(scratch.name + ".terminal.json")


def _write(path: Path, doc: dict) -> None:
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f)
    os.replace(new, path)


# Begins the words of the terminal of the run with ``scratch``, whose page is on ``port`` of its jail, and
# leaves in ``scratch`` what the terminal knows them by (``known``).
def begin(scratch: Path, port: int) -> None:
    seed = secrets.token_hex(24)
    with _LOCK:
        _write(_file(scratch), {"port": port, "seed": seed, "left": WORDS})
    _write(Path(scratch) / KNOWN, {"after": _at(seed, WORDS)})


# Returns: What the terminal of the run with ``scratch`` knows its words by.
# Errors: OSError when they were not begun.
def known(scratch: Path) -> str:
    return json.loads((Path(scratch) / KNOWN).read_text(encoding="utf-8"))["after"]


# Returns: The word ``n`` steps down the chain from ``seed``.
def _at(seed: str, n: int) -> str:
    word = hashed(seed)
    for _ in range(n):
        word = hashed(word)
    return word


# Returns: What Haskap keeps for the terminal whose preview's folder is ``where``, when it is on ``port``;
#   None for any other page.
def _kept(where: Path, port: int) -> tuple[Path, dict] | None:
    path = _file(Path(where).parent)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return (path, doc) if doc.get("port") == port else None


# Returns: The next word for the page on ``port`` of the preview in ``where``; "" when that is no
#   terminal's page, or its words are used up.
def word(where: Path, port: int) -> str:
    with _LOCK:
        got = _kept(where, port)
        if got is None or got[1]["left"] < 1:
            return ""
        path, doc = got
        doc["left"] -= 1
        _write(path, doc)
    return _at(doc["seed"], doc["left"])


# Returns: A request's head ``head`` for the page on ``port`` of the preview in ``where``: for a terminal's,
#   with its word when it opens the connection the person types on.
def head_for(where: Path, port: int, head: bytes) -> bytes:
    if _kept(where, port) is None:
        return head
    line, _, rest = head.partition(b"\r\n")
    fields, end, body = rest.partition(b"\r\n\r\n")
    named = [(f.partition(b":")[0].strip().lower(), f) for f in fields.split(b"\r\n") if f]
    if not any(k == b"upgrade" for k, _f in named):
        return head
    kept = [f for k, f in named if k != HEADER.lower().encode()]
    kept.append(f"{HEADER}: {word(where, port)}".encode())
    return line + b"\r\n" + b"\r\n".join(kept) + end + body


# Notes, from its start, which socket is the bridge's of the run with ``scratch`` and the preview's
# folder ``where``, before anything else runs in its jail. Its jail is on another machine (``away``):
# the one here is Haskap's own, in no jail.
def pin(scratch: Path, where: Path, away: bool) -> None:
    path, at = _file(scratch), Path(where) / BRIDGE
    if away or not path.is_file():
        return
    at.unlink(missing_ok=True)
    with _LOCK:
        _write(path, {**json.loads(path.read_text(encoding="utf-8")), "bridge": None})

    def watch() -> None:
        end = time.monotonic() + WAIT_S
        while time.monotonic() < end:
            try:
                s = os.lstat(at)
            except OSError:
                s = None
            # (It makes its socket private once it is bound: that is it whole.)
            if s is not None and s.st_mode & 0o777 == 0o600:
                with _LOCK:
                    _write(path, {**json.loads(path.read_text(encoding="utf-8")),
                                  "bridge": _identity(s)})
                return
            time.sleep(0.01)

    threading.Thread(target=watch, daemon=True, name="terminal-bridge").start()


# Returns: What tells one socket file from another put in its place. (Its change time cannot be set.)
def _identity(s: os.stat_result) -> list[int]:
    return [s.st_dev, s.st_ino, s.st_ctime_ns]


# Forgets the words of the run with ``scratch``: it has ended.
def end(scratch: Path) -> None:
    with _LOCK:
        _file(scratch).unlink(missing_ok=True)


# Returns: A connection to the bridge the terminal's run began with, for the page on ``port`` of the
#   preview in ``where``; None when that is no terminal's page.
# Errors: OSError when that bridge is not there, or not the one in its place.
def bridge(where: Path, port: int) -> socket.socket | None:
    got = _kept(where, port)
    if got is None or "bridge" not in got[1]:
        return None
    fd = os.open(Path(where) / BRIDGE, os.O_PATH | os.O_NOFOLLOW)
    try:
        if _identity(os.fstat(fd)) != got[1]["bridge"]:
            raise ConnectionRefusedError("it is not the run's own bridge")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(f"/proc/self/fd/{fd}")
        except OSError:
            s.close()
            raise
        return s
    finally:
        os.close(fd)
