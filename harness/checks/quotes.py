# harness/checks/quotes.py
# Purpose: The quote check for reports: every quotation a report makes must appear in the
#   page or source it cites. A quote is found when its words, lower-cased with white space
#   collapsed, are in the source's, with
#   the typography a copy changes (curly quotes, dashes, hyphenation at a line break) made
#   the same first.
# Used by: harness.checks.review, harness.host.graph; tests.
#
# What counts as a quotation: words inside double quotation marks (straight or curly) of at
# least MIN_WORDS words, and a Markdown block quote; text in code spans and code blocks is
# not one. An ellipsis inside a quotation splits it into parts, each of which must be found,
# in order. The source a quotation cites is the first citation after it in its paragraph
# (CITE_WINDOW characters at most): a Markdown link, a numbered or footnote reference ([2],
# [^2]) read through the report's list of references, or the name of one of the sources the
# report was given (a file name, or a key a "- key: file" line of the report maps to a
# file, as PaperQA lists its documents). A quotation that cites nothing must be found in
# one of the sources. The sources are the documents the entry worked from (the files of its
# working folder). A web page is never fetched for this check: a quotation citing one is
# looked for in that page as the run itself fetched and saved it before the report was
# written (pages: harness.entries.search_service.pages_for_check), and fails, saying so,
# when the run did not fetch it; a quotation that cites nothing may be found in those pages
# too. Nothing here calls a model or the network. The report is read and compared in Rust:
# harness/platform/shared/native/src/checks/quotes.rs.

from __future__ import annotations

import html
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from harness.platform import native

# The fewest words a quotation has (shorter quoted words are names, titles or terms).
MIN_WORDS = 4
# How far after a quotation its citation may be, in its paragraph.
CITE_WINDOW = 400
# The sources read: how many files, how large each, how many pages of a PDF.
MAX_SOURCES = 500
MAX_SOURCE_BYTES = 30 * 1024 * 1024
MAX_PDF_PAGES = 300
TEXT_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".rst", ".csv", ".tsv", ".json",
                           ".yaml", ".yml", ".tex", ".bib", ".xml"})
HTML_SUFFIXES = frozenset({".html", ".htm", ".xhtml"})
# The most quotations one report is checked for.
MAX_QUOTES = 400
# The name the task is found under, as a source.
TASK = "(the task)"

_RULES = native.part("quotes")

# Returns: text as a quotation is compared with its source: Unicode compatibility forms,
#   curly quotes and apostrophes straight, dashes as "-", a word hyphenated across a line
#   joined, Markdown emphasis marks dropped, lower-cased with white space runs collapsed.
comparable = _RULES.comparable


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


# Returns: The text of the file at path as a reader sees it: a text file as it is, an HTML
#   page's text, a PDF's text (its first MAX_PDF_PAGES pages); "" for any other file, a
#   link, or one larger than MAX_SOURCE_BYTES or unreadable.
def source_text(path: Path) -> str:
    p = Path(path)
    try:
        if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_SOURCE_BYTES:
            return ""
        suffix = p.suffix.lower()
        if suffix in TEXT_SUFFIXES:
            return p.read_text(encoding="utf-8", errors="replace")
        if suffix in HTML_SUFFIXES:
            reader = _Text()
            reader.feed(p.read_text(encoding="utf-8", errors="replace"))
            return html.unescape("".join(reader.parts))
        if suffix == ".pdf":
            return _pdf_text(p)
    except OSError:
        return ""
    return ""


def _pdf_text(path: Path) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return "\n".join((page.extract_text() or "") for page in reader.pages[:MAX_PDF_PAGES])
    except Exception:  # noqa: BLE001 - an unreadable PDF has no text to find a quote in
        return ""


# One source a report was given: its name as a report may cite it, and its text.
@dataclass
class Source:
    name: str
    path: str
    text: str = ""
    _flat: Any = field(default=None, repr=False)

    # Returns: Whether quotation q is in its text (found_in).
    def has(self, q: str) -> bool:
        if self._flat is None and self.text:
            self._flat = _RULES.Flat(self.text)
        return self._flat is not None and self._flat.has(q)


# Returns: The sources under folder (its files a reader reads, not following links, at most
#   MAX_SOURCES, leaving out skip: the report's own files), by their path relative to it.
def sources_in(folder: Path, skip: set[Path] = frozenset()) -> dict[str, Source]:
    out: dict[str, Source] = {}
    root = Path(folder)
    if not root.is_dir():
        return out
    readable = TEXT_SUFFIXES | HTML_SUFFIXES | {".pdf"}
    for p in sorted(root.rglob("*")):
        if len(out) >= MAX_SOURCES:
            break
        if ".git" in p.relative_to(root).parts or p.suffix.lower() not in readable:
            continue
        if p.is_symlink() or not p.is_file() or p.resolve() in skip:
            continue
        rel = p.relative_to(root).as_posix()
        out[rel] = Source(name=rel, path=str(p))
    return out


