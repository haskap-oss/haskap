# adapters/duckdb_adapter/page_home.py
# Purpose: The home of DuckDB's own page (its web UI) in the home Haskap keeps for the entry, and who
#   writes it. What stands there is obeyed as DuckDB starts (~/.duckdbrc, whose .shell lines are
#   programs; ~/.aws/config, which can name one; its stored secrets), in a run that holds the person's
#   accounts. So it is written by the page alone, which is the person's:
#   * PAGE: their notebooks, stored secrets and settings, kept across runs. A run that runs a
#     task's SQL never sees it (the runner's ``hidden``);
#   * its server, whose SQL is the task's, starts with a copy (copy_for), which ends with the run but
#     for the certificate it makes once (keep_certificate), whose fingerprint they gave their
#     other computers. The secrets it stores (CREATE PERSISTENT SECRET) are in a folder of their own
#     (STORE), which its later runs have and no other run sees; the page's are lent to it there.
#   Both folders' secrets are listed for the person (secrets: Settings > Memory), never their values.
#   Earlier versions let every run that opened a kept database write there. What stood in it then is
#   put aside once (ASIDE, never read again but by the person), but its .duckdb folder (notebooks,
#   secrets, the certificate) and the plain settings of its start file (plain_settings) (settle).
# Used by: adapters/duckdb_adapter/runner.py (and so adapters/motherduck_adapter/runner.py),
#   tests/entries/test_duckdb_adapter.py.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
from pathlib import Path

from adapters._shared.injail import plain_file
from harness.runtime import anchored, file_lock

PAGE, ASIDE = "ui-home", "ui-home-before"
START, OWN = ".duckdbrc", ".duckdb"
STORE, SECRETS, ENDING = "server-secrets", f"{OWN}/stored_secrets", ".duckdb_secret"
# In PAGE: which files of STORE are copies of the page's ({name: its sha256}).
LENT = ".haskap-lent.json"
MOST = 1 << 20
# In PAGE: that it is as this version keeps it.
SETTLED, LOCK = ".haskap-page", ".haskap-page.lock"
CERTIFICATE = tuple(f"{OWN}/extension_data/quack/{n}" for n in ("private_key.pem", "server.pem"))
# The command line's own settings of how it shows things.
SHOWN = frozenset((
    ".binary", ".changes", ".columns", ".decimal_sep", ".echo", ".header", ".headers", ".highlight",
    ".highlight_colors", ".highlight_results", ".large_number_rendering", ".maxrows", ".maxwidth",
    ".mode", ".nullvalue", ".rows", ".separator", ".startup_text", ".thousand_sep", ".timer",
    ".width"))
# A SET or PRAGMA of one plain value, and the names of settings that say where DuckDB reads, writes,
# or connects, which a planted line could turn elsewhere.
_VALUE = re.compile(r"(?:=|\bto\b)\s*(?:'[^']*'|[\w.+-]+)\s*;?\s*\Z", re.IGNORECASE)
_PLACES = re.compile(r"director|path|file|endpoint|url|host|proxy|server|repositor|extension|secret|"
                     r"token|storage|log|profil|init|parser|grammar|lock|variable", re.IGNORECASE)


# Returns: (the lines of start file ``text`` that only set how DuckDB shows or counts, whether it held
#   anything else).
def plain_settings(text: str) -> tuple[list[str], bool]:
    from adapters.duckdb_adapter import runner

    kept, more, i = [], False, 0
    while (i := runner._skip_blank(text, i)) < len(text):
        if text[i] == ".":
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            line = text[i:end].strip()
            good = line.split()[0] in SHOWN
        else:
            end = runner._statement_end(text, i)
            line = text[i:end].strip().rstrip(";").strip() + ";"
            name = runner._setting_assigned(line)
            good = bool(name and name not in runner.UNSAFE_SETTINGS and not _PLACES.search(name)
                        and _VALUE.search(line) and "\n" not in line)
        kept += [line] if good else []
        more, i = more or not good, max(end, i + 1)
    return kept, more


