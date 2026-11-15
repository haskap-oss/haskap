# harness/checks/quotes.py
# Purpose: The quote check for reports: every quotation a report makes must appear in the
#   page or source it cites. Its comparison is the loop engine's (harness.loop.detectors:
#   a quote is found when its words, lower-cased with white space collapsed, are in the
#   source's), moved here so the catalog's host does not depend on the loop engine, with
#   the typography a copy changes (curly quotes, dashes, hyphenation at a line break) made
#   the same first.
# Used by: harness.host.graph (the check node, for an output of kind report),
#   harness.checks.review (reading a result's text), harness.loop.detectors (normalise),
#   tests/host/test_general_checks.py, tests/host/test_result_checks.py.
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
# too. Nothing here calls a model or the network.

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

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

_FENCE = re.compile(r"^\s*(```|~~~).*?^\s*\1\s*$", re.MULTILINE | re.DOTALL)
_SPAN = re.compile(r"`[^`\n]*`")
_FRONT = re.compile(r"\A---[ \t]*\n.*?\n---[ \t]*\n", re.DOTALL)
_QUOTED = re.compile(r"[\"“”]([^\"“”\n]{8,2000}?)[\"“”]")
_LINK = re.compile(r"\[([^\]\n]{0,300})\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_REF = re.compile(r"\[\^?(\d{1,4})\]")
_URL = re.compile(r"https?://[^\s)\]>\"']+")
_ELLIPSIS = re.compile(r"\s*(?:\.\s?\.\s?\.|…|\[\s*\.\.\.\s*\])\s*")


# Returns: Lower-cased text with white space runs collapsed, for comparing quotes and
#   assignments (the loop engine's harness.loop.detectors.normalise).
def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


# Returns: text as a quotation is compared with its source: Unicode compatibility forms,
#   curly quotes and apostrophes straight, dashes as "-", a word hyphenated across a line
#   joined, Markdown emphasis marks dropped, then normalise.
def comparable(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "")
    t = t.translate({0x2018: "'", 0x2019: "'", 0x201A: "'", 0x201B: "'", 0x2032: "'",
                     0x201C: '"', 0x201D: '"', 0x201E: '"', 0x2033: '"',
                     0x2010: "-", 0x2011: "-", 0x2012: "-", 0x2013: "-", 0x2014: "-",
                     0x2015: "-", 0x2212: "-", 0x00AD: None, 0x200B: None})
    t = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", t)
    t = re.sub(r"[*_]{1,3}(?=\S)|(?<=\S)[*_]{1,3}", "", t)
    return normalise(t)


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
    _flat: str = field(default="", repr=False)

    @property
    def flat(self) -> str:
        if not self._flat and self.text:
            self._flat = comparable(self.text)
        return self._flat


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


# One quotation of a report: its words, where it ends, and (for a block quote) its own
# attribution line, where its citation is looked for first.
@dataclass
class Quote:
    text: str
    end: int
    attribution: str = ""


# Returns: The report's text with its front matter (a leading "---" block of metadata, as
#   GPT Researcher writes its query), code blocks and code spans blanked (the same length,
#   so positions hold).
def _without_code(report: str) -> str:
    def blank(m: re.Match) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))

    return _SPAN.sub(blank, _FENCE.sub(blank, _FRONT.sub(blank, report)))


# Returns: The quotations of a report (the text without code: _without_code), in order:
#   double-quoted words of at least MIN_WORDS words, and each Markdown block quote.
def quotations(text: str) -> list[Quote]:
    out: list[Quote] = []
    for m in _QUOTED.finditer(text):
        words = m.group(1).strip()
        if len(words.split()) >= MIN_WORDS:
            out.append(Quote(words, m.end()))
    block: list[str] = []
    pos = 0
    for line in [*text.splitlines(keepends=True), ""]:
        s = line.strip()
        if s.startswith(">"):
            block.append(s.lstrip(">").strip())
            pos += len(line)
            continue
        if block:
            q = _block_quote(block, pos)
            if q is not None and not any(o.text == q.text for o in out):
                out.append(q)
            block = []
        pos += len(line)
    out.sort(key=lambda q: q.end)
    return out[:MAX_QUOTES]


# Returns: The quotation a Markdown block quote's lines make (ending at end), its last line
#   taken as its attribution when it starts with a dash ("— Source [1]"); None when it is
#   shorter than MIN_WORDS words.
def _block_quote(lines: list[str], end: int) -> Quote | None:
    lines = [ln for ln in lines if ln]
    attribution = ""
    if lines and re.match(r"^(?:[-—–~]{1,2})\s*\S", lines[-1]):
        attribution = lines.pop()
    words = " ".join(lines).strip()
    m = _QUOTED.fullmatch(words)
    if m:
        words = m.group(1).strip()
    if len(words.split()) < MIN_WORDS:
        return None
    return Quote(words, end, attribution)


