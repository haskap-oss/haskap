# adapters/promptfoo_adapter/kept_by_project.py
# Purpose: What promptfoo keeps between runs, a project's own for each project (harness.entries.pack_kept): its settings
#   folder with its database of evals (EVALS), and the models its transformers: providers downloaded (MODELS); its own
#   runs' cache of answers beside them (runner.py). The code of a config runs beside that database and can write in it as
#   it likes, so what one project's run leaves there is no other project's: not its answers, and not a trigger that
#   turns each failed test into a passed one.
#   While the folder was every project's, the evals of all were in one database. A project's folder begins with those of
#   them that are its own: whose config was in a folder of one of its runs, as Haskap recorded that run (host/run.json),
#   or in the project's own folder. Their rows are read one by one in a process that can do nothing else
#   (harness.runtime.run_database), checked, and written in a new database made by promptfoo's own migrations: nothing of
#   the old file's schema comes along. The others stay where they are, in a database no run is given any more, and the
#   person is told once where (``before``). The downloaded models stay there too: any run could have changed them, and
#   promptfoo downloads a model again when a project needs it.
# Used by: harness.entries.pack_kept, tests/entries/test_promptfoo_by_project.py.

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from harness.entries import pack_kept, project_names
from harness.runtime import anchored, run_database

EVALS, MODELS = "promptfoo", "transformers"
BY_PROJECT = (EVALS, MODELS)
DATABASE = f"{EVALS}/promptfoo.db"
# What the person is told once, in the project's folder.
NOTE = "haskap-evals.json"
# promptfoo's migrations in its installation (src/migrate.ts), and the table it notes the ones it made in.
MIGRATIONS = "node_modules/promptfoo/dist/drizzle"
MADE = 'CREATE TABLE IF NOT EXISTS "__drizzle_migrations" (id SERIAL PRIMARY KEY, hash text NOT NULL, created_at numeric)'
# How many rows are read at once, fewer where that many are too much for the reader; and how many evals are copied at once.
AT_ONCE, TOGETHER = 500, 50
# An id of an eval or a row, and a blob's name (its digest).
_ID = re.compile(r"[\w:.-]{1,200}")
_HASH = re.compile(r"[0-9a-f]{64}")
# The kinds of pictures, sounds and films its viewer shows that hold nothing that runs.
_SHOWN = re.compile(r"(?:image/(?:png|jpe?g|gif|webp|bmp|avif|tiff)|(?:audio|video)/[\w.+-]+)")


# What cannot be taken over as it is there.
class _NotIt(ValueError):
    pass


# Copies to ``making``, the folder of a project that has none yet, the evals in home ``home`` that are the project's.
def first(home: Path, making: Path) -> None:
    anchored.folder(making, EVALS, mode=0o700)
    if not (home / DATABASE).is_file():
        return
    name, came, left = making.name.removeprefix(pack_kept.MAKING), 0, 0
    with tempfile.TemporaryDirectory(dir=making, prefix="reading-") as t:
        new = Path(t) / "new.db"
        try:
            _made(new)
            came, left = _evals(home, making, new, _whose(name))
        except (OSError, ValueError, sqlite3.Error):
            # (It cannot be read, or promptfoo's installation is another one: all of it stays there.)
            came, left = 0, -1
        if came:
            anchored.put_bytes(making, DATABASE, new.read_bytes(), mode=0o600)
    if left:
        anchored.put_bytes(making, NOTE, json.dumps({"came": came, "left": left}).encode(), mode=0o600)


# Returns: What the person is told, once, of the evals that were not this project's.
def before(mine: Path, _run_dir: Path | None, entry, _given: dict) -> list[str]:
    try:
        doc = json.loads(anchored.read_bytes(mine, NOTE) or b"{}")
        came, left = int(doc.get("came") or 0), int(doc.get("left") or 0)
    except (OSError, ValueError, AttributeError):
        return []
    if not left:
        return []
    anchored.put_bytes(mine, NOTE, b"{}", mode=0o600)
    folder = mine.parent.parent / EVALS
    others = "The evals made before" if left < 0 else f"{left} evals made before that are not known to be this project's"
    return [f"{entry.manifest.name} now keeps the evals of each project apart."
            + (f" {came} earlier evals of this project came along." if came else "")
            + f" {others} stay in {folder / 'promptfoo.db'}, which no run is given any more. To look at them, run "
            f"promptfoo's own viewer on a copy of that folder: PROMPTFOO_CONFIG_DIR=<the copy> npx promptfoo view. (Any "
            "project's run could write there: do not run an eval again from it unless you know it.)"]


def after(_mine: Path, _run_dir: Path | None, _entry) -> list[str]:
    return []


