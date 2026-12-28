#!/usr/bin/env python3
# adapters/duckdb_adapter/shim/duckdb.py
# Purpose: The settings every DuckDB of this entry starts with (its extensions only from its pinned
#   installation, none ever installed, no community or unsigned one), and the `duckdb` its agent
#   mode's host runs as a command: the pinned one (DUCKDB_PINNED: manifest pack.env), started with
#   those settings before the arguments it is given, and with the login of the person's quack account
#   when what it is given names quack. Nothing else of its command line is changed: with an
#   agent's variable set and no output mode named, DuckDB answers in its own agent mode.
# Used by: the duckdb entry's agent mode (manifest pack.adapter_tools), adapters/duckdb_adapter/
#   runner.py and, through it, adapters/motherduck_adapter/runner.py (settings, quack_secret),
#   tests/entries/test_duckdb_agent.py. Standard library only.

import os
import re
import subprocess
import sys
from pathlib import Path

# Where its pinned extensions are, in its installation (manifest install.extra).
EXTENSIONS = "extensions"
_NAME = re.compile(r"[A-Za-z0-9_.:\-\[\]]{1,255}")


# Returns: The settings run before the SQL, its extensions in ``install_dir``; the last locks them.
def settings(install_dir) -> tuple[str, ...]:
    folder = str(Path(install_dir) / EXTENSIONS).replace("'", "''")
    return (f"SET extension_directories = ['{folder}'];",
            "SET autoinstall_known_extensions = false;",
            "SET autoload_known_extensions = true;",
            "SET allow_community_extensions = false;",
            "SET allow_unsigned_extensions = false;",
            "SET lock_configuration = true;")


# Returns: The SQL that gives quack the token of the person's quack account ``env``, for its
#   server alone, so ATTACH 'quack:' reaches it; "" when none is connected.
# Errors: ValueError for a host or port that is not one.
def quack_secret(env) -> str:
    host = str(env.get("QUACK_HOST") or "").strip()
    port = str(env.get("QUACK_PORT") or "").strip() or "9494"
    if not host or not env.get("QUACK_TOKEN"):
        return ""
    for value, what in ((host, "server's host"), (port, "server's port")):
        if not _NAME.fullmatch(value):
            raise ValueError(f"the {what} of your account is not one: {value!r}")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return ("CREATE SECRET haskap_quack (TYPE quack, TOKEN getenv('QUACK_TOKEN'), "
            f"SCOPE 'quack:{host}:{port}');")


# Runs the pinned DuckDB with ``args`` after its settings (not locked: an agent's own SET, such as
# max_execution_time, is one of its agent mode's tips). Returns: Its exit status.
def main(args) -> int:
    program = Path(os.environ.get("DUCKDB_PINNED") or "/nonexistent")
    if os.name == "nt":
        program = program.with_suffix(".exe")
    if not program.is_file():
        print("duckdb: the pinned DuckDB is not in this run", file=sys.stderr)
        return 127
    first = [*settings(program.parent)[:-1]]
    if any("quack:" in a.lower() for a in args):
        try:
            first += [s for s in (quack_secret(os.environ),) if s]
        except ValueError as exc:
            print(f"duckdb: {exc}", file=sys.stderr)
            return 2
    argv = [str(program), "-cmd", " ".join(first), *args]
    if os.name == "nt":
        return subprocess.call(argv)
    os.execv(argv[0], argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
