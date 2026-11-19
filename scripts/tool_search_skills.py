# scripts/tool_search_skills.py
# Purpose: Makes data/tool_search/skills.json, what tool search reads of every listed entry's skills (name, description, file, the entry's pinned commit and licence area), from the pinned upstream sources fetched here.
# Used by: a person after an entry is added or its pin changes (with
#   scripts/tool_search_lines.py for the lines); tests/tool_search/test_tool_search.py.
#
#   .venv/bin/python scripts/tool_search_skills.py          # write the file
#   .venv/bin/python scripts/tool_search_skills.py --check  # exit 1 if it would change
#
# Catalog sources are fetched only when an entry is installed (scripts/upstream_restore.py
# fetches one at its pinned commit). An entry whose source is not here keeps what the file
# already says of it; when that was made for another commit than its pin, or it has nothing,
# the script names it and exits 1: fetch its source and run again.

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness.paths import harness_root
from harness.tool_search import library


# Writes (or checks) the skills file. Returns: 0 when it is complete and current, else 1.
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Make data/tool_search/skills.json from the "
                                             "pinned sources fetched here.")
    ap.add_argument("--check", action="store_true", help="only check; write nothing")
    args = ap.parse_args(argv)
    current = library.read_skills()
    doc, behind = library.generate(current=current)
    text = json.dumps(doc, indent=1, ensure_ascii=False) + "\n"
    path = harness_root() / library.SKILLS
    same = path.is_file() and path.read_text(encoding="utf-8") == text
    for entry_id in behind:
        print(f"{entry_id}: its source is not fetched here and the file has no skills for its "
              "pinned commit (scripts/upstream_restore.py fetches it)")
    if args.check:
        print("up to date" if same and not behind else f"{library.SKILLS} is not up to date")
        return 0 if same and not behind else 1
    if not same:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    n = sum(len(e["skills"]) for e in doc["entries"].values())
    print(f"{library.SKILLS}: {n} skills of {len(doc['entries'])} entries"
          + ("" if not same else " (unchanged)"))
    return 1 if behind else 0


if __name__ == "__main__":
    sys.exit(main())
