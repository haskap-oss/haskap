# scripts/join_catalog.py
# Purpose: Puts a new adapter in the catalog. The adapter itself is one folder,
#   adapters/<id>_adapter/, and its pinned source's record; this writes everything else that names
#   it: its line in adapters/index.yaml, its row and the count in the guide and the README (in every
#   language), its third-party notice, its skills for tool search, its stars and its size. Then it says
#   what only a person can still do. Running it again changes nothing that is already there.
# Used by: a person adding an entry: `.venv/bin/python scripts/join_catalog.py <id>`
#   (docs/guides/entries.md, "How an entry is built"); tests/entries/test_join_catalog.py.
#
# The stars are read from the project's public repository page (scripts/entry_stars.py); nothing else
# uses the network. Its size is measured from its installation here, so install it first.

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml

GUIDE, NOTICES = "docs/guides/entries.md", "THIRD_PARTY_NOTICES.md"


# Returns: The ids listed in the index under ``root``.
def listed(root: Path) -> list[str]:
    return yaml.safe_load((root / "adapters/index.yaml").read_text(encoding="utf-8"))["entries"]


# Returns: The manifest of adapter ``entry_id`` under ``root``, as written.
def manifest(root: Path, entry_id: str) -> dict:
    path = root / "adapters" / f"{entry_id.replace('-', '_')}_adapter" / "manifest.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# Returns: Whether ``text`` changed: writes it to ``path`` when it differs.
def write(path: Path, text: str) -> bool:
    if path.read_text(encoding="utf-8") == text:
        return False
    path.write_text(text, encoding="utf-8")
    return True


# Lists the entry in the index, after the last one of its shelf and group (else at the end).
#   Returns: Whether it was added.
def index_line(root: Path, entry_id: str) -> bool:
    ids = listed(root)
    if entry_id in ids:
        return False
    m = manifest(root, entry_id)
    near = [i for i in ids for o in [manifest(root, i)]
            if (o.get("shelf"), o.get("group")) == (m.get("shelf"), m.get("group"))]
    path = root / "adapters/index.yaml"
    after = f"  - {(near or ids)[-1]}\n"
    text = path.read_text(encoding="utf-8")
    return write(path, text.replace(after, f"{after}  - {entry_id}\n", 1))


# Writes how many entries the catalog has wherever the README (in every language) and the guide say it.
#   Returns: The files changed.
def counts(root: Path) -> list[str]:
    n, guide = len(listed(root)), root / GUIDE
    said = re.search(r"lists the (\d+) catalog entries", guide.read_text(encoding="utf-8"))
    if said is None or int(said[1]) == n:
        return []
    out = []
    for path in [root / "README.md", *sorted((root / "docs/i18n").glob("*/README.md")), guide,
                 root / "docs/install/sizes.md"]:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        # In the guide only its own sentence; elsewhere the number stands for the catalog alone.
        new = text.replace(said[0], f"lists the {n} catalog entries") if path == guide else \
            re.sub(rf"(?<!\d){said[1]}(?!\d)", str(n), text)
        if write(path, new):
            out.append(str(path.relative_to(root)))
    return out


# Adds the entry's row to the guide's table. Returns: Whether it was added.
def guide_row(root: Path, entry_id: str) -> bool:
    path, m = root / GUIDE, manifest(root, entry_id)
    up = m["upstream"]
    lines = path.read_text(encoding="utf-8").split("\n")
    rows = [n for n, line in enumerate(lines) if line.startswith("| [")]
    start = f"| [{m['name']}]("
    if any(lines[n].startswith(start) for n in rows):
        return False
    from harness.entries import areas

    does = " ".join(str(m["summary"]).split()).rstrip(".")
    free = "Yes" if areas.is_free(up["licence"]) else "No"
    lines.insert(rows[-1] + 1, f"{start}{up['repo']}) {up.get('tag') or up['commit'][:8]} | {does} "
                               f"| {up['licence']} | {free} |")
    return write(path, "\n".join(lines))


