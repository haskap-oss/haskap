# adapters/duckdb_adapter/page_home.py
# Purpose: The home of DuckDB's own page (its web UI) in the home Haskap keeps for the entry, and who
#   writes it. What stands there is obeyed as DuckDB starts (~/.duckdbrc, whose .shell lines are
#   programs; ~/.aws/config, which can name one; its stored secrets), in a run that holds the person's
#   accounts. So it is written by the page alone, which is the person's:
#   * PAGE: their notebooks, stored secrets and settings, kept across runs. A run that runs a
#     task's SQL never sees it (the runner's ``hidden``);
#   * its server, whose SQL is the task's, starts with a copy (copy_for), which ends with the run but
#     for the certificate it makes once (keep_certificate), whose fingerprint they gave their
#     other computers.
#   Earlier versions let every run that opened a kept database write there. What stood in it then is
#   put aside once (ASIDE, never read again but by the person), but its .duckdb folder (notebooks,
#   secrets, the certificate) and the plain settings of its start file (plain_settings) (settle).
# Used by: adapters/duckdb_adapter/runner.py (and so adapters/motherduck_adapter/runner.py),
#   tests/entries/test_duckdb_adapter.py.

from __future__ import annotations

import contextlib
import os
import re
from pathlib import Path

from adapters._shared.injail import plain_file
from harness.runtime import anchored, file_lock

PAGE, ASIDE = "ui-home", "ui-home-before"
START, OWN = ".duckdbrc", ".duckdb"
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


# Returns: What of ``kept`` a run that is not the page's must not see.
def closed(kept: Path) -> tuple[Path, ...]:
    return tuple(p for p in (kept / PAGE, kept / ASIDE) if p.is_dir())


# Puts a copy of the page's home in ``kept``, but its notebooks, in the folder ``home``: a server's own.
def copy_for(kept: Path, home: Path) -> None:
    page = kept / PAGE

    # (A link out of it that an earlier version's run left is not followed.)
    def there(rel: str) -> bool:
        return (page / rel).exists() and not plain_file.leads_out(page / rel, page)

    if there(START) and (page / START).is_file():
        anchored.put_file(page, START, home, START)
    anchored.folder(home, OWN)
    for part in ("stored_secrets", "extension_data/quack"):
        if there(f"{OWN}/{part}") and (page / OWN / part).is_dir():
            anchored.put_tree(page / OWN / part, home, f"{OWN}/{part}")


# Keeps the certificate a server made in its ``home`` when ``kept`` has none yet.
def keep_certificate(kept: Path, home: Path) -> None:
    page = kept / PAGE
    if any((page / name).exists() for name in CERTIFICATE):
        return
    made = [plain_file.read_bytes(home / name, within=home, most=1 << 16) for name in CERTIFICATE]
    for name, data in zip(CERTIFICATE, made, strict=True):
        anchored.put_bytes(page, name, data, mode=0o600)