# Returns: Whether quotation q is in flat (a source's comparable text): each of its parts
#   (split at an ellipsis) in order.
def found_in(q: str, flat: str) -> bool:
    return _RULES.found_in(q, flat)


# Returns: The page of pages (by URL, as pages_of gives them) a citation of url names: the
#   URL itself, without its fragment, or with or without a trailing slash; None for none.
def _page(url: str, pages: dict[str, Source]) -> Source | None:
    u = url.split("#", 1)[0]
    for cand in (url, u, u.rstrip("/"), u + "/"):
        if cand in pages:
            return pages[cand]
    return None


# Returns: The pages a run fetched and saved, as sources by URL ({url: (saved file, title)}
#   from harness.entries.search_service.pages_for_check), for check's pages.
def pages_of(fetched: dict) -> dict[str, Source]:
    return {u: Source(name=u, path=str(f)) for u, (f, _title) in (fetched or {}).items()}


# Checks every quotation of a report against the source it cites.
# Inputs: report, the report's Markdown; sources, the documents it was given
#   (sources_in); task, the task it was given (a quotation of it is found there, as a
#   report may quote its question); pages, the web pages the run fetched and saved before
#   the report was written, by URL (pages_of): a quotation citing a web page is looked for
#   there, and only there, and one citing no source there as well as in the sources.
# Returns: {"passed", "quotes" (how many), "found": [{"quote", "source"}], "missing":
#   [{"quote", "source" (what it cites, as the report names it, or "(none named)"),
#   "why"}]}; passed when every quotation was found where it cites.
def check(report: str, sources: dict[str, Source], task: str = "",
          pages: dict[str, Source] | None = None) -> dict:
    if task.strip():
        sources = {**sources, TASK: Source(name=TASK, path="", text=task)}
    found: list[dict] = []
    missing: list[dict] = []
    # What each quotation cites: a key of sources, "web:<url>", "?<words>" for what is none of
    # the sources, "" for nothing.
    qs = _RULES.cited(report or "", list(sources), MIN_WORDS, MAX_QUOTES, CITE_WINDOW)
    for q, cites in qs:
        shown = q if len(q) <= 300 else q[:297] + "..."
        if cites.startswith("web:"):
            page = _page(cites[4:], pages or {})
            if page is None:
                missing.append({"quote": shown, "source": cites[4:],
                                "why": "it cites a web page this run did not fetch, and this "
                                       "check fetches none"})
                continue
            if not page.text:
                page.text = source_text(Path(page.path))
            if page.has(q):
                found.append({"quote": shown, "source": cites[4:]})
            else:
                missing.append({"quote": shown, "source": cites[4:],
                                "why": ("the page this run fetched has no text that can be "
                                        "read" if not page.text.strip()
                                        else "not found in the page this run fetched")})
            continue
        if cites.startswith("?"):
            missing.append({"quote": shown, "source": cites[1:],
                            "why": "it cites a source the report was not given"})
            continue
        if cites:
            src = sources[cites]
            if not src.text:
                src.text = source_text(Path(src.path))
            if src.has(q):
                found.append({"quote": shown, "source": cites})
            else:
                missing.append({"quote": shown, "source": cites,
                                "why": ("its source has no text that can be read"
                                        if not src.text.strip() else "not found in it")})
            continue
        hit = ""
        for key, src in sources.items():
            if not src.text:
                src.text = source_text(Path(src.path))
            if src.text and src.has(q):
                hit = key
                break
        if not hit:
            # Cited by no link (or by author and year only): the pages the run fetched are
            # sources it worked from too.
            for url, page in (pages or {}).items():
                if not page.text:
                    page.text = source_text(Path(page.path))
                if page.text and page.has(q):
                    hit = url
                    break
        if hit:
            found.append({"quote": shown, "source": hit})
        else:
            missing.append({"quote": shown, "source": "(none named)",
                            "why": "it cites no source and is in none of the sources given"
                                   + (" or the pages this run fetched" if pages else "")})
    return {"passed": not missing, "quotes": len(qs), "found": found, "missing": missing}


# Returns: Each missing quotation in words: "<quote>" (cited: <source>): <why>.
def words(result: dict) -> list[str]:
    return [f"\"{m['quote']}\" (cited: {m['source']}): {m['why']}"
            for m in result.get("missing") or ()]
