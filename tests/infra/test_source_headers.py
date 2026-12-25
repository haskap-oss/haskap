# tests/infra/test_source_headers.py
# Purpose: Checks that every maintained source file opens with the three-line header: its
#   own repository-relative path, a "Purpose:" line and a "Used by:" line (the source
#   annotations standard).
# Used by: pytest (scripts/run_tests.py collects it).
# The path line must name the file itself, so a moved or copied file cannot keep a header
#   that points elsewhere. The checked files are setup.sh, harness/ui/index.html, and
#   every .py and .js under harness/ and .py and .sh under scripts/, except scripts/trial/template/ and third-party files copied unchanged
#   into a folder that pins them (a PINS.json beside them, such as the UI's three.js).

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# Seed content pushed into a disposable repository: its header would name a
# Haskap path inside another project.
NOT_HASKAP = ("scripts/trial/template/", "dev/tools/trial/template/",
              # (A custom entry of its own: its files name their place in the entry's folder.)
              "harness/custom_entries/example/")

COMMENT = {".py": "#", ".sh": "#", ".js": "//", "": "#"}


# Returns: the maintained source paths checked here, sorted, without __pycache__ and the
#   scripts/trial/template/ seed content.
def _sources() -> list[Path]:
    out = [ROOT / "setup.sh", ROOT / "harness" / "ui" / "index.html"]
    for top, pattern in (("harness", "*.py"), ("harness", "*.js"), ("scripts", "*.py"),
                         ("scripts", "*.sh"), ("dev", "*.py"), ("dev", "*.sh")):
        out += [p for p in (ROOT / top).rglob(pattern) if "__pycache__" not in p.parts]
    rel = sorted({p.relative_to(ROOT).as_posix() for p in out})
    return [ROOT / r for r in rel if not r.startswith(NOT_HASKAP) and not _pinned_copy(ROOT / r)]


# Whether path is a third-party file copied unchanged into a folder that pins its bytes
# (a PINS.json in that folder or one above it, under the checkout): not Haskap's to annotate.
def _pinned_copy(path: Path) -> bool:
    return any((d / "PINS.json").is_file() for d in path.parents if d != ROOT and ROOT in d.parents)


# Returns: the header entries of path: the leading comment lines with their comment mark
#   removed, after a #! line; a line indented three spaces after the mark is joined to the
#   entry before it. For HTML, the text of the first comment after the doctype.
# Errors: Raises AssertionError when an HTML file does not start with <!doctype html>.
def _header(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if path.suffix == ".html":
        # After the doctype: a comment before it can change how a browser
        # reads the page.
        assert lines[0].lower() == "<!doctype html>", path
        head = []
        for ln in lines[1:]:
            text = ln.replace("<!--", "").replace("-->", "")
            if text.strip():
                head.append(text.strip())
            if "-->" in ln:
                break
        return head
    if lines and lines[0].startswith("#!"):
        lines = lines[1:]
    mark = COMMENT[path.suffix]
    head: list[str] = []
    for ln in lines:
        if not ln.startswith(mark):
            break
        text = ln[len(mark):]
        if text.startswith("   ") and head:
            # A long line continues indented under its label.
            head[-1] += " " + text.strip()
        else:
            head.append(text.strip())
    return head


# Checks that each source's header starts with its own path, then a non-empty "Purpose:"
#   entry and a non-empty "Used by:" entry.
@pytest.mark.parametrize("path", _sources(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_a_source_file_names_itself_its_purpose_and_its_users(path):
    head = _header(path)
    rel = path.relative_to(ROOT).as_posix()
    assert head[:1] == [rel], f"{rel}: the first header line must be its own path, got {head[:1]}"
    assert len(head) >= 3 and head[1].startswith("Purpose: ") and len(head[1]) > len("Purpose: "), \
        f"{rel}: second header line must be 'Purpose: ...'"
    assert head[2].startswith("Used by: ") and len(head[2]) > len("Used by: "), \
        f"{rel}: third header line must be 'Used by: ...'"


# Checks that the source list includes known maintained files and excludes the trial
#   template.
def test_the_sources_listed_are_the_maintained_ones():
    names = {p.relative_to(ROOT).as_posix() for p in _sources()}
    assert {"setup.sh", "harness/cli.py", "harness/ui/index.html",
            "harness/ui/page/graph.js", "scripts/run_tests.py"} <= names
    assert not any(re.match(r"scripts/trial/template/", n) for n in names)
