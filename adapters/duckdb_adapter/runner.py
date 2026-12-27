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


# Returns: ``host`` and ``port`` as quack's address of a server.
def _quack(host: str, port: str) -> str:
    h = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"quack:{h}:{port}"


# Returns: The SQL that gives quack the token of the person's quack account ``env``, for its
#   server alone, so ATTACH 'quack:' reaches it; "" when none is connected.
def quack_secret(env: dict[str, str]) -> str:
    host = _plain(env.get("QUACK_HOST", ""), "server's host")
    if not host or not env.get("QUACK_TOKEN"):
        return ""
    port = _plain(env.get("QUACK_PORT", ""), "server's port") or "9494"
    return ("CREATE SECRET haskap_quack (TYPE quack, TOKEN getenv('QUACK_TOKEN'), "
            f"SCOPE '{_quack(host, port)}');")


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
        m = re.search(r"^\s*database:\s*([A-Za-z0-9_-]{1,64})\s*$", text, re.MULTILINE)
        sql = re.sub(r"^\s*database:.*$", "", text, flags=re.MULTILINE).strip()
        data = ctx.inputs.get("data")
        folder = Path(data) if data is not None else ctx.workspace
        if folder.is_file():
            folder = folder.parent
        kept = homes.home(ctx.entry.id)
        ui_home = kept / "ui-home"
        (ui_home / ".duckdb").mkdir(parents=True, exist_ok=True)
        env = self.environment(ctx, HOME=str(ui_home))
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
        run = [scanner.program(ctx), *self.FLAGS, "-bail", "-cmd",
               f".read '{script.as_posix()}'",
               str(kept / f"{m.group(1)}.duckdb") if m else ":memory:"]
        argv = ([PYTHON, "-I", "-c", KEEP_OPEN, *run] if sys.platform == "win32" else
                ["/bin/sh", "-c", 'tail -f /dev/null | sh -c "$0" "$@"', LINKED, "duckdb",
                 str(folder), *run])
        ro = [folder] if not folder.is_relative_to(ctx.workspace) else []
        plan = scanner.plan(ctx, argv, {**env, **odbc_env}, ro=ro, chdir=work)
        return said.plan(dataclasses.replace(plan, rw=(*plan.rw, kept)),
                         ["DuckDB opens your database"])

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
        secret = quack_secret(self.environment(ctx))
        init = " ".join((*_locked_after(ctx.install_dir, (*search_settings(folder),
                                                          "CALL start_ui_server();")),
                         *((secret,) if secret else ())))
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
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "serve":
            return self._serve(ctx)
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
        env = self.environment(ctx)
        odbc_env, server = self._odbc(ctx, env, body, folder)
        preamble += [s for s in (quack_secret(env), server) if s]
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
        plan = scanner.plan(ctx, argv, {**env, **odbc_env}, ro=ro, chdir=work)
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
        rows = max(0, len((ctx.outputs_dir / OUTPUT).read_text(
            encoding="utf-8", errors="replace").splitlines()) - 1)
        return Outcome(status="completed", outputs=outputs,
                       detail=f"DuckDB ran the query: {rows} rows.")


RUNNER = _Runner()
