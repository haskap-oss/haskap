# adapters/duckdb_adapter/shim/haskap_duckdb_format.py
# Purpose: Runs DuckDB's own SQL formatter (-format-file, which reads one file and prints it laid
#   out) in the run's jail: over every .sql file of a folder, each written back when it changed, or
#   over one file written elsewhere (--out). Says what it did, a line a step, for the run's graph
#   (manifest signals). A file DuckDB does not format is left as it is and named; its status is 1.
# Used by: adapters/duckdb_adapter/runner.py (its format entry point). Standard library only.

import argparse
import subprocess
import sys
from pathlib import Path

SKIP = (".git", "node_modules")


# Returns: ``file`` as ``duckdb`` (its command line) lays it out, or None when it does not.
def laid_out(duckdb, file: Path):
    done = subprocess.run([*duckdb, "-format-file", str(file)], capture_output=True, check=False)
    if done.returncode != 0 or (not done.stdout.strip() and file.read_bytes().strip()):
        print(f"{file}: {done.stderr.decode('utf-8', 'replace').strip() or 'not formatted'}",
              file=sys.stderr)
        return None
    return done.stdout


# Runs it. Returns: 0 when every file was laid out.
def main(argv) -> int:
    cut = argv.index("--")
    p = argparse.ArgumentParser()
    p.add_argument("--out")
    p.add_argument("path")
    a = p.parse_args(argv[:cut])
    root, duckdb = Path(a.path), argv[cut + 1:]
    files = [root] if root.is_file() else sorted(
        f for f in root.rglob("*") if f.suffix.lower() == ".sql" and f.is_file()
        and not f.is_symlink() and not any(q in SKIP for q in f.relative_to(root).parts))
    if not files:
        print("there is nothing to lay out: no SQL in the task and no .sql file in the working copy",
              file=sys.stderr)
        return 2
    print(f"Haskap: SQL to lay out: {len(files)}", flush=True)
    failed = changed = 0
    for f in files:
        text = laid_out(duckdb, f)
        if text is None:
            failed += 1
        elif a.out:
            Path(a.out).write_bytes(text)
        elif text != f.read_bytes():
            f.write_bytes(text)
            changed += 1
    if failed < len(files):
        print(f"Haskap: DuckDB laid out {len(files) - failed}, {changed} changed", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
