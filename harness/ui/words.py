# harness/ui/words.py
# Purpose: The page's own words in another language: each language's catalogue (harness/ui/words/<code>.json, {English: translation}) put into the page as it is served, with the page's lang and dir, so T('English {name}', {name}) in the page's script shows the translation.
# Used by: harness.ui.server (page_bytes, the page's language for a request), harness.runtime
#   .language (whether a language's page is translated), tests/ui/test_page_words.py.
#
# A catalogue's key is the English exactly as the page's script writes it inside T(...) (its
# {placeholders} and any tags kept); its value is the translation, with the same placeholders
# and tags. A key with no translation, or a language with no catalogue, shows the English. The
# English is never a catalogue: the page as written is English.

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORDS = HERE / "words"
# The page's script: index.html and its parts.
SOURCES = (HERE / "index.html", HERE / "page")
# The languages written right to left: a page translated into one of them runs right to left.
RTL = frozenset({"ar", "he", "fa", "ur"})

_CACHE: dict[str, tuple[float, dict[str, str]]] = {}
_LOCK = threading.Lock()


# Returns: The catalogue of code ({} for English, an unknown code, or one with no file or a file
#   that is not a JSON object of strings), read again when its file changes.
def catalogue(code: str) -> dict[str, str]:
    if not code or code == "en" or not re.fullmatch(r"[A-Za-z0-9-]+", code):
        return {}
    path = WORDS / f"{code}.json"
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return {}
    with _LOCK:
        hit = _CACHE.get(code)
        if hit is not None and hit[0] == stamp:
            return hit[1]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    got = {str(k): v for k, v in raw.items() if isinstance(v, str) and v} \
        if isinstance(raw, dict) else {}
    with _LOCK:
        _CACHE[code] = (stamp, got)
    return got


# Returns: The languages whose page is translated (a catalogue with words), by code.
def translated() -> list[str]:
    if not WORDS.is_dir():
        return []
    return sorted(p.stem for p in WORDS.glob("*.json") if catalogue(p.stem))


# Returns: html (the page's bytes) for language code: its <html> element's lang (and dir="rtl" for
#   a language written right to left) and, before its first script, the catalogue as
#   window.HASKAP_WORDS. English, or a language with no catalogue, is the page as it is.
def localise(html: bytes, code: str) -> bytes:
    words = catalogue(code)
    if not words:
        return html
    tag = b'<html lang="en">'
    attrs = f'<html lang="{code}"' + (' dir="rtl"' if code in RTL else "") + ">"
    html = re.sub(re.escape(tag), attrs.encode(), html, count=1)
    # (Inside a script, "</" would end it: written "<\/", which JSON reads the same.)
    data = re.sub(r"</", r"<\\/", json.dumps(words, ensure_ascii=False, separators=(",", ":")))
    script = f"<script>window.HASKAP_WORDS = {data};</script>\n".encode()
    at = html.find(b"<script>")
    return html[:at] + script + html[at:] if at >= 0 else html + script


# A call of T( (not a method, not part of a longer name).
_CALL = re.compile(r"(?<![\w$.])T\(\s*")
_ESCAPE = re.compile(r"\\(u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)", re.DOTALL)
_SIMPLE = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


def _unescape(body: str) -> str:
    def one(m: re.Match) -> str:
        e = m.group(1)
        if e.startswith("u{"):
            return chr(int(e[2:-1], 16))
        if e[0] in "ux" and len(e) > 1:
            return chr(int(e[1:], 16))
        if e == "\n":
            return ""                     # (a line continuation)
        return _SIMPLE.get(e, e)
    return _ESCAPE.sub(one, body)


# Returns: (the string literal at text[i:] as the script reads it, the index after it), or None
#   when there is no plain literal there (a template literal with ${...} is not one).
def _literal(text: str, i: int):
    q = text[i:i + 1]
    if q not in ("'", '"', "`"):
        return None
    j = i + 1
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if q == "`" and text.startswith("${", j):
            return None
        if c == q:
            return _unescape(text[i + 1:j]), j + 1
        if c == "\n" and q != "`":
            return None
        j += 1
    return None


