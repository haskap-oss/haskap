# adapters/duckdb_adapter/runner.py
# Purpose: How Haskap starts DuckDB (its project's own pinned release build, unmodified) and
#   reads how it ended. The person's SQL (the task) runs in an in-memory database, in the
#   folder of their data (the data input, else the working copy, read-only), after settings
#   that keep it offline and fixed: its extensions only from its pinned installation's
#   extensions/ folder (read-only; a known one loaded when a query needs it, or by LOAD),
#   nothing ever installed, no community extension, the configuration then locked so the SQL
#   cannot change it. Its last statement's rows are written as result.csv; its agent mode is
#   off (plain output).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from adapters._shared import scanner
from harness.entries.contract import Outcome

OUTPUT = "result.csv"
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


class _Runner:

    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("DuckDB needs the SQL to run (the task)")
        sql = Path(task).read_text(encoding="utf-8").strip()
        if not sql:
            raise ValueError("the task holds no SQL")
        data = ctx.inputs.get("data")
        folder = Path(data) if data is not None else ctx.workspace
        if folder.is_file():
            folder = folder.parent
        script = ctx.scratch / "query.sql"
        script.write_text("\n".join([*settings(ctx.install_dir), ".mode csv", f".output {ctx.outputs_dir / OUTPUT}",
                                     sql, ""]), encoding="utf-8")
        argv = [scanner.program(ctx), "-no-agent", "-batch", "-bail", "-f", str(script),
                ":memory:"]
        ro = [folder] if not folder.is_relative_to(ctx.workspace) else []
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=ro, chdir=folder)

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"DuckDB exited with status {returncode}.")
        rows = max(0, len((ctx.outputs_dir / OUTPUT).read_text(
            encoding="utf-8", errors="replace").splitlines()) - 1)
        return Outcome(status="completed", outputs=outputs,
                       detail=f"DuckDB ran the query: {rows} rows.")


RUNNER = _Runner()
