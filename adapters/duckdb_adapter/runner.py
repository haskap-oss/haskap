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
#   memory, and "database: old/sales.duckdb" the person's own file of that name in their data,
#   to read. A "format:" line has the rows written another of its ways (FORMATS: result.json,
#   result.md...), and "duckdb:" lines give its command line's other options (-nullvalue,
#   -noheader, -storage-version...). Its format entry point lays SQL out as DuckDB's own formatter
#   does (-format-file): the working copy's .sql files, or the task's SQL. Its agent mode's
#   `duckdb` is shim/duckdb.py. Its httpfs, aws and azure extensions read remote files (https://, s3://, az://,
#   hf://) through the run's way out, and its postgres and mysql scanners reach servers on the
#   web on 443, and the person's own PostgreSQL and MySQL servers on their own ports: their
#   accounts (postgres: libpq's PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE, PGSSLMODE;
#   mysql: MYSQL_HOST, MYSQL_TCP_PORT, MYSQL_USER, MYSQL_PWD, MYSQL_DATABASE) are given to it
#   as those variables, which the scanners read when an ATTACH '' names no such option, and
#   the way out reaches exactly those hosts on those ports (manifest network.account_ports);
#   its iceberg extension attaches Iceberg REST catalogs and its unity_catalog
#   extension Unity Catalog ones on the hosts the SQL names (ATTACH ... (TYPE iceberg) or
#   (TYPE uc_catalog)) the same way; a CREATE SECRET in the SQL gives them the person's own
#   credentials. Its ODBC scanner reaches the server of their odbc account, written as the data
#   source "server" and opened as getvariable('server') when the SQL names that: with FreeTDS's
#   driver (SQL Server, Sybase), pinned with the driver manager it needs on Linux, or with a
#   driver file of theirs in their data folder. Its quack extension reaches the DuckDB of their
#   quack account (ATTACH 'quack:'), its token given as DuckDB's own secret; and the serve entry
#   point lets their other DuckDBs into a database here, on the token of their quack-server
#   account, until it is stopped. On Windows, which has no /bin/sh to start it and where a link needs a
#   privilege a person may not have, it is started by itself in its folder and finds the data
#   folder's files by their own names through its file_search_path setting instead (fixed with
#   the rest); its web UI is kept running by a small Python program holding its input open.
#   The home of that page is written by the page alone (page_home.py).
# Used by: harness.entries.run (loaded from this file as RUNNER),
#   adapters/motherduck_adapter/runner.py (the same runner, on DuckDB 1.5.6 with MotherDuck's
#   extension).

from __future__ import annotations

import re
import sys
from pathlib import Path

from adapters._shared import said, scanner
from adapters.duckdb_adapter import page_home
from adapters.duckdb_adapter.shim.duckdb import quack_secret, settings
from harness.entries.contract import Outcome
from harness.runtime import anchored

OUTPUT = "result.csv"
WORK = "work"
# The ways its rows can be written (a "format:" line): {its name: (its .mode, the file's ending)}.
FORMATS = {"csv": ("csv", "csv"), "tsv": ("tabs", "tsv"), "json": ("json", "json"),
           "jsonl": ("jsonlines", "jsonl"), "markdown": ("markdown", "md"), "html": ("html", "html"),
           "latex": ("latex", "tex"), "table": ("table", "txt"), "box": ("box", "box.txt"),
           "line": ("line", "line.txt"), "insert": ("insert result", "sql"),
           "quote": ("quote", "quote.txt")}
# Its command line's options a "duckdb:" line may not give: what Haskap sets (what it runs, where
# from, in which mode), its modes (a "format:" line's), what lets an extension in that DuckDB has
# not signed, and what prints the logins of the person's accounts.
REFUSED = ("-c", "-s", "-f", "-cmd", "-init", "-no-init", "-ui", "-serve", "-connect", "-agent",
           "-interactive", "-no-stdin", "-format", "-format-file", "-manual", "-unsigned",
           "-unredacted", "-safe", "-help", "-h", "-version", "-readonly",
           "-ascii", "-box", "-column", "-csv", "-html", "-json", "-jsonlines", "-line", "-list",
           "-markdown", "-quote", "-table")
