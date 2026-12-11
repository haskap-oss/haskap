# tests/infra/test_translated_docs.py
# Purpose: Checks the README, the security page and Contributing in each other language (docs/i18n/<code>/): every language the English page's language bar names has its translation, each translation's bar links the English and every other one, its links and #anchors resolve (by GitHub's heading anchors), and it has the English page's sections, level by level.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PAGES = (ROOT / "README.md", ROOT / "docs" / "reference" / "security.md",
         ROOT / ".github" / "CONTRIBUTING.md")
# Each language's translations: docs/i18n/<code>/ holds its README.md, security.md and
# CONTRIBUTING.md.
I18N = ROOT / "docs" / "i18n"
# The repository's files on GitHub, as a full address.
BLOB = "https://github.com/haskap-oss/haskap/blob/main/"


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
#   reach them: docs/i18n/<code>/<the page's own name>).
def _translations(page: Path) -> list[Path]:
    head = page.read_text(encoding="utf-8")[:3000]
    out = []
    for link in _bar_links(head):
        t = (page.parent / link).resolve() if not link.startswith("/") else ROOT / link[1:]
        if t.parent.parent == I18N and t.name == page.name and t not in out:
            out.append(t)
    return out


# Returns: The paths a page's language bar (its first lines) links to.
def _bar(path: Path) -> set[Path]:
    head = path.read_text(encoding="utf-8")[:4000]
    return {(path.parent / x).resolve() if not x.startswith("/") else ROOT / x[1:]
            for x in _bar_links(head)}


# Returns: The .md links in a page's first lines: relative ones as written, and the repository's
#   own full GitHub addresses (BLOB, as the English Contributing guide links its translations:
#   GitHub's Contributing tab drops the branch from a relative link) as "/<path from the root>".
def _bar_links(head: str) -> list[str]:
    return [("/" + x[len(BLOB):]) if x.startswith(BLOB) else x
            for x in re.findall(r"(?:\(|href=\")((?:" + re.escape(BLOB) + r")?[\w./-]+\.md)", head)]


# Each language's translations are in a folder of its own, docs/i18n/<code>/, and none is left
# beside the English pages.
def test_the_translations_are_in_a_folder_per_language():
    for page in PAGES:
        for t in _translations(page):
            assert t.parent.parent == I18N, t
    assert not list(ROOT.glob("README.*.md")) and not list((ROOT / "docs").rglob("*.*.md"))
    assert sorted(p.name for p in I18N.iterdir()) == sorted(
        t.parent.name for t in _translations(ROOT / "README.md"))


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
    # Its bar links the English and every other translation.
    others = [p for p in _translations(page) if p != translated]
    bar = _bar(translated)
    for p in [page, *others]:
        assert p in bar, f"{translated}'s language bar lacks {p}"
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
