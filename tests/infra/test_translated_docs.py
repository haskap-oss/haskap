# tests/infra/test_translated_docs.py
# Purpose: Checks the README and the security page in each other language: every language the English page's language bar names has its translation, each translation's bar links the English and every other one, its links and #anchors resolve (by GitHub's heading anchors), and it has the English page's sections, level by level.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PAGES = (ROOT / "README.md", ROOT / "docs" / "security.md")


def _without_code(text: str) -> str:
    return re.sub(r"```.*?```", "", text, flags=re.DOTALL)


# Returns: [(level, text)] of the page's headings.
def _headings(text: str) -> list[tuple[int, str]]:
    return [(len(m.group(1)), m.group(2).strip())
            for m in re.finditer(r"^(#{1,6})\s+(.*)$", _without_code(text), re.MULTILINE)]


# Returns: GitHub's anchor for a heading: lower case, punctuation and symbols left out (letters,
#   their marks, digits, "-" and "_" kept), spaces as hyphens.
def _anchor(heading: str) -> str:
    h = re.sub(r"[`*]", "", heading).strip().lower()
    h = "".join(c for c in h if c in "-_ " or unicodedata.category(c)[0] not in "PSZC")
    return h.replace(" ", "-")


def _links(text: str) -> list[str]:
    found = re.findall(r"\]\(([^)\s]+)\)", text) + re.findall(r'href="([^"]+)"', text)
    return [x for x in found if not re.match(r"[a-z][a-z0-9+.-]*:", x)]


# Returns: The translations the English page's language bar names (their paths, as its links
#   reach them: the README's are in docs/, beside the security page's).
def _translations(page: Path) -> list[Path]:
    head = page.read_text(encoding="utf-8")[:3000]
    stem = page.stem
    links = re.findall(rf"(?:\(|href=\")((?:[\w./-]*/)?{re.escape(stem)}\.[A-Za-z-]+\.md)", head)
    return [(page.parent / link).resolve() for link in dict.fromkeys(links)]


# The translated READMEs are in docs/, not beside the English one in the repository's root.
def test_the_translated_readmes_are_in_docs():
    for t in _translations(ROOT / "README.md"):
        assert t.parent == ROOT / "docs", t
    assert not list(ROOT.glob("README.*.md"))


def _every_translation():
    return [(page, t) for page in PAGES for t in _translations(page)]


def test_the_english_pages_name_their_translations():
    for page in PAGES:
        assert len(_translations(page)) >= 8, page


@pytest.mark.parametrize("page,translated", _every_translation(),
                         ids=lambda x: x.relative_to(ROOT).as_posix())
def test_each_translation_links_its_languages_and_keeps_the_sections(page, translated):
    assert translated.is_file(), f"{translated} is named in {page.name}'s language bar"
    text = translated.read_text(encoding="utf-8")
    head = text[:4000]
    # Its bar links the English and every other translation.
    others = [p for p in _translations(page) if p != translated]
    for p in [page, *others]:
        assert p.name in head, f"{translated.name}'s language bar lacks {p.name}"
    # The English page's sections, level by level.
    assert [lvl for lvl, _h in _headings(text)] == \
        [lvl for lvl, _h in _headings(page.read_text(encoding="utf-8"))]
    # Every relative link reaches a file, and every #anchor a heading of its page.
    for link in _links(text):
        path, _, anchor = link.partition("#")
        target = (translated.parent / path).resolve() if path else translated
        assert target.exists(), f"{translated.name}: {link}"
        if anchor and target.suffix == ".md":
            anchors = {_anchor(h) for _l, h in _headings(target.read_text(encoding="utf-8"))}
            assert anchor.lower() in anchors, f"{translated.name}: {link}"