# Its options that take a value, which is the next word.
VALUED = ("-newline", "-nullvalue", "-separator", "-storage-version")
_DATABASE = re.compile(r"^[ \t]*database:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE | re.IGNORECASE)
_LINES = re.compile(r"^[ \t]*(database|format|duckdb)[ \t]*:.*$", re.MULTILINE | re.IGNORECASE)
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
# The system's python3 (in a Windows jail, the trusted interpreter it is built with).
PYTHON = "/usr/bin/python3"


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


# The accounts' variables a served database's SQL uses, by what in it says so: a DuckDB that
# connects may ask for any variable, so a run that serves is given no other.
USES = {"postgres": re.compile(r"\bpostgres", re.IGNORECASE),
        "mysql": re.compile(r"\bmysql", re.IGNORECASE),
        "odbc": re.compile(r"\bodbc|getvariable\(\s*'server'", re.IGNORECASE),
        "quack": re.compile(r"\bquack:", re.IGNORECASE)}
# The SQL that opens the odbc account's server: named, so a query that does not use it opens none.
_SERVER = re.compile(r"\bgetvariable\(\s*'server'\s*\)", re.IGNORECASE)
_NAME = re.compile(r"[A-Za-z0-9_.:\-\[\]]{1,255}")
# Where its driver manager and FreeTDS's driver are, in its installation on Linux.
ODBC = "odbc"


# Returns: Account value ``value`` as a host, port or name that is written into a setting;
#   ValueError when it holds anything else.
def _plain(value: str, what: str) -> str:
    v = (value or "").strip()
    if v and not _NAME.fullmatch(v):
        raise ValueError(f"the {what} of your account is not one: {v!r}")
    return v


# Returns: (the SQL of the task ``text``, its "database:", "format:" and "duckdb:" lines left out).
def sql_of(text: str) -> str:
    return _LINES.sub("", text).strip()


# Returns: (the database a "database:" line of the task ``text`` opens: ":memory:" for none, a name's
#   kept in ``entry``'s home, a file's of the data ``folder``; the folder to bind read-write for it, or
#   None; its command line's option for it).
# Errors: ValueError for a name that is neither.
def database(entry, text: str, folder: Path) -> tuple[str, Path | None, tuple[str, ...]]:
    m = _DATABASE.search(text)
    if not m:
        return ":memory:", None, ()
    name = m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        from harness.entries import homes

        kept = homes.home(entry.id)
        return str(kept / f"{name}.duckdb"), kept, ()
    file = (Path(folder) / name).resolve()
    if not file.is_relative_to(Path(folder).resolve()) or not file.is_file():
        raise ValueError(f"a database: line names a database Haskap keeps (sales) or a DuckDB file "
                         f"of your data, and {name!r} is neither")
    return str(file), None, ("-readonly",)


# Returns: (its .mode, the file it is written to) of the task ``text``'s "format:" line.
# Errors: ValueError for one DuckDB does not write.
def result_format(text: str) -> tuple[str, str]:
    m = re.search(r"^[ \t]*format:[ \t]*(\S+)[ \t]*$", text, re.MULTILINE | re.IGNORECASE)
    if not m:
        return "csv", OUTPUT
    if m.group(1).lower() not in FORMATS:
        raise ValueError(f"a format: line takes {', '.join(FORMATS)}, not {m.group(1)!r} (for "
                         "Parquet or Excel, COPY (SELECT ...) TO 'out.parquet')")
    mode, ending = FORMATS[m.group(1).lower()]
    return mode, f"result.{ending}"


# Returns: The options the task's "duckdb:" lines give its command line.
# Errors: ValueError for one Haskap sets, or one that is no option.
def cli_options(ctx) -> list[str]:
    given = scanner.task_options(ctx, "duckdb")
    i = 0
    while i < len(given):
        flag = "-" + given[i].lstrip("-")
        if not given[i].startswith("-") or flag in REFUSED:
            raise ValueError(f"the task's duckdb: line gives {given[i]}, which Haskap sets for the "
                             "run, or which is not an option of DuckDB's")
        i += 2 if flag in VALUED else 1
    return given


# Returns: The text of the ODBC data source "server" of the person's odbc account ``env``, whose
#   driver is FreeTDS's at ``freetds``, or the file of theirs it names in ``folder``.
def odbc_source(env: dict[str, str], freetds: str, folder: Path) -> str:
    host = _plain(env.get("ODBC_HOST", ""), "server's host")
    if not host:
        return ""
    driver, own = freetds, (env.get("ODBC_DRIVER") or "").strip()
    if own:
        at = (Path(folder) / own).resolve()
        if not at.is_relative_to(Path(folder).resolve()) or not at.is_file():
            raise ValueError(f"your ODBC driver {own} is not a file in your data folder")
        driver = str(at)
    given = {"Driver": driver, "Server": host,
             "Port": _plain(env.get("ODBC_PORT", ""), "server's port") or "1433"}
    if env.get("ODBC_DATABASE"):
        given["Database"] = env["ODBC_DATABASE"].strip()
    for part in (env.get("ODBC_OPTIONS") or "").split(";"):
        name, eq, value = part.partition("=")
        if eq and name.strip():
            given[name.strip()] = value.strip()
    if any(c in f"{k}{v}" for k, v in given.items() for c in "\r\n\0"):
        raise ValueError("a setting of your ODBC account holds a line break")
    return "[server]\n" + "".join(f"{k} = {v}\n" for k, v in given.items())


# Its local web UI's port (its ui extension's ui_local_port default).
UI_PORT = 4213
# On Windows: the program that starts its command line (the rest of its own) with its input a
# pipe held open, so it stays up until the run is stopped, and ends with its status.
FORMATTER = Path(__file__).resolve().parent / "shim" / "haskap_duckdb_format.py"
KEEP_OPEN = ("import subprocess, sys; "
             "sys.exit(subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE).wait())")


# Said once, by the first run after an earlier version.
PUT_ASIDE = [f"what earlier runs could have left for DuckDB's page is in {page_home.ASIDE} now"]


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

    # Returns: (the variables its ODBC scanner needs, the SQL that opens the odbc account's
    #   server) for a run whose SQL is ``sql`` over ``folder``: the driver manager, FreeTDS's
    #   driver and the data sources, written in the run's scratch, where the installation holds
    #   them (Linux); on Windows, whose driver manager and SQL Server driver are its own, the
    #   server by its connection string.
    def _odbc(self, ctx, env: dict[str, str], sql: str, folder: Path) -> tuple[dict, str]:
        kept = Path(ctx.install_dir) / ODBC
        source, more, login = "DSN=server", {}, ""
        if kept.is_dir() and USES["odbc"].search(sql):
            driver = next(iter(sorted(kept.glob("tdsodbc/usr/lib/*/odbc/libtdsodbc.so"))), "")
            at = ctx.scratch / ODBC
            at.mkdir(parents=True, exist_ok=True)
            (at / "odbcinst.ini").write_text(f"[FreeTDS]\nDriver = {driver}\n", encoding="utf-8")
            (at / "odbc.ini").write_text(odbc_source(env, str(driver), folder), encoding="utf-8")
            libs = sorted({str(p.parent) for p in kept.glob("*/**/lib*.so.*")
                           if p.parent.name.endswith("-linux-gnu")})
            more = {"ODBCSYSINI": str(at), "ODBCINI": str(at / "odbc.ini"),
                    "LD_LIBRARY_PATH": ":".join(libs)}
        elif sys.platform == "win32" and env.get("ODBC_HOST"):
            host = _plain(env["ODBC_HOST"], "server's host")
            port = _plain(env.get("ODBC_PORT", ""), "server's port") or "1433"
            name = (env.get("ODBC_DATABASE") or "").replace("}", "}}").replace("'", "''")
            source = ("Driver={SQL Server};Server=" + f"{host},{port}"
                      + (";Database={" + name + "}" if name else ""))
        if env.get("ODBC_HOST") and _SERVER.search(sql):
            who = (", getenv('ODBC_USER'), getenv('ODBC_PASSWORD')" if env.get("ODBC_USER") else "")
            login = (f"LOAD odbc_scanner; SET VARIABLE server = odbc_connect('{source}'{who});")
        return more, login

    # Returns: The launch of its quack server: the task's SQL over the data files, then the
    #   database (a "database:" line's, kept in its home, or one in memory) served on the token
    #   of the person's quack-server account, at the port Haskap carries their other DuckDBs'
    #   connections to, until the run is stopped.
    def _serve(self, ctx):
        import dataclasses

        from harness.entries import homes

        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        sql = sql_of(text)
        data = ctx.inputs.get("data")
        folder = Path(data) if data is not None else ctx.workspace
        if folder.is_file():
            folder = folder.parent
        opened, _kept, how = database(ctx.entry, text, folder)
        # (Its SQL is the task's: it starts with a copy of what the person set in its page's home.)
        kept = homes.home(ctx.entry.id)
        moved_aside = page_home.settle(kept)
        env = self.environment(ctx)
        page_home.copy_for(kept, Path(env["HOME"]))
        if len(env.get("QUACK_SERVE_TOKEN", "")) < 4:
            raise ValueError("connect “Your DuckDB, for your other computers (quack)” in "
                             "Settings first: its token is what they connect with")
        from harness.entries import accounts

        for account, uses in USES.items():
            if not uses.search(sql):
                for f in accounts.ACCOUNTS[account].fields:
                    for name in (f.env, *f.also):
                        env.pop(name, None)
        port = _plain(env.get("QUACK_SERVE_PORT", ""), "port") or "9494"
        host = _plain(env.get("QUACK_SERVE_HOST", ""), "address")
        # (On Windows its port is one Haskap gives it as it starts: harness.entries.inbound.)
        number = "getenv('QUACK_SERVE_PORT')" if sys.platform == "win32" else f"'{port}'"
        token = "token = getenv('QUACK_SERVE_TOKEN')"
        if host in ("", "localhost", "127.0.0.1", "::1"):
            call = [f"SELECT 'served', listen_uri FROM quack_serve('quack:localhost:' || {number}, {token});"]
        else:
            # Their other computers: by HTTPS, on the certificate it makes once in its home,
            # whose fingerprint they give to check it.
            call = ["SELECT 'fingerprint', * FROM quack_generate_keys();",
                    (f"SELECT 'served', listen_uri FROM quack_serve('quack:0.0.0.0:' || {number}, "
                     f"allow_other_hostname = true, {token});")]
        odbc_env, server = self._odbc(ctx, env, sql, folder)
        base = settings(ctx.install_dir)
        moved, body = split_leading_settings(sql)
        script = ctx.scratch / "serve.sql"
        script.write_text("\n".join([
            *base[:-1], *moved, *search_settings(folder), base[-1], ".mode list",
            *((quack_secret(env),) if quack_secret(env) else ()), *((server,) if server else ()),
            body, "LOAD quack;", *call, ""]), encoding="utf-8")
        work = ctx.scratch / WORK
        work.mkdir(parents=True, exist_ok=True)
        run = [scanner.program(ctx), *self.FLAGS, *how, "-bail", "-cmd",
               f".read '{script.as_posix()}'", opened]
        argv = ([PYTHON, "-I", "-c", KEEP_OPEN, *run] if sys.platform == "win32" else
                ["/bin/sh", "-c", 'tail -f /dev/null | sh -c "$0" "$@"', LINKED, "duckdb",
                 str(folder), *run])
        ro = [folder] if not folder.is_relative_to(ctx.workspace) else []
        plan = scanner.plan(ctx, argv, {**env, **odbc_env}, ro=ro, chdir=work)
        return said.plan(dataclasses.replace(plan, rw=(*plan.rw, kept),
                                             hidden=page_home.closed(kept, "serve")),
                         [*(PUT_ASIDE if moved_aside else ()), "DuckDB opens your database"])

    # Its server's certificate, made on its first start, is kept for the next ones.
    def ended(self, ctx) -> None:
        from harness.entries import homes

        if getattr(getattr(ctx, "entry_point", None), "id", "") == "serve":
            page_home.keep_certificate(homes.home(ctx.entry.id), ctx.scratch / "home")

    # Returns: The launch of its local web UI (its ui extension's UI server, its pages from
    #   ui.duckdb.org through the run's way out) in the data folder, on its database (a
    #   "database:" line's, kept in its home) or one in memory, until the run is stopped: its
    #   command line kept reading a pipe that never ends, so it stays up.
    def _ui(self, ctx):
        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        data = ctx.inputs.get("data")
        folder = Path(data) if data is not None else ctx.workspace
        if folder.is_file():
            folder = folder.parent
        opened, _kept, how = database(ctx.entry, text, folder)
        work = ctx.scratch / WORK
        work.mkdir(parents=True, exist_ok=True)
        secret = quack_secret(self.environment(ctx))
        init = " ".join((*_locked_after(ctx.install_dir, (*search_settings(folder),
                                                          "CALL start_ui_server();")),
                         *((secret,) if secret else ())))
        if sys.platform == "win32":
            argv = [PYTHON, "-I", "-c", KEEP_OPEN, scanner.program(ctx), *self.FLAGS, *how,
                    "-cmd", init, opened]
        else:
            argv = ["/bin/sh", "-c", 'tail -f /dev/null | sh -c "$0" "$@"', LINKED, "duckdb",
                    str(folder), scanner.program(ctx), *self.FLAGS, *how, "-cmd", init, opened]
        ro = [folder] if not folder.is_relative_to(ctx.workspace) else []
        # Its own folder for its notebooks (~/.duckdb/extension_data/ui, which it makes only
        # below an existing ~/.duckdb), in its home so they are kept across runs.
        from harness.entries import homes

        # Written by its page alone (page_home.py).
        kept = homes.home(ctx.entry.id)
        moved_aside = page_home.settle(kept)
        environment = self.environment(ctx, HOME=str(kept / page_home.PAGE))
        plan = scanner.plan(ctx, argv, environment, ro=ro, chdir=work)
        import dataclasses

        return said.plan(dataclasses.replace(plan, rw=(*plan.rw, kept),
                                             hidden=page_home.closed(kept, "ui")),
                         [*(PUT_ASIDE if moved_aside else ()), "DuckDB's page opens"])

    def prepare(self, ctx):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "ui":
            return self._ui(ctx)
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "serve":
            return self._serve(ctx)
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "format":
            return self._format(ctx)
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("DuckDB needs the SQL to run (the task)")
        text = Path(task).read_text(encoding="utf-8")
        sql = sql_of(text)
        mode, result = result_format(text)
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
        env = self.environment(ctx)
        odbc_env, server = self._odbc(ctx, env, body, folder)
        preamble += [s for s in (quack_secret(env), server) if s]
        # (By / alone: its command line reads a \ in a dot command as an escape, as on Windows.)
        script.write_text("\n".join([*preamble, f".mode {mode}",
                                     f".output {(ctx.outputs_dir / result).as_posix()}", body, ""]),
                          encoding="utf-8")
        opened, kept, how = database(ctx.entry, text, folder)
        # Its folder: the data folder's entries, each a link, and room for what it writes. The
        # links are made in its jail as it starts and removed when it ends (LINKED), so they
        # name the data where it is there (on a machine too) and none is left behind.
        work = ctx.scratch / WORK
        work.mkdir(parents=True, exist_ok=True)
        argv = [scanner.program(ctx), *self.FLAGS, *cli_options(ctx), *how, "-batch", "-bail",
                "-f", str(script), opened]
        if sys.platform != "win32":
            argv = ["/bin/sh", "-c", LINKED, "duckdb", str(folder), *argv]
        ro = [folder] if not folder.is_relative_to(ctx.workspace) else []
        plan = scanner.plan(ctx, argv, {**env, **odbc_env}, ro=ro, chdir=work)
        import dataclasses

        # What its jail says of its steps, for its graph (adapters/_shared/said.py): it stops at
        # the first statement that fails (-bail), so a run that ended well ran each of them.
        cloud = re.search(r"^[^'\n-]*\bATTACH\b[^';]*'(md|motherduck):", body,
                          re.MULTILINE | re.IGNORECASE)
        moved_aside = page_home.settle(kept) if kept else False
        plan = dataclasses.replace(plan, rw=(*plan.rw, *((kept,) if kept else ())),
                                   hidden=page_home.closed(kept) if kept else ())
        return said.plan(plan, [*(PUT_ASIDE if moved_aside else ()),
                                "your SQL is ready", "DuckDB runs your SQL"],
                         [*(["MotherDuck ran its part"] if cloud else []),
                          "DuckDB wrote the last statement's rows"])

    # Returns: The launch of its formatter (-format-file, one file a run of it: injail
    #   shim/haskap_duckdb_format.py) over the working copy's .sql files, or over the SQL the task
    #   holds, which it writes as formatted.sql.
    def _format(self, ctx):
        task = ctx.inputs.get("task")
        text = sql_of(Path(task).read_text(encoding="utf-8")) if task is not None else ""
        work = ctx.scratch / WORK
        work.mkdir(parents=True, exist_ok=True)
        argv = [PYTHON, "-I", str(FORMATTER)]
        if text:
            (work / "task.sql").write_text(text + "\n", encoding="utf-8")
            argv += ["--out", str(ctx.outputs_dir / "formatted.sql"), str(work / "task.sql")]
        else:
            argv += [str(ctx.workspace)]
        argv += ["--", scanner.program(ctx), *self.FLAGS]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=(FORMATTER,), chdir=work, writes=True)

    def interpret(self, ctx, returncode, outputs, problems):
        from adapters._shared import outputs as collect_outputs

        if getattr(getattr(ctx, "entry_point", None), "id", "") == "format":
            ok = returncode == 0 and not problems
            return Outcome(status="completed" if ok else "failed", outputs=outputs,
                           problems=problems, detail="DuckDB laid out your SQL." if ok else
                           f"DuckDB's formatter exited with status {returncode}.")
        # What its SQL wrote in its folder (never a link to the data), kept as files/.
        work = ctx.scratch / WORK
        made = [p for p in work.rglob("*") if p.is_file() and not p.is_symlink()
                and not any(q.is_symlink() for q in p.relative_to(work).parents
                            if (work / q) != work and (work / q).is_symlink())] \
            if work.is_dir() else []
        for p in made:
            rel = p.relative_to(work).as_posix()
            anchored.put_file(work, rel, ctx.outputs_dir, f"files/{rel}")
        if made:
            outputs, problems = collect_outputs.collect(ctx)
        kept_up = {"ui": "DuckDB's web UI", "serve": "DuckDB's server"}.get(
            getattr(getattr(ctx, "entry_point", None), "id", ""))
        if kept_up:
            if not problems and returncode in (0, -15, 143):
                return Outcome(status="completed", outputs=outputs,
                               detail=f"{kept_up} was closed.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"{kept_up} exited with status {returncode}.")
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"DuckDB exited with status {returncode}.")
        if not (ctx.outputs_dir / OUTPUT).is_file():
            return Outcome(status="completed", outputs=outputs, detail="DuckDB ran the query.")
        rows = max(0, len((ctx.outputs_dir / OUTPUT).read_text(
            encoding="utf-8", errors="replace").splitlines()) - 1)
        return Outcome(status="completed", outputs=outputs,
                       detail=f"DuckDB ran the query: {rows} rows.")


