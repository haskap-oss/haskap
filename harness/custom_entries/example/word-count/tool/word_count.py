# tool/word_count.py
# Purpose: Counts the words of the .txt and .md files under a folder, and writes report.md and
#   words.json into another.

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path


# Returns: The words of ``text`` in lower case, of at least ``shortest`` letters.
def words(text: str, shortest: int = 1) -> list[str]:
    return [w for w in re.findall(r"[^\W\d_]+", text.lower()) if len(w) >= shortest]


# Returns: {"files": {path: words}, "words": all of them, "most_used": [[word, times]]} of the
#   text files under ``where``.
def count(where: Path, shortest: int = 1) -> dict:
    files, used = {}, Counter()
    for path in sorted(Path(where).rglob("*")):
        if path.suffix.lower() in (".txt", ".md") and path.is_file() and not path.is_symlink():
            found = words(path.read_text(encoding="utf-8", errors="replace"), shortest)
            files[path.relative_to(where).as_posix()] = len(found)
            used.update(found)
    return {"files": files, "words": sum(files.values()),
            "most_used": [list(x) for x in used.most_common(20)]}


# Returns: ``found`` (count's answer) as a Markdown report.
def report(found: dict) -> str:
    rows = "\n".join(f"| {name} | {n} |" for name, n in found["files"].items())
    top = "\n".join(f"- {word}: {n}" for word, n in found["most_used"])
    return (f"# Word count\n\n{found['words']} words in {len(found['files'])} files.\n\n"
            f"| File | Words |\n| --- | ---: |\n{rows}\n\n## Most used\n\n{top}\n")


# Reads its options, counts, and writes both files.
def main() -> int:
    options = argparse.ArgumentParser(description="Counts the words of a folder's text files.")
    options.add_argument("folder", type=Path)
    options.add_argument("out", type=Path)
    options.add_argument("--shortest", type=int, default=1)
    given = options.parse_args()
    found = count(given.folder, given.shortest)
    (given.out / "report.md").write_text(report(found), encoding="utf-8")
    (given.out / "words.json").write_text(json.dumps(found, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