def _real_folder(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


# Moves ``path`` into ``aside``, to the first free name.
def _put_aside(path: Path, aside: Path) -> None:
    to, n = aside / path.name, 1
    while os.path.lexists(to):
        to, n = aside / f"{path.name} ({n})", n + 1
    os.rename(path, to)


# Makes PAGE in ``kept`` as this version keeps it, before any run that could write in ``kept`` starts.
# Returns: Whether something of an earlier version was put aside now.
# Errors: OSError when it cannot be (on Windows while a page of it is open).
def settle(kept: Path) -> bool:
    kept = Path(kept)
    kept.mkdir(parents=True, exist_ok=True)
    page = kept / PAGE
    if _real_folder(page) and (page / SETTLED).is_file():
        return False
    fd = os.open(kept / LOCK, os.O_RDWR | os.O_CREAT | getattr(os, "O_NONBLOCK", 0)
                 | file_lock.NOFOLLOW, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        if _real_folder(page) and (page / SETTLED).is_file():
            return False
        aside, moved, lines = kept / ASIDE, False, []
        if os.path.lexists(page) and not _real_folder(page):
            page.unlink()
        if page.is_dir():
            with contextlib.suppress(OSError, UnicodeDecodeError):
                lines, _ = plain_settings(plain_file.read_text(page / START, within=page))
            for item in sorted(page.iterdir()):
                if item.name == OWN and _real_folder(item):
                    continue
                if not _real_folder(aside):
                    if os.path.lexists(aside):
                        aside.unlink()
                    aside.mkdir()
                _put_aside(item, aside)
                moved = True
        anchored.folder(kept, f"{PAGE}/{OWN}")
        if lines:
            anchored.put_bytes(page, START, ("\n".join(lines) + "\n").encode())
        anchored.put_bytes(page, SETTLED, b"")
        return moved
    finally:
        os.close(fd)


# Returns: What of ``kept`` a run of entry point ``point`` must not see.
def closed(kept: Path, point: str = "") -> tuple[Path, ...]:
    anchored.folder(kept, STORE)      # (A link a server left there is replaced.)
    mine = {"ui": PAGE, "serve": STORE}.get(point)
    return tuple(kept / n for n in (PAGE, ASIDE, STORE) if n != mine and _real_folder(kept / n))


# Returns: The files of folder ``rel`` of ``kept`` that hold a stored secret ({name: what it holds}); none
#   that a link leads out of ``kept`` to.
def _stored(kept: Path, rel: str) -> dict[str, bytes]:
    out, folder = {}, Path(kept) / rel
    with contextlib.suppress(OSError):
        for name in sorted(os.listdir(folder)) if not plain_file.leads_out(folder, kept) else ():
            if name.endswith(ENDING):
                with contextlib.suppress(OSError):
                    out[name] = plain_file.read_bytes(folder / name, within=kept, most=MOST)
    return out


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _lent(kept: Path) -> dict[str, str]:
    try:
        doc = json.loads(plain_file.read_bytes(kept / PAGE / LENT, within=kept / PAGE, most=MOST))
        return {str(k): str(v) for k, v in doc.items()}
    except (OSError, ValueError, AttributeError):
        return {}


# Puts the page's stored secrets in STORE beside the server's own, as they are now: one of the server's of
#   the same name stays, and one the page has no more goes.
def _lend(kept: Path) -> None:
    page = kept / PAGE
    store = anchored.folder(kept, STORE)
    with open(page / LOCK, "a+b") as lock:
        file_lock.flock(lock.fileno(), file_lock.LOCK_EX)
        ours, theirs, was, now = _stored(kept, f"{PAGE}/{SECRETS}"), _stored(kept, STORE), _lent(kept), {}
        for name, sha in was.items():
            if name not in ours and name in theirs and _sha(theirs[name]) == sha:
                anchored.unlink(store, name)
        for name, data in ours.items():
            if name in theirs and _sha(theirs[name]) not in (was.get(name), _sha(data)):
                continue
            if theirs.get(name) != data:
                anchored.put_bytes(store, name, data, mode=0o600)
            now[name] = _sha(data)
        if now != was:
            anchored.put_bytes(page, LENT, (json.dumps(now, indent=1) + "\n").encode(), mode=0o600)


# Makes ``home``, a server's own: it starts as the page does and has the page's certificate, and stores its
#   secrets in STORE (said in its start file: once a secret is used it can be said no more).
def copy_for(kept: Path, home: Path) -> None:
    page = kept / PAGE
    _lend(kept)
    start, part = b"", f"{OWN}/extension_data/quack"
    with contextlib.suppress(OSError):
        start = plain_file.read_bytes(page / START, within=page)
    store = str(kept / STORE).replace("'", "''")
    anchored.put_bytes(home, START, f"SET secret_directory = '{store}';\n".encode() + start)
    # (A link out of it that an earlier version's run left is not followed.)
    if (page / part).is_dir() and not plain_file.leads_out(page / part, page):
        anchored.put_tree(page / part, home, part)


# ---- The secrets it stored, for the person

# Returns: (its type, its name, the addresses it is for) of the stored secret ``data`` (DuckDB's own form: fields 100
#   its type, 101 its provider, 102 its name, 103 its scope).  Errors: ValueError when it is not one.
def _about(data: bytes) -> tuple[str, str, list[str]]:
    at = 0

    def number() -> int:
        nonlocal at
        n = shift = 0
        while True:
            if at >= len(data) or shift > 28:
                raise ValueError("it ends early")
            n, more = n | (data[at] & 127) << shift, data[at] & 128
            at, shift = at + 1, shift + 7
            if not more:
                return n

    def text() -> str:
        nonlocal at
        n = number()
        at += n
        if at > len(data):
            raise ValueError("it ends early")
        return data[at - n:at].decode("utf-8", "replace")

    def field(n: int) -> bool:
        nonlocal at
        there = data[at:at + 2] == n.to_bytes(2, "little")
        at += 2 if there else 0
        return there

    got = [text() if field(n) else "" for n in (100, 101, 102)]
    if not got[0] or not got[2]:
        raise ValueError("it is no secret of DuckDB's")
    return got[0], got[2], [text() for _ in range(min(number(), 50))] if field(103) else []


# Returns: The secrets stored in ``kept``: [{"id", "file" (in kept), "name", "type", "scope", "server" (the server's
#   own, else the page's)}]; "type" "" for one that cannot be read. A value is never in it.
def secrets(kept: Path) -> list[dict]:
    out, lent = [], _lent(kept)
    for rel, server in ((f"{PAGE}/{SECRETS}", False), (STORE, True)):
        for name, data in _stored(kept, rel).items():
            if server and lent.get(name) == _sha(data):
                continue
            try:
                kind, called, scope = _about(data)
            except ValueError:
                kind, called, scope = "", name.removesuffix(ENDING), []
            out.append({"id": f"secret:{'server' if server else 'page'}:{name}", "file": f"{rel}/{name}",
                        "name": called[:80], "type": kind[:40], "scope": [x[:200] for x in scope],
                        "server": server, "size": len(data)})
    return out


# Keeps the certificate a server made in its ``home`` when ``kept`` has none yet.
def keep_certificate(kept: Path, home: Path) -> None:
    page = kept / PAGE
    if any((page / name).exists() for name in CERTIFICATE):
        return
    made = [plain_file.read_bytes(home / name, within=home, most=1 << 16) for name in CERTIFICATE]
    for name, data in zip(CERTIFICATE, made, strict=True):
        anchored.put_bytes(page, name, data, mode=0o600)