RUNNER = _Runner()


# What it keeps, for Settings > Memory and its Setup: the secrets its page and its server stored, which they use by
# themselves, so that the person sees one they do not know. Never a value.
def home_items(home: Path) -> list[dict]:
    from harness.ui.words import tr

    return [{"kind": "other", "id": x["id"], "name": tr("Stored secret {name}", name=x["name"]),
             "detail": " · ".join((tr("stored by its server") if x["server"] else tr("stored in its page"),
                                   *([x["type"]] if x["type"] else []), *x["scope"])),
             "size": x["size"], "changed": _changed(Path(home) / x["file"])}
            for x in page_home.secrets(Path(home))]


def _changed(path: Path) -> float:
    try:
        return path.lstat().st_mtime
    except OSError:
        return 0.0


def _secret(home: Path, item: str) -> dict:
    found = next((x for x in page_home.secrets(Path(home)) if x["id"] == item), None)
    if found is None:
        raise ValueError("it keeps no such thing now")
    return found


def home_item_text(home: Path, item: str) -> str:
    from harness.ui.words import tr

    x = _secret(home, item)
    return "\n\n".join([
        "# " + tr("Stored secret {name}", name=x["name"]),
        tr("DuckDB uses it by itself when it reaches the addresses it is for. Its value is not shown "
           "here. Forget it if you do not know it."),
        *(f"`{line}`" for line in (x["type"], *x["scope"]) if line)])


def home_forget(home: Path, item: str) -> None:
    anchored.unlink(Path(home), _secret(home, item)["file"])