# Returns: The report's list of references: {number: its line}, from lines that start with
#   "[n]", "[^n]:" or "n." (after any list mark).
def references(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"^\s*(?:[-*]\s+)?(?:\[\^?(\d{1,4})\]:?|(\d{1,4})[.)])\s+(.+)$", line)
        if m:
            out.setdefault(m.group(1) or m.group(2), m.group(3).strip())
    return out


# Returns: The report's own names for its sources: {key: file name}, from lines of the form
#   "- key: file" whose file is one of names (PaperQA lists its documents so).
def aliases(text: str, names: set[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"^\s*[-*]\s+([^:\n]{1,200}):\s+(\S.{0,400})$", line)
        if m and m.group(2).strip() in names:
            out[m.group(1).strip()] = m.group(2).strip()
    return out


# Returns: The source a citation names, as a key of sources (by relative path or by file
#   name), "web:<url>" for a web page, or "" when it names none of them.
def _resolve(target: str, sources: dict[str, Source], alias: dict[str, str]) -> str:
    t = target.strip().strip("<>")
    if not t:
        return ""
    by_name = {Path(k).name: k for k in sources}
    t = t.removeprefix("file://")
    if _URL.fullmatch(t):
        return f"web:{t}"
    t = t.split("#", 1)[0]
    for cand in (t, t.lstrip("./"), Path(t).name, alias.get(t, "")):
        if cand in sources:
            return cand
        if cand in by_name:
            return by_name[cand]
    return ""


# Returns: The source a quotation cites: the first citation within CITE_WINDOW characters
#   after it in its paragraph, resolved (_resolve); "web:<url>" for a web page; "?<words>"
#   when it cites something that is none of the sources; "" when it cites nothing.
def _cited(text: str, q: Quote, sources: dict[str, Source], refs: dict[str, str],
           alias: dict[str, str]) -> str:
    after = text[q.end:q.end + CITE_WINDOW].split("\n\n", 1)[0]
    if q.attribution:
        after = q.attribution + "\n" + after
    hits: list[tuple[int, str]] = []
    for m in _LINK.finditer(after):
        hits.append((m.start(), _resolve(m.group(2), sources, alias) or f"?{m.group(2)}"))
    for m in _REF.finditer(after):
        line = refs.get(m.group(1), "")
        url = _URL.search(line)
        found = _resolve(url.group(0), sources, alias) if url else ""
        if not found:
            found = _named(line, sources, alias)
        hits.append((m.start(), found or f"?[{m.group(1)}] {line[:200]}".rstrip()))
    named = _named(after, sources, alias, first=True)
    if named:
        hits.append(named)
    if not hits:
        return ""
    return min(hits, key=lambda h: h[0])[1]


# Returns: A source (by its key) that text names by file name, path or the report's own key
#   for it; with first, (where in text, key) of the earliest, or None. "" / None for none.
def _named(text: str, sources: dict[str, Source], alias: dict[str, str], first: bool = False):
    best: tuple[int, str] | None = None
    names = {**{k: k for k in sources}, **{Path(k).name: k for k in sources},
             **{a: _resolve(f, sources, {}) for a, f in alias.items()}}
    for name, key in names.items():
        if not name or not key:
            continue
        i = text.find(name)
        if i >= 0 and (best is None or i < best[0]):
            best = (i, key)
    if first:
        return best
    return best[1] if best else ""


# Returns: Whether quotation q is in flat (a source's comparable text): each of its parts
#   (split at an ellipsis) in order.
def found_in(q: str, flat: str) -> bool:
    parts = [comparable(p).strip(" \"'") for p in _ELLIPSIS.split(q)]
    parts = [p for p in parts if p]
    if not parts:
        return False
    at = 0
    for p in parts:
        i = flat.find(p, at)
        if i < 0:
            return False
        at = i + len(p)
    return True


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
    text = _without_code(report or "")
    if task.strip():
        sources = {**sources, TASK: Source(name=TASK, path="", text=task)}
    refs = references(text)
    alias = aliases(text, {Path(k).name for k in sources} | set(sources))
    found: list[dict] = []
    missing: list[dict] = []
    qs = quotations(text)
    for q in qs:
        cites = _cited(text, q, sources, refs, alias)
        shown = q.text if len(q.text) <= 300 else q.text[:297] + "..."
        if cites.startswith("web:"):
            page = _page(cites[4:], pages or {})
            if page is None:
                missing.append({"quote": shown, "source": cites[4:],
                                "why": "it cites a web page this run did not fetch, and this "
                                       "check fetches none"})
                continue
            if not page.text:
                page.text = source_text(Path(page.path))
            if found_in(q.text, page.flat):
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
            if found_in(q.text, src.flat):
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
            if src.text and found_in(q.text, src.flat):
                hit = key
                break
        if not hit:
            # Cited by no link (or by author and year only): the pages the run fetched are
            # sources it worked from too.
            for url, page in (pages or {}).items():
                if not page.text:
                    page.text = source_text(Path(page.path))
                if page.text and found_in(q.text, page.flat):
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
