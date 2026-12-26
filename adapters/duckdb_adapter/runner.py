# adapters/duckdb_adapter/runner.py
# Purpose: How Haskap starts DuckDB (its project's own pinned release build, unmodified) and
#   reads how it ended. The person's SQL (the task) runs in an in-memory database, in the
#   folder of their data (the data input, else the working copy, read-only), after settings
#   that keep it offline and fixed: its extensions only from its pinned installation's
#   extensions/ folder (read-only; a known one loaded when a query needs it, or by LOAD),
#   nothing ever installed, no community extension; the task's own leading SET/PRAGMA (threads,
#   memory_limit, TimeZone, motherduck_* and the rest) then run, and the configuration is
#   locked, so the SQL can still set what it needs but cannot loosen the extension controls
#   (UNSAFE_SETTINGS, which the lock keeps fixed). Its last statement's rows are written as result.csv; its agent mode is
#   off (plain output). It runs in a folder of its own whose entries are the data folder's
#   (each a link to it, read-only), so the SQL reads its files by their own names, and a file
#   the SQL writes there (COPY ... TO 'out.parquet', EXPORT DATABASE 'dump') is kept with the
#   run's outputs (files/). A "database: sales" line opens a database of that name kept
#   across runs in the home Haskap keeps for it (harness.entries.homes) instead of one in
#   memory. Its httpfs, aws and azure extensions read remote files (https://, s3://, az://,
#   hf://) through the run's way out, and its postgres and mysql scanners reach servers on the
#   web on 443, and the person's own PostgreSQL and MySQL servers on their own ports: their
#   accounts (postgres: libpq's PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE, PGSSLMODE;
#   mysql: MYSQL_HOST, MYSQL_TCP_PORT, MYSQL_USER, MYSQL_PWD, MYSQL_DATABASE) are given to it
#   as those variables, which the scanners read when an ATTACH '' names no such option, and
#   the way out reaches exactly those hosts on those ports (manifest network.account_ports);
#   its iceberg extension attaches Iceberg REST catalogs and its unity_catalog
#   extension Unity Catalog ones on the hosts the SQL names (ATTACH ... (TYPE iceberg) or
#   (TYPE uc_catalog)) the same way; a CREATE SECRET in the SQL gives them the person's own
#   credentials. On Windows, which has no /bin/sh to start it and where a link needs a
#   privilege a person may not have, it is started by itself in its folder and finds the data
#   folder's files by their own names through its file_search_path setting instead (fixed with
#   the rest); its web UI is kept running by a small Python program holding its input open.
# Used by: harness.entries.run (loaded from this file as RUNNER),
#   adapters/motherduck_adapter/runner.py (the same runner, on DuckDB 1.5.6 with MotherDuck's
#   extension).

from __future__ import annotations

import re
import sys
from pathlib import Path

from adapters._shared import said, scanner
from harness.entries.contract import Outcome

OUTPUT = "result.csv"
WORK = "work"
# The settings that keep untrusted or unpinned extensions out: where extensions load from, the
# repositories they install from, and the signature and metadata checks. The task may not change
# any of these (DuckDB cannot turn allow_community_extensions or allow_unsigned_extensions back
# on once set, but autoinstall and the directories it could, so the locked configuration must
# stay); one of them, left in the SQL, is refused there by the lock.
UNSAFE_SETTINGS = frozenset({
    "allow_community_extensions", "allow_unsigned_extensions", "allow_extension_repositories",
    "allow_extensions_metadata_mismatch", "allow_parser_override_extension",
    "active_grammar_extensions", "autoinstall_known_extensions",
    "autoinstall_extension_repository", "custom_extension_repository", "extension_directories",
    "extension_repository_directory", "lock_configuration"})
# A leading SET (or a PRAGMA that assigns a value) names the setting it changes.
_SET = re.compile(r"""^\s*set\s+(?:global\s+|session\s+|local\s+)?(?:variable\s+)?
                      ("(?:[^"]|"")+"|'(?:[^']|'')+'|[A-Za-z_]\w*)\s*(?:=|\bto\b)""",
                  re.IGNORECASE | re.VERBOSE)