# Adds the entry's third-party notice at the end of the catalog's. Returns: Whether it was added.
def notice(root: Path, entry_id: str) -> bool:
    path, up = root / NOTICES, manifest(root, entry_id)["upstream"]
    text = path.read_text(encoding="utf-8")
    if up["commit"][:8] in text and re.search(rf"(?<![\w-]){re.escape(entry_id)}(?![\w-])", text):
        return False
    slug = re.sub(r"^https?://[^/]+/|\.git$", "", up["repo"])
    line = (f"* {entry_id}{' ' + up['tag'] if up.get('tag') else ''} ({slug}, commit\n  {up['commit']}): "
            f"{up['licence']},\n  Copyright (c) {up.get('authors') or slug}.\n")
    at = text.index("## Project memory")
    return write(path, text[:at].rstrip("\n") + "\n" + line + "\n" + text[at:])


# Returns: What a person still has to do for the entry, one sentence each.
def left(entry_id: str) -> list[str]:
    from harness.entries import registry, signals
    from harness.tool_search import library
    from harness.ui import words

    m, out = registry.load_one(entry_id).manifest, []
    if m.graph is None:
        out.append("Draw its graph (graph: in its manifest).")
    for point, steps in signals.gaps(m).items():
        out.append(f"Say how these steps of {point} are seen (signals: in its manifest): "
                   f"{', '.join(steps)}.")
    if any(re.split(r"[:/]", s["id"])[0] == entry_id for s in library.stale()):
        out.append("Write when people ask for its skills: scripts/tool_search_lines.py lists them.")
    shown = {" ".join(str(t).split()) for t in (m.summary, m.outcome) if t}
    for point in (m.entry_points if m.graph else ()):
        shown |= {" ".join(s.label.split()) for row in m.graph.flow(point.id).rows for s in row.steps}
    new = shown - set(words.catalog_catalogue("de"))
    if new:
        out.append(f"{len(new)} of its texts have no translation yet (harness/ui/words/catalog); they "
                   "are shown in English until they do.")
    if not any(ROOT.glob(f"tests/**/*{entry_id.replace('-', '_')}*")):
        out.append("Add its own tests (tests/entries).")
    return out


# Puts the entry in the catalog and says what is left. Returns: 0, or 1 when a step failed.
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Put a new adapter in the catalog.")
    ap.add_argument("id", help="the entry's id, as in adapters/<id>_adapter/manifest.yaml")
    ap.add_argument("--no-stars", action="store_true", help="use no network: leave its stars unread")
    args = ap.parse_args(argv)
    import entry_sizes
    import entry_stars
    import install_sizes
    import tool_search_skills

    i, failed = args.id, []
    print(f"In the catalog's list: {'added' if index_line(ROOT, i) else 'already there'}")
    changed = [f for f, did in ((GUIDE, guide_row(ROOT, i)), (NOTICES, notice(ROOT, i))) if did]
    print("Written: " + (", ".join([*changed, *counts(ROOT)]) or "nothing new"))
    steps = [("its skills", tool_search_skills.main, []),
             ("its size", entry_sizes.main, ["--keep", "--ids", i])]
    if not args.no_stars:
        steps.append(("its stars", entry_stars.main, ["--ids", i]))
    for what, run, words in [*steps, ("the install sizes", install_sizes.main, [])]:
        try:
            if run(words):
                failed.append(what)
        except Exception as exc:  # noqa: BLE001 (said, and the other steps still run)
            failed.append(f"{what} ({exc})")
    if failed:
        print("\nNot done: " + "; ".join(failed) + ". Fix that and run this again.")
    todo = left(i)
    print("\nLeft for you:" if todo else "\nNothing is left.")
    for line in todo:
        print(f"  - {line}")
    print(f"\nCommit adapters/{i.replace('-', '_')}_adapter, its record (git add -f "
          f"catalog_upstream/{i}/.haskap-upstream.json) and the files above.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