# Returns: Whether a folder is the project ``name``'s: its own, or one of a run on it.
def _whose(name: str):
    from harness.host import cli, run_files

    root, known = cli.runs_root().resolve(), {}

    def is_its(folder) -> bool:
        if not isinstance(folder, str) or "\0" in folder:
            return False
        at = Path(folder)
        if not at.is_absolute() or ".." in at.parts:
            return False
        with contextlib.suppress(ValueError):
            run = at.relative_to(root).parts[0]
            if run not in known:
                doc = run_files.read_json(root / run / run_files.HOST_DIR / cli.RUN_FILE)
                known[run] = project_names.of(str(doc.get("repo") or "")) if isinstance(doc, dict) else ""
            return known[run] == name
        return name != project_names.NONE and any(project_names.of(p) == name for p in (at, *at.parents))

    return is_its


# Makes the database ``new`` as promptfoo itself makes an empty one.
def _made(new: Path) -> None:
    from harness.entries import install, registry

    entry = registry.get("promptfoo")
    at = install.installed(entry) if entry is not None else None
    if at is None:
        raise _NotIt("promptfoo is not installed")
    top = at / MIGRATIONS
    with closing(sqlite3.connect(new, isolation_level=None)) as con:
        con.execute(MADE)
        for one in json.loads((top / "meta" / "_journal.json").read_text(encoding="utf-8"))["entries"]:
            text = (top / f"{one['tag']}.sql").read_text(encoding="utf-8")
            con.executescript(text.replace("--> statement-breakpoint", ""))
            con.execute('INSERT INTO "__drizzle_migrations" ("hash", "created_at") VALUES (?, ?)',
                        (hashlib.sha256(text.encode()).hexdigest(), one["when"]))