_PRAGMA = re.compile(r"""^\s*pragma\s+
                         ("(?:[^"]|"")+"|'(?:[^']|'')+'|[A-Za-z_]\w*)\s*=""",
                     re.IGNORECASE | re.VERBOSE)
# Its start in its folder: a link to each entry of the data folder ($1) that is not there yet,
# then DuckDB (the rest), then those links removed; its status is DuckDB's.
LINKED = ('d="$1"; shift; for f in "$d"/* "$d"/.[!.]*; do n="${f##*/}"; '
          '[ -e "$f" ] && [ ! -e "$n" ] && [ ! -L "$n" ] && ln -s "$f" "$n"; done; '
          '"$@"; rc=$?; for f in ./* ./.[!.]*; do [ -L "$f" ] && rm -f "$f"; done; exit $rc')
# Where its pinned extensions are, in its installation (manifest install.extra).
EXTENSIONS = "extensions"
# The system's python3 (in a Windows jail, the trusted interpreter it is built with).
PYTHON = "/usr/bin/python3"


# Returns: The settings run before the SQL, its extensions in ``install_dir``.
def settings(install_dir: Path) -> tuple[str, ...]:
    folder = str(Path(install_dir) / EXTENSIONS).replace("'", "''")
    return (f"SET extension_directories = ['{folder}'];",
            "SET autoinstall_known_extensions = false;",
            "SET autoload_known_extensions = true;",
            "SET allow_community_extensions = false;",
            "SET allow_unsigned_extensions = false;",
            "SET lock_configuration = true;")


# Returns: The settings that find the data folder's files by their own names when no link to
#   them is made in its folder (on Windows): DuckDB's file_search_path at ``folder``, set before
#   the configuration is locked; () elsewhere.
def search_settings(folder: Path) -> tuple[str, ...]:
    if sys.platform != "win32":
        return ()
    return ("SET file_search_path = '" + str(folder).replace("'", "''") + "';",)


# Returns: ``settings(install_dir)`` with ``extra`` before its last (the lock).
def _locked_after(install_dir: Path, extra: tuple[str, ...]) -> tuple[str, ...]:
    fixed = settings(install_dir)
    return (*fixed[:-1], *extra, fixed[-1])


# Returns: The index just past the ``;`` that ends the statement at ``i`` in ``s`` (or len(s)
#   when there is none), passing over single- and double-quoted strings and -- and /* */
#   comments so a semicolon inside one does not end it.
def _statement_end(s: str, i: int) -> int:
    n = len(s)
    while i < n:
        c = s[i]
        if c in "'\"":
            i += 1
            while i < n:
                if s[i] == c:
                    if i + 1 < n and s[i + 1] == c:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
        elif c == "-" and s[i + 1:i + 2] == "-":
            j = s.find("\n", i)
            i = n if j < 0 else j + 1
        elif c == "/" and s[i + 1:i + 2] == "*":
            j = s.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c == ";":
            return i + 1
        else:
            i += 1
    return n


# Returns: The index of the first non-blank in ``s`` from ``i``, skipping whitespace and -- and
#   /* */ comments.
def _skip_blank(s: str, i: int) -> int:
    n = len(s)
    while i < n:
        c = s[i]
        if c.isspace():
            i += 1
        elif c == "-" and s[i + 1:i + 2] == "-":
            j = s.find("\n", i)
            i = n if j < 0 else j + 1
        elif c == "/" and s[i + 1:i + 2] == "*":
            j = s.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            break
    return i


# Returns: The lower-cased setting a statement assigns (a SET, or a PRAGMA written as
#   name=value), or None (anything else: a PRAGMA command, or not a SET/PRAGMA at all).
def _setting_assigned(stmt: str) -> str | None:
    m = _SET.match(stmt) or _PRAGMA.match(stmt)
    return m.group(1).strip("\"'").lower() if m else None


