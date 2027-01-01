# adapters/promptfoo_adapter/kept_by_project.py
# Purpose: What promptfoo keeps between runs, a project's own for each project (harness.entries.pack_kept): its settings
#   folder with its database of evals (EVALS), and the models its transformers: providers downloaded (MODELS); its own
#   runs' cache of answers beside them (runner.py). The code of a config runs beside that database and can write in it as
#   it likes, so what one project's run leaves there is no other project's: not its answers, and not a trigger that
#   turns each failed test into a passed one.
#   What was kept while the folder was every project's goes to a project by pack_kept's rule: when Haskap's records name
#   no run on another one, or once the person says so in Setup. ``take`` copies it then, never the file as it is: a
#   process that can do nothing else (harness.runtime.run_database) copies the rows of promptfoo's own tables to a plain
#   database, and from there they go into one made by promptfoo's own migrations, so that nothing of the old file's
#   schema comes along. A row that is not as promptfoo writes it, or is too long, and a picture that is too large or is
#   not what the eval had, stay behind, and the person is told how many.
#   The downloaded models stay where they are: promptfoo downloads a model again when a project needs it.
#   A run on another machine is sent its evals alone (SENT): its other files hold its sign-in to promptfoo Cloud, the keys
#   of a device it was paired with, or its logs; the models are downloaded there again.
# Used by: harness.entries.pack_kept, tests/entries/test_promptfoo_by_project.py.

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from harness.entries import homes, pack_kept
from harness.runtime import anchored, file_lock, run_database, run_database_change

EVALS, MODELS = "promptfoo", "transformers"
BY_PROJECT = (EVALS, MODELS)
DATABASE, BLOBS, MEDIA = f"{EVALS}/promptfoo.db", f"{EVALS}/blobs", f"{EVALS}/media"
# promptfoo's migrations in its installation (src/migrate.ts), and the table it notes the ones it made in.
MIGRATIONS = "node_modules/promptfoo/dist/drizzle"
MADE = 'CREATE TABLE IF NOT EXISTS "__drizzle_migrations" (id SERIAL PRIMARY KEY, hash text NOT NULL, created_at numeric)'
# How large its pictures, sounds and films may be together, in bytes (one: as pack_kept's). What is over that stays behind.
PICTURES = 1 << 30
# What of it goes to another machine and comes back: the evals, and when one was last written.
SENT = re.compile(rf"{EVALS}|{re.escape(DATABASE)}(?:-wal|-shm|-journal)?|{EVALS}/evalLastWritten|(?:{BLOBS}|{MEDIA})(?:/.*)?",
                  re.DOTALL)
# A blob's name (its digest).
_HASH = re.compile(r"[0-9a-f]{64}")
# The kinds of pictures, sounds and films its viewer shows that hold nothing that runs.
_SHOWN = re.compile(r"(?:image/(?:png|jpe?g|gif|webp|bmp|avif|tiff)|(?:audio|video)/[\w.+-]+)")


# Returns: Whether ``rel`` of a project's folder stays on this computer when a run is on another machine.
def stays(rel: str, _at: Path) -> bool:
    return not SENT.fullmatch(rel)


# Returns: What the person is told of such a run on the project with folder ``mine``.
def left_here(mine: Path, name: str) -> list[str]:
    said = []
    try:
        settings = anchored.read_bytes(mine, f"{EVALS}/promptfoo.yaml", 1 << 20) or b""
    except OSError:
        settings = b""
    if re.search(rb"(?mi)^[ \t\"']*apiKey[\"']?[ \t]*:[ \t]*[^ \t\r\n]", settings):
        said.append(pack_kept.keys_stay(name, ["promptfoo Cloud"]))
    if pack_kept.names(mine, MODELS):
        said.append(f"The models {name} downloaded for its transformers: providers stay on this computer: the run on the "
                    "other machine downloads those it uses again, and they are not kept there.")
    return said


# Copies to ``to``, a project's folder, the evals in home ``home``, beside those it has by now.
# Returns: (what was left out; how many evals, scans, results, pictures and the like came).
def take(home: Path, to: Path) -> tuple[list[str], int]:
    anchored.folder(to, EVALS, mode=0o700)
    left, came = pack_kept.copied(home, MEDIA, to, MEDIA, over=False)
    if not (home / DATABASE).is_file():
        return left, came
    with file_lock.temporary_folder(dir=homes.closed(home), prefix="reading-") as t:
        new, rows = Path(t) / "new.db", Path(t) / "rows.db"
        try:
            there = sum(run_database.copied(home / DATABASE, rows, _plain(new)).values())
            run_database_change.add(rows, new)
            rows.unlink()
            has = (to / DATABASE).is_file()
            with closing(sqlite3.connect(new, isolation_level=None)) as con:
                if has:
                    # (What the project has by now stays as it is: an eval it has is not added again.)
                    con.executemany("DELETE FROM evals WHERE id = ?", run_database.rows(
                        to / DATABASE, "evals", "SELECT id FROM evals", most=None))
                    con.execute('DROP TABLE "__drizzle_migrations"')
                _files(con, home, to, Path(t))
                _whole(con)
                got = sum(con.execute(f'SELECT count(*) FROM "{n}"').fetchone()[0] for n in _tables(con))
            if has:
                run_database_change.add(new, to / DATABASE)
            else:
                with open(new, "rb+") as f:
                    os.fsync(f.fileno())
                anchored.move_in(new, to, DATABASE)
        except (OSError, ValueError, sqlite3.Error):
            # (It cannot be read, or promptfoo's installation is another one: all of it stays there.)
            return [*left, DATABASE], came
    return [*left, *([DATABASE] * (there - got))], came + got


