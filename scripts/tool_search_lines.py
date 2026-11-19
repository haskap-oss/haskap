# scripts/tool_search_lines.py
# Purpose: Lists the skills of Haskap's tool library whose "People ask for this when..." lines need writing: no lines, or written for an earlier pinned version of their entry.
# Used by: a person or a model updating data/tool_search/expansions.json after an entry's pin
#   changes or an entry is added; tests/tool_search/test_tool_search.py (the checkout has none).
#
#   .venv/bin/python scripts/tool_search_lines.py          # one line per skill to (re)write
#   .venv/bin/python scripts/tool_search_lines.py --json   # the same as JSON, with each SKILL.md
#   .venv/bin/python scripts/tool_search_lines.py --check  # also checks every skill's lines
#
# The lines are written by hand or by a model reading the SKILL.md (its name, description and
# body), three to five per skill, each starting "People ask for this when", saying in a
# person's words the situations the skill is for; then "pinned" is set to the entry's current
# upstream commit (harness.tool_search.library). Nothing here writes them, and Haskap never
# writes them at run time. Exit status 1 when any skill needs lines (or, with --check, any
# skill's lines are malformed).

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness.tool_search import library


# Prints the skills that need lines. Returns: 0 when none do, else 1.
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="List the tool library's skills whose lines need "
                                             "writing.")
    ap.add_argument("--json", action="store_true", help="print JSON")
    ap.add_argument("--check", action="store_true", help="also check every skill's lines")
    args = ap.parse_args(argv)
    todo = library.stale()
    if args.check:
        written = library.read_lines().get("skills") or {}
        for sid, got in sorted(written.items()):
            why = library.line_problem((got or {}).get("lines"))
            if why:
                todo.append({"id": sid, "path": "", "why": why})
    if args.json:
        print(json.dumps(todo, indent=1))
    else:
        for row in todo:
            print(f"{row['id']}: {row['why']}" + (f" ({row['path']})" if row["path"] else ""))
        print(f"{len(todo)} skill(s) need lines written in {library.LINES}" if todo
              else f"Every skill has lines for its entry's pinned version ({library.LINES}).")
    return 1 if todo else 0


if __name__ == "__main__":
    sys.exit(main())