# Returns: (keys, problems): every English text the page's script gives T(...) (in the order
#   first written), and where a T( is not given a plain string literal ("file:line").
def page_keys(sources=SOURCES) -> tuple[list[str], list[str]]:
    files = []
    for s in sources:
        s = Path(s)
        files += sorted(s.glob("*.js")) if s.is_dir() else [s]
    keys: dict[str, None] = {}
    problems = []
    for f in files:
        text = f.read_text(encoding="utf-8")
        for m in _CALL.finditer(text):
            # (T's own definition, "function T(text, vars)", is no call; nor is a comment's.)
            if text[max(0, m.start() - 9):m.start()] == "function ":
                continue
            line = text[text.rfind("\n", 0, m.start()) + 1:m.start()].lstrip()
            if line.startswith(("//", "*", "/*", "<!--")) or " // " in line:
                continue
            got = _literal(text, m.end())
            if got is None:
                problems.append(f"{f.name}:{text.count(chr(10), 0, m.start()) + 1}")
                continue
            keys.setdefault(got[0], None)
        if f.suffix == ".html":
            for key in markup_keys(text):
                keys.setdefault(key, None)
    return list(keys), problems


# Returns: The keys of a page's markup (outside its scripts): the text of each element marked
#   data-t, and each attribute its data-t-attr names (as index.html's translateMarkup reads them).
def markup_keys(html: str) -> list[str]:
    from html.parser import HTMLParser

    found: list[str] = []

    class Reader(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.open: list[list] = []

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            for name in (a.get("data-t-attr") or "").split():
                if a.get(name):
                    found.append(str(a[name]))
            # (Each open element: whether it is marked, its text, whether it has children.)
            for o in self.open:
                o[2] = True
            if tag not in ("br", "img", "input", "meta", "link", "hr", "source", "wbr"):
                self.open.append(["data-t" in a, "", False, tag])

        def handle_endtag(self, tag):
            while self.open:
                marked, text, children, name = self.open.pop()
                if marked and not children and text.strip():
                    found.append(text.strip())
                if name == tag:
                    break

        def handle_data(self, data):
            if self.open:
                self.open[-1][1] += data

    outside = re.sub(r"<script>.*?</script>", "", html, flags=re.DOTALL)
    Reader().feed(outside)
    return found


# Returns: The {placeholders} of a text, as a sorted list (each counted). A key's closing hint for
#   its translators ("{#weight}": index.html T) is none.
def placeholders(text: str) -> list[str]:
    return sorted(re.findall(r"\{(\w+)\}", text))


# Returns: The English a key shows: itself without its closing hint ("Medium{#weight}" ->
#   "Medium").
def shown(key: str) -> str:
    return re.sub(r"\{#[^}]*\}$", "", key)


# Returns: The tags of a text (an HTML fragment's "<b>", "</b>", ...), as a sorted list.
def tags(text: str) -> list[str]:
    return sorted(re.findall(r"</?[a-zA-Z][a-zA-Z0-9]*", text))


# Returns: The phrases the server writes from fixed tables of its own that the page shows through
#   TS (index.html): the desktop app's clauses and menu command names (harness.desktop_host
#   ACTIONS and NAMES), so each catalogue translates them too.
def server_keys() -> list[str]:
    from harness import desktop_host

    out: dict[str, None] = {}
    for table in (desktop_host.ACTIONS, desktop_host.NAMES):
        for phrases in table.values():
            for phrase in phrases.values():
                out.setdefault(phrase, None)
    return list(out)


# Returns: The Mac app's wording of each page text that has one (harness.ui.platform_text
#   mac_text, the same table the page's T applies in the Mac app), so each catalogue can
#   translate the Mac's own sentence.
def mac_keys(keys: list[str] | None = None) -> list[str]:
    from harness.ui import platform_text

    keys = page_keys()[0] if keys is None else keys
    out: dict[str, None] = {}
    for k in keys:
        m = platform_text.mac_text(k)
        if m != k:
            out.setdefault(m, None)
    return list(out)


# Returns: Every text a catalogue translates: the page's (page_keys), their Mac wordings
#   (mac_keys) and the server's fixed phrases (server_keys), each once, in that order.
def all_keys() -> list[str]:
    keys = page_keys()[0]
    out = dict.fromkeys(keys)
    for k in (*mac_keys(keys), *server_keys()):
        out.setdefault(k, None)
    return list(out)