# Makes the database ``new`` as promptfoo itself makes an empty one.
# Returns: The SQL of its tables as plain ones, which hold whatever has the right kind of value: what of it promptfoo's
#   own refuse, for want of a value or a key, is then left out row by row.
def _plain(new: Path) -> str:
    from harness.entries import install, registry

    entry = registry.get("promptfoo")
    at = install.installed(entry) if entry is not None else None
    if at is None:
        raise ValueError("promptfoo is not installed")
    top = at / MIGRATIONS
    with closing(sqlite3.connect(new, isolation_level=None)) as con:
        # (Nobody else sees it before it is whole, and on the disk.)
        con.execute("PRAGMA synchronous = OFF")
        con.execute(MADE)
        for one in json.loads((top / "meta" / "_journal.json").read_text(encoding="utf-8"))["entries"]:
            text = (top / f"{one['tag']}.sql").read_text(encoding="utf-8")
            con.executescript(text.replace("--> statement-breakpoint", ""))
            con.execute('INSERT INTO "__drizzle_migrations" ("hash", "created_at") VALUES (?, ?)',
                        (hashlib.sha256(text.encode()).hexdigest(), one["when"]))

        def column(name: str, kind: str, default: str | None) -> str:
            kind = "INTEGER" if kind.upper() == "INT" else kind.upper()
            # (A time SQLite wrote itself is text, and none in the column's kind: it is the time of the copy then.)
            default = str(int(time.time() * 1000)) if default == "CURRENT_TIMESTAMP" else default
            return f'"{name}" {kind}' + (f" NOT NULL DEFAULT {default}" if default is not None else "")

        return "".join(f'CREATE TABLE "{n}" ({", ".join(column(c[1], c[2], c[4]) for c in con.execute(f"PRAGMA table_info({n})"))});\n'
                       for n in _tables(con))


# Returns: The names of promptfoo's tables in ``con``, a database made by its migrations.
def _tables(con: sqlite3.Connection) -> list[str]:
    return [n for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            if not n.startswith(("sqlite_", "__"))]


# Takes out of ``con`` what belongs to nothing there: a result without its eval, a reference to a picture that is not.
def _whole(con: sqlite3.Connection) -> None:
    con.execute("PRAGMA foreign_keys = OFF")
    con.execute("BEGIN")
    con.execute("DELETE FROM eval_results WHERE id IS NULL OR eval_id IS NULL OR eval_id NOT IN (SELECT id FROM evals)")
    while lost := con.execute("PRAGMA foreign_key_check").fetchall():
        for table, row, *_ in lost:
            con.execute(f'DELETE FROM "{table}" WHERE rowid = ?', (row,))
    con.execute("COMMIT")


# Copies the pictures, sounds and films that ``con`` names from ``home`` to ``to``, by way of ``room``. One that is gone, is
#   too large, or is not what the eval had is taken out of ``con``: the eval shows without it.
def _files(con: sqlite3.Connection, home: Path, to: Path, room: Path) -> None:
    here, total = room / "blob", 0
    for name, kind in con.execute("SELECT substr(hash, 1, 100), substr(mime_type, 1, 100) FROM blob_assets").fetchall():
        rel, size = f"{BLOBS}/{name[:2]}/{name[2:4]}/{name}", None
        # (A page or an SVG would run in the viewer's page: promptfoo's own import gives neither its kind.)
        if not _SHOWN.fullmatch(kind):
            kind = "application/octet-stream"
            con.execute("UPDATE blob_assets SET mime_type = ? WHERE hash = ?", (kind, name))
        try:
            size = _file(home, rel, here, PICTURES - total) if _HASH.fullmatch(name) else None
            if size is not None and not (to / rel).is_file():
                anchored.move_in(here, to, rel)
                anchored.put_bytes(to, f"{rel}.meta.json", json.dumps({
                    "mimeType": kind, "sizeBytes": size, "provider": "filesystem", "key": rel}).encode(), mode=0o600)
        except (OSError, ValueError):
            size = None
        if size is None:
            con.execute("DELETE FROM blob_assets WHERE substr(hash, 1, 100) = ?", (name,))
        total += size or 0


# Copies blob ``rel`` of ``home`` to ``here``. Returns: Its size; None for one that is more than ``most`` or than one may
#   be (not read then), or whose digest is not its name.
def _file(home: Path, rel: str, here: Path, most: int) -> int | None:
    with anchored.parent_of(home, rel) as (d, name):
        size = anchored.lstat_at(d, name).st_size
    if size > min(pack_kept.ONE, most):
        return None
    here.unlink(missing_ok=True)
    anchored.put_file(home, rel, here.parent, here.name)
    with open(here, "rb") as f:
        return size if hashlib.file_digest(f, "sha256").hexdigest() == name else None