# Returns: (the task's leading SET/PRAGMA assignments that are safe to apply before the
#   configuration is locked, each ending with ';', in order; the rest of the SQL). The walk
#   stops at the first statement that is not a safe assignment -- a SET of a fixed setting
#   (UNSAFE_SETTINGS), a SET that is not at the top, or any other statement -- so the person's
#   own threads, memory_limit, TimeZone and the like work, while a change to a fixed setting
#   stays in the SQL, where the lock refuses it.
def split_leading_settings(sql: str) -> tuple[list[str], str]:
    moved: list[str] = []
    i, n = 0, len(sql)
    while True:
        j = _skip_blank(sql, i)
        if j >= n:
            i = j
            break
        end = _statement_end(sql, j)
        name = _setting_assigned(sql[j:end])
        if name is None or name in UNSAFE_SETTINGS:
            break
        moved.append(sql[j:end].strip().rstrip(";").strip() + ";")
        i = end
    return moved, sql[i:]


# Its local web UI's port (its ui extension's ui_local_port default).
UI_PORT = 4213
# On Windows: the program that starts its command line (the rest of its own) with its input a
# pipe held open, so it stays up until the run is stopped, and ends with its status.
KEEP_OPEN = ("import subprocess, sys; "
             "sys.exit(subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE).wait())")