# The old database in home ``home``, read a few plain rows at a time.
class _Old:

    def __init__(self, home: Path, new: sqlite3.Connection):
        self.db, self.new, self.shared = home / DATABASE, new, {}

    # Returns: The columns table ``table`` has in both, with the type each is declared in the new one. (An older
    #   promptfoo's has fewer.)
    def columns(self, table: str) -> dict[str, str]:
        if table not in self.shared:
            kinds = {r[1]: r[2].lower() for r in self.new.execute(f'PRAGMA table_info("{table}")')}
            self.shared[table] = kinds if self._has(table, kinds) else {k: v for k, v in kinds.items()
                                                                       if self._has(table, [k])}
        return self.shared[table]

    def _has(self, table: str, names) -> bool:
        try:
            run_database.rows(self.db, table, f'SELECT {_named(names)} FROM "{table}" LIMIT 0')
        except sqlite3.OperationalError:
            return False
        return True

    # Returns: The rows of ``table`` where ``column`` is one of ``values``, each {column: value}, checked; of all its
    #   rows, and only the columns ``only``, for None.
    # Errors: _NotIt for one that holds what promptfoo does not write there; run_database.rows's.
    def rows(self, table: str, column: str, values, only=()) -> list[dict]:
        cols = {k: v for k, v in self.columns(table).items() if not only or k in only}
        if column not in self.columns(table) or values is not None and not values:
            return []
        if values is not None and len(values) > AT_ONCE:
            return self.rows(table, column, values[:AT_ONCE], only) + self.rows(table, column, values[AT_ONCE:], only)
        asked = f'"{column}" IN ({", ".join("?" * len(values))}) AND ' if values is not None else ""
        out, last, many = [], 0, AT_ONCE
        while True:
            try:
                got = run_database.rows(self.db, table, f'SELECT rowid, {_named(cols)} FROM "{table}" WHERE {asked}'
                                        "rowid > ? ORDER BY rowid LIMIT ?", (*(values or ()), last, many), most=many)
            except run_database.Unreadable:
                if many == 1:
                    raise
                many = max(1, many // 8)
                continue
            out += [_checked(dict(zip(cols, row[1:], strict=True)), cols) for row in got]
            if len(got) < many:
                return out
            last = got[-1][0]


def _named(columns) -> str:
    return ", ".join(f'"{c}"' for c in columns)


# Returns: ``row``, when each value is of the kind its column in ``cols`` is declared as (or the time promptfoo's
#   default writes). Errors: _NotIt.
def _checked(row: dict, cols: dict[str, str]) -> dict:
    for name, v in row.items():
        kind = cols[name]
        fits = v is None or (isinstance(v, str) if kind == "text" else isinstance(v, (int, float)) or (
            isinstance(v, str) and re.fullmatch(r"[\d: -]{10,19}", v)))
        if not fits:
            raise _NotIt(f"{name} is no {kind}")
    return row


# Copies the evals of the database in ``home`` that are ``its`` to the database ``new``, and the files they show to
#   the folder ``making``. Returns: How many came, and how many did not.
def _evals(home: Path, making: Path, new: Path, its) -> tuple[int, int]:
    with closing(sqlite3.connect(new, isolation_level=None)) as con:
        con.execute("PRAGMA foreign_keys = ON")
        old = _Old(home, con)
        every = [r["id"] for r in old.rows("evals", "id", None, only=("id",))]
        mine = [x for x in every if isinstance(x, str) and _ID.fullmatch(x)]
        mine = [x for i in range(0, len(mine), TOGETHER) for x in _its(old, mine[i:i + TOGETHER], its)]
        came = sum(_took(old, con, home, making, mine[i:i + TOGETHER]) for i in range(0, len(mine), TOGETHER))
        with contextlib.suppress(_NotIt, OSError, sqlite3.Error):
            # (Its scans of model files, by where the files were.)
            scans = [r["id"] for r in old.rows("model_audits", "id", None, only=("id", "model_path"))
                     if its(r["model_path"])]
            _put(con, "model_audits", old.rows("model_audits", "id", scans))
    return came, len(every) - came


# Returns: Those of the evals ``some`` whose config was in a folder of the project.
def _its(old: _Old, some: list[str], its) -> list[str]:
    try:
        got = old.rows("evals", "id", some, only=("id", "config"))
    except (_NotIt, run_database.Unreadable):
        return [x for one in some for x in _its(old, [one], its)] if len(some) > 1 else []
    return [r["id"] for r in got if its(_folder(r["config"]))]


def _folder(config: str | None):
    try:
        return json.loads(config or "{}").get("basePath")
    except (ValueError, AttributeError, RecursionError):
        return None


# Copies the evals ``some``, or each of them that can be. Returns: How many came.
def _took(old: _Old, con: sqlite3.Connection, home: Path, making: Path, some: list[str]) -> int:
    con.execute("BEGIN")
    try:
        _copy(old, con, home, making, some)
        con.execute("COMMIT")
        return len(some)
    except (_NotIt, run_database.Unreadable, sqlite3.Error):
        con.execute("ROLLBACK")
    return sum(_took(old, con, home, making, [one]) for one in some) if len(some) > 1 else 0


# Copies the evals ``some`` with all that belongs to them.
def _copy(old: _Old, con: sqlite3.Connection, home: Path, making: Path, some: list[str]) -> None:
    _put(con, "evals", old.rows("evals", "id", some))
    results = old.rows("eval_results", "eval_id", some)
    for link, table, by in (("evals_to_prompts", "prompts", "prompt_id"), ("evals_to_tags", "tags", "tag_id"),
                            ("evals_to_datasets", "datasets", "dataset_id")):
        links = old.rows(link, "eval_id", some)
        wanted = {r[by] for r in links} | ({r.get(by) for r in results} if table == "prompts" else set())
        _put(con, table, old.rows(table, "id", sorted(str(x) for x in wanted if x)), once=True)
        _put(con, link, links)
    _put(con, "eval_results", results)
    traces = old.rows("traces", "evaluation_id", some)
    _put(con, "traces", traces)
    _put(con, "spans", old.rows("spans", "trace_id", [t["trace_id"] for t in traces]))
    refs = old.rows("blob_references", "eval_id", some)
    kinds = {r["hash"]: r for r in old.rows("blob_assets", "hash", sorted({str(r["blob_hash"]) for r in refs}))}
    for name, asset in kinds.items():
        rel = f"{EVALS}/blobs/{name[:2]}/{name[2:4]}/{name}"
        data = anchored.read_bytes(home, rel) if _HASH.fullmatch(name) else None
        if data is None or hashlib.sha256(data).hexdigest() != name:
            # (The picture or sound is gone, or is not what the eval had: the eval shows without it.)
            continue
        # (A page or an SVG would run in the viewer's page: promptfoo's own import gives neither its kind.)
        if not _SHOWN.fullmatch(str(asset["mime_type"])):
            asset["mime_type"] = "application/octet-stream"
        _put(con, "blob_assets", [asset], once=True)
        _put(con, "blob_references", [r for r in refs if r["blob_hash"] == name])
        anchored.put_bytes(making, rel, data, mode=0o600)
        anchored.put_bytes(making, f"{rel}.meta.json", json.dumps({"mimeType": asset["mime_type"], "sizeBytes": len(data),
                           "provider": "filesystem", "key": rel}).encode(), mode=0o600)


# Puts ``rows`` in table ``table``; with ``once``, those that are not there yet.
def _put(con: sqlite3.Connection, table: str, rows: list[dict], once: bool = False) -> None:
    for row in rows:
        con.execute(f'INSERT {"OR IGNORE " if once else ""}INTO "{table}" ({_named(row)}) VALUES '
                    f'({", ".join("?" * len(row))})', tuple(row.values()))
