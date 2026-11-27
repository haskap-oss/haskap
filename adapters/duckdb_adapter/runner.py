# adapters/duckdb_adapter/runner.py
# Purpose: How Haskap starts DuckDB (its project's own pinned release build, unmodified) and
#   reads how it ended. The person's SQL (the task) runs in an in-memory database, in the
#   folder of their data (the data input, else the working copy, read-only), after settings
#   that keep it offline and fixed: its extensions only from its pinned installation's
#   extensions/ folder (read-only; a known one loaded when a query needs it, or by LOAD),
#   nothing ever installed, no community extension, the configuration then locked so the SQL
#   cannot change it. Its last statement's rows are written as result.csv; its agent mode is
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
#   credentials.
# Used by: harness.entries.run (loaded from this file as RUNNER),
#   adapters/motherduck_adapter/runner.py (the same runner, on DuckDB 1.5.6 with MotherDuck's
#   extension).

from __future__ import annotations

from pathlib import Path

from adapters._shared import scanner
from harness.entries.contract import Outcome

OUTPUT = "result.csv"
WORK = "work"
# Its start in its folder: a link to each entry of the data folder ($1) that is not there yet,
# then DuckDB (the rest), then those links removed; its status is DuckDB's.
LINKED = ('d="$1"; shift; for f in "$d"/* "$d"/.[!.]*; do n="${f##*/}"; '
          '[ -e "$f" ] && [ ! -e "$n" ] && [ ! -L "$n" ] && ln -s "$f" "$n"; done; '
          '"$@"; rc=$?; for f in ./* ./.[!.]*; do [ -L "$f" ] && rm -f "$f"; done; exit $rc')
# Where its pinned extensions are, in its installation (manifest install.extra).
EXTENSIONS = "extensions"


# Returns: The settings run before the SQL, its extensions in ``install_dir``.
def settings(install_dir: Path) -> tuple[str, ...]:
    folder = str(Path(install_dir) / EXTENSIONS).replace("'", "''")
    return (f"SET extension_directories = ['{folder}'];",
            "SET autoinstall_known_extensions = false;",
            "SET autoload_known_extensions = true;",
            "SET allow_community_extensions = false;",
            "SET allow_unsigned_extensions = false;",
            "SET lock_configuration = true;")


# Its local web UI's port (its ui extension's ui_local_port default).
UI_PORT = 4213


class _Runner:
    # Its command line's own options before the rest: plain output, its agent mode off (a
    # DuckDB 2 option; MotherDuck's DuckDB 1.5.6 has no agent mode).
    FLAGS: tuple[str, ...] = ("-no-agent",)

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
        init = " ".join([*settings(ctx.install_dir)[:-1], "CALL start_ui_server();",
                         settings(ctx.install_dir)[-1]])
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

        return dataclasses.replace(plan, rw=(*plan.rw, homes.home(ctx.entry.id)))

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
        script.write_text("\n".join([*settings(ctx.install_dir), ".mode csv", f".output {ctx.outputs_dir / OUTPUT}",
                                     sql, ""]), encoding="utf-8")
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
        argv = ["/bin/sh", "-c", LINKED, "duckdb", str(folder), scanner.program(ctx),
                *self.FLAGS, "-batch", "-bail", "-f", str(script), database]
        ro = [folder] if not folder.is_relative_to(ctx.workspace) else []
        plan = scanner.plan(ctx, argv, self.environment(ctx), ro=ro, chdir=work)
        import dataclasses

        return dataclasses.replace(plan, rw=(*plan.rw, *kept))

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