class _Runner:
    # Its command line's own options before the rest: plain output, its agent mode off (a
    # DuckDB 2 option; MotherDuck's DuckDB 1.5.6 has no agent mode).
    FLAGS: tuple[str, ...] = ("-no-agent",)
    # Extensions loaded in the preamble (before the lock) when the task has its own leading
    # settings, so settings those extensions register (SET motherduck_* ...) can be set then;
    # none for DuckDB, whose core settings need no extension.
    PRELOAD: tuple[str, ...] = ()

    # Returns: Its environment: Haskap's own for the run (``extra`` too), after the saved
    #   fields of the accounts its manifest declares that the person connected (their database
    #   servers' variables, as its scanners read them).
    def environment(self, ctx, **extra) -> dict[str, str]:
        from harness.entries import accounts

        manifest = getattr(getattr(ctx, "entry", None), "manifest", None)
        saved = accounts.env_for(manifest) if manifest is not None else {}
        return {**saved, **scanner.env(ctx, **extra)}

    # Returns: The launch of its local web UI (its ui extension's UI server, its pages from
    #   ui.duckdb.org through the run's way out) in the data folder, on its database (a
    #   "database:" line's, kept in its home) or one in memory, until the run is stopped: its
    #   command line kept reading a pipe that never ends, so it stays up.
    def _ui(self, ctx):
        import re

        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        m = re.search(r"^\s*database:\s*([A-Za-z0-9_-]{1,64})\s*$", text, re.MULTILINE)
        data = ctx.inputs.get("data")
        folder = Path(data) if data is not None else ctx.workspace
        if folder.is_file():
            folder = folder.parent
        database = ":memory:"
        if m:
            from harness.entries import homes

            database = str(homes.home(ctx.entry.id) / f"{m.group(1)}.duckdb")
        work = ctx.scratch / WORK
        work.mkdir(parents=True, exist_ok=True)
        init = " ".join(_locked_after(ctx.install_dir, (*search_settings(folder),
                                                        "CALL start_ui_server();")))
        if sys.platform == "win32":
            argv = [PYTHON, "-I", "-c", KEEP_OPEN, scanner.program(ctx), *self.FLAGS,
                    "-cmd", init, database]
        else:
            argv = ["/bin/sh", "-c", 'tail -f /dev/null | sh -c "$0" "$@"', LINKED, "duckdb",
                    str(folder), scanner.program(ctx), *self.FLAGS, "-cmd", init, database]
        ro = [folder] if not folder.is_relative_to(ctx.workspace) else []
        # Its own folder for its notebooks (~/.duckdb/extension_data/ui, which it makes only
        # below an existing ~/.duckdb), in its home so they are kept across runs.
        from harness.entries import homes

        ui_home = homes.home(ctx.entry.id) / "ui-home"
        (ui_home / ".duckdb").mkdir(parents=True, exist_ok=True)
        environment = self.environment(ctx, HOME=str(ui_home))
        plan = scanner.plan(ctx, argv, environment, ro=ro, chdir=work)
        import dataclasses

        return said.plan(dataclasses.replace(plan, rw=(*plan.rw, homes.home(ctx.entry.id))),
                         ["DuckDB's page opens"])

    def prepare(self, ctx):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "ui":
            return self._ui(ctx)
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("DuckDB needs the SQL to run (the task)")
        import re

        text = Path(task).read_text(encoding="utf-8")
        m = re.search(r"^\s*database:\s*([A-Za-z0-9_-]{1,64})\s*$", text, re.MULTILINE)
        sql = re.sub(r"^\s*database:.*$", "", text, flags=re.MULTILINE).strip()
        if not sql:
            raise ValueError("the task holds no SQL")
        data = ctx.inputs.get("data")
        folder = Path(data) if data is not None else ctx.workspace
        if folder.is_file():
            folder = folder.parent
        script = ctx.scratch / "query.sql"
        # The task's own leading SET/PRAGMA (threads, memory_limit, TimeZone, motherduck_* ...)
        # run after the extension settings and before the lock, so they take effect while the
        # configuration that keeps extensions pinned still gets locked. An extension whose
        # settings they name is loaded first (PRELOAD).
        base = settings(ctx.install_dir)
        moved, body = split_leading_settings(sql)
        preamble = [*base[:-1], *(self.PRELOAD if moved else ()), *moved,
                    *search_settings(folder), base[-1]]
        # (By / alone: its command line reads a \ in a dot command as an escape, as on Windows.)
        script.write_text("\n".join([*preamble, ".mode csv",
                                     f".output {(ctx.outputs_dir / OUTPUT).as_posix()}", body, ""]),
                          encoding="utf-8")
        database, kept = ":memory:", ()
        if m:
            from harness.entries import homes

            database = str(homes.home(ctx.entry.id) / f"{m.group(1)}.duckdb")
            kept = (homes.home(ctx.entry.id),)
        # Its folder: the data folder's entries, each a link, and room for what it writes. The
        # links are made in its jail as it starts and removed when it ends (LINKED), so they
        # name the data where it is there (on a machine too) and none is left behind.
        work = ctx.scratch / WORK
        work.mkdir(parents=True, exist_ok=True)
        argv = [scanner.program(ctx), *self.FLAGS, "-batch", "-bail", "-f", str(script),
                database]
        if sys.platform != "win32":
            argv = ["/bin/sh", "-c", LINKED, "duckdb", str(folder), *argv]
        ro = [folder] if not folder.is_relative_to(ctx.workspace) else []
        plan = scanner.plan(ctx, argv, self.environment(ctx), ro=ro, chdir=work)
        import dataclasses

        # What its jail says of its steps, for its graph (adapters/_shared/said.py): it stops at
        # the first statement that fails (-bail), so a run that ended well ran each of them.
        cloud = re.search(r"^[^'\n-]*\bATTACH\b[^';]*'(md|motherduck):", body,
                          re.MULTILINE | re.IGNORECASE)
        return said.plan(dataclasses.replace(plan, rw=(*plan.rw, *kept)),
                         ["your SQL is ready", "DuckDB runs your SQL"],
                         [*(["MotherDuck ran its part"] if cloud else []),
                          "DuckDB wrote the last statement's rows"])

    def interpret(self, ctx, returncode, outputs, problems):
        import shutil

        from adapters._shared import outputs as collect_outputs

        # What its SQL wrote in its folder (never a link to the data), kept as files/.
        work = ctx.scratch / WORK
        made = [p for p in work.rglob("*") if p.is_file() and not p.is_symlink()
                and not any(q.is_symlink() for q in p.relative_to(work).parents
                            if (work / q) != work and (work / q).is_symlink())] \
            if work.is_dir() else []
        for p in made:
            dest = ctx.outputs_dir / "files" / p.relative_to(work)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)
        if made:
            outputs, problems = collect_outputs.collect(ctx)
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "ui":
            if not problems and returncode in (0, -15, 143):
                return Outcome(status="completed", outputs=outputs,
                               detail="DuckDB's web UI was closed.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"DuckDB's web UI exited with status {returncode}.")
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"DuckDB exited with status {returncode}.")
        rows = max(0, len((ctx.outputs_dir / OUTPUT).read_text(
            encoding="utf-8", errors="replace").splitlines()) - 1)
        return Outcome(status="completed", outputs=outputs,
                       detail=f"DuckDB ran the query: {rows} rows.")


RUNNER = _Runner()
