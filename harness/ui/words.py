# harness/ui/words.py
# Purpose: The page's own words in another language: each language's catalogue (harness/ui/words/<code>.json, {English: translation}) given to the page as it is served by a script of its own, with the page's lang and dir, so T('English {name}', {name}) in the page's script shows the translation.
# Used by: harness.ui.server (page_bytes, the page's language for a request), harness.runtime
#   .language (whether a language's page is translated), tests/ui/test_page_words.py.
#
# A catalogue's key is the English exactly as the page's script writes it inside T(...) (its
# {placeholders} and any tags kept); its value is the translation, with the same placeholders
# and tags. A key with no translation, or a language with no catalogue, shows the English. The
# English is never a catalogue: the page as written is English.

from __future__ import annotations

import contextlib
import contextvars
import re
import sys
from pathlib import Path

from harness.platform import native

HERE = Path(__file__).resolve().parent
WORDS = HERE / "words"
# The page's script: index.html and its parts.
SOURCES = (HERE / "index.html", HERE / "page")
# The languages written right to left: a page translated into one of them runs right to left.
RTL = frozenset({"ar", "he", "fa", "ur"})

_NATIVE = native.part("words")
# The catalogues read (harness/platform/shared/native/src/ui/words.rs Catalogues), each held compactly by its
#   language and read again when its file changes: the page's, whose texts may have plural forms (CLDR's
#   categories, "other" among them; Russian and Polish say "{n} files" three ways, chosen by n).
_CACHE = _PAGE = _NATIVE.Catalogues(True)


# Returns: The forms of translation v ([v] for a text, each plural form's text for forms).
def forms(v) -> list[str]:
    return list(v.values()) if isinstance(v, dict) else [v]


# plural_category(code, n) -> str. Returns: The CLDR plural category of the whole number n in language code
#   ("one", "few", "many" or "other"), as the page's Intl.PluralRules gives it, for the languages Haskap
#   is translated into.
plural_category = _NATIVE.plural_category


# Returns: The page catalogue of code ({} for English or an unreadable one), read again when its file
#   changes.
def catalogue(code: str) -> dict[str, str]:
    return _PAGE.dict(WORDS, code)


# Returns: The languages whose page is translated (a catalogue with words), by code.
def translated() -> list[str]:
    if not WORDS.is_dir():
        return []
    return sorted(p.stem for p in WORDS.glob("*.json") if _PAGE.any(WORDS, p.stem))


# Returns: html (the page's bytes) for language code: its <html> element's lang, and dir="rtl" for a language
#   written right to left. English, or a language with no catalogue, is the page as it is.
def localise(html: bytes, code: str) -> bytes:
    if not _PAGE.any(WORDS, code):
        return html
    attrs = f'<html lang="{code}"' + (' dir="rtl"' if code in RTL else "") + ">"
    before, found, after = html.partition(b'<html lang="en">')
    return before + attrs.encode() + after if found else html


# Returns: The script that gives the page the catalogue of language code, as window.HASKAP_WORDS: it runs before the
#   page's own. None for English, or a language with no catalogue.
def script(code: str) -> bytes | None:
    data = _PAGE.script(WORDS, code)
    return None if data is None else f"window.HASKAP_WORDS = {data};\n".encode()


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
    # (Not the Help topic "Using a terminal": the desktop apps show their own paragraphs there.)
    terminal = set(terminal_help_keys())
    out: dict[str, None] = {}
    for k in keys:
        m = platform_text.mac_text(k)
        if m != k and k not in terminal:
            out.setdefault(m, None)
    return list(out)


# Returns: The texts of index.html's Help topic "Using a terminal" (its paragraphs for a source
#   checkout, which a desktop app never shows: it has paragraphs of its own there).
def terminal_help_keys() -> list[str]:
    html = (HERE / "index.html").read_text(encoding="utf-8")
    at = html.find("  {id: 'terminal',")
    if at < 0:
        return []
    end = html.find("\n  {id: '", at + 1)
    part = html[at:end if end > 0 else len(html)]
    found = []
    for m in _CALL.finditer(part):
        got = _literal(part, m.end())
        if got is not None:
            found.append(got[0])
    return found


# Returns: Every text a catalogue translates: the page's (page_keys), their Mac wordings
#   (mac_keys) and the server's fixed phrases (server_keys), each once, in that order.
def all_keys() -> list[str]:
    keys = page_keys()[0]
    out = dict.fromkeys(keys)
    for k in (*mac_keys(keys), *server_keys()):
        out.setdefault(k, None)
    return list(out)


# ---------------------------------------------------------------- the server's own words
#
# Text the server writes for the person (errors, statuses, reasons the page shows) is written
# tr("English {name}", name=...) (from harness.ui.words import tr): the translation from the server catalogue of the language in
# force (harness/ui/words/server/<code>.json, {English: translation}; read by the server only,
# never put into the page), its {placeholders} filled; the English itself when there is none. Its
# first argument is a literal string, so tests/ui/test_server_words.py finds every one
# (server_keys_tr). Text given to a model, written to a log or kept as a code is never tr()'s.
SERVER = WORDS / "server"
_SERVER_CACHE = _NATIVE.Catalogues(True)


# Returns: The server catalogue of code ({} for English or none), read again when it changes.
def server_catalogue(code: str) -> dict[str, str]:
    return _SERVER_CACHE.dict(SERVER, code)


# Set inside in_english(): tr() gives the English, for words another Haskap or a model reads.
_ENGLISH: contextvars.ContextVar[bool] = contextvars.ContextVar("haskap_words_english", default=False)
# Set inside as_sayings(): tr() and tr_n() give their English as a SaidStr that keeps its
#   saying, for words a record keeps and shows later in whatever language is in force then.
_SAYINGS: contextvars.ContextVar[bool] = contextvars.ContextVar("haskap_words_sayings",
                                                                default=False)


# Text kept in a record: its English (it is that str) and its saying (.say), which
#   saying_text says in the language in force when it is shown.
class SaidStr(str):
    __slots__ = ("say",)


# Usage: with as_sayings(): ... - every tr() and tr_n() inside gives a SaidStr: the English
#   with its saying, for a record shown later (notifications) in the language in force then.
@contextlib.contextmanager
def as_sayings():
    token = _SAYINGS.set(True)
    try:
        yield
    finally:
        _SAYINGS.reset(token)


# Usage: with in_english(): ... - every tr() and tr_n() inside gives the English as written (no
#   Mac wording either): words sent to another Haskap, which shows them to someone who may have
#   chosen another language, are never in this person's language.
@contextlib.contextmanager
def in_english():
    token = _ENGLISH.set(True)
    try:
        yield
    finally:
        _ENGLISH.reset(token)


# The catalog's own words, below.
_CATALOG_CACHE = _NATIVE.Catalogues(False)
# What says a sentence (harness/platform/shared/native/src/ui/words.rs Words).
_WORDS = _NATIVE.Words(sys.modules[__name__], _SAYINGS.get, _ENGLISH.get, SaidStr, _SERVER_CACHE, _CATALOG_CACHE)

# tr(text, /, **values) -> str. Returns: text (English, a literal) in the language in force
#   (harness.runtime.language), with each {placeholder} filled from values; in the Mac app, its Mac
#   wording's translation when the catalogue has it (harness.ui.platform_text). English, or a text with no
#   translation, is the English (without a closing {#hint} for translators). Its n chooses a plural form.
tr = _WORDS.tr


# Returns: What says a table's texts (its names and choices) one at a time, as tr_known does.
def translator():
    return _WORDS.known


# The catalog's own words (each entry's summary, outcome, ways of working and risk reasons, from
#   its manifest): harness/ui/words/catalog/<code>.json, {English: translation}, the English with
#   its spaces as one ("summary" folded). Not literals in Haskap's code, so not tr()'s.
CATALOG = WORDS / "catalog"


# Returns: The catalog catalogue of code ({} for English or none), read again when it changes.
def catalog_catalogue(code: str) -> dict[str, str]:
    return _CATALOG_CACHE.dict(CATALOG, code)


# catalog_text(text) -> str. Returns: A catalog entry's text (from its manifest) in the language in force: its
#   translation when the catalog catalogue has it, else the English (spaces folded) as it is.
catalog_text = _WORDS.catalog_text


# Returns: The summaries of the voice models and noise filters Settings, Voice input offers
#   (harness.voice.choices and harness.voice.denoise, from config/toolchains.yaml), each once.
def voice_texts() -> list[str]:
    from harness.voice import choices, denoise

    out: dict[str, None] = {}
    for x in (*choices.catalogue(), *denoise.catalogue()):
        t = " ".join(str(x.summary or "").split())
        if t:
            out.setdefault(t, None)
    return list(out)


# Returns: Every text of the catalog's entries that catalog_text translates (summaries, outcomes,
#   ways of working, risk reasons, the reasons of what they don't support, what each account it
#   declares is used for, their graphs' words and where you can step in), the names of the kinds
#   entries take and make, from the entries in the checkout, and the texts of the third-party
#   accounts they use (harness.entries.accounts.person_texts: names that are words, what each
#   does, field labels, setup steps), and the voice models' summaries (voice_texts), each once.
def catalog_keys() -> list[str]:
    from harness.entries import accounts, entry_graph, injection, kinds, registry

    out: dict[str, None] = {}
    for eid in registry.listed():
        try:
            m = registry.load_one(eid).manifest
        except Exception:  # noqa: BLE001, S112 - an entry that does not load shows nothing
            continue
        graph = entry_graph.texts(m.graph) if getattr(m, "graph", None) is not None else []
        inj = injection.of(m)
        marks = [b.label for b in inj.between] + [p.label for p in inj.inside]
        for t in [m.summary, getattr(m, "outcome", ""), *(p.summary for p in m.entry_points),
                  *(getattr(p, k, "") for p in m.entry_points
                    for k in ("service_name", "service_does")),
                  *m.risk.reasons, *(x.reason for x in m.exceptions),
                  *(u.why for u in (getattr(m, "account_use", None) or {}).values()),
                  *graph, *marks]:
            t = " ".join(str(t or "").split())
            if t:
                out.setdefault(t, None)
    for t in accounts.person_texts():
        out.setdefault(t, None)
    # (What each voice model and noise filter is, as Settings, Voice input lists them: the
    # descriptions config/toolchains.yaml pins beside them.)
    for t in voice_texts():
        out.setdefault(t, None)
    # (The names of what entries take and make, on their graphs and in Deliverables.)
    for k in kinds.kinds().values():
        out.setdefault(" ".join(k.name.split()), None)
    return list(out)


# Returns: text, unchanged: marks an English literal for translators where it is written (a
#   table's names, a phrase kept in a record), so server_keys_tr finds it; tr_known translates
#   it where it is shown.
def N_(text: str, /) -> str:
    return text


# tr_known(text, /, **values) -> str. Returns: text (English already marked with N_ or saying(), or read from
#   a record) in the language in force, as tr gives it; for a text that is not a literal here.
tr_known = _WORDS.tr


# Returns: {"t": text, "v": values}: a sentence kept in a record (a crew's line, which every
#   member's Haskap reads) as its English and the values that fill it, so each reader is shown it
#   in their own language (saying_text). A value may be a word or number, another saying (a part
#   of the sentence), or a list of sayings (said one after another).
def saying(text: str, /, **values) -> dict:
    return {"t": text, "v": values}


# Returns: A saying of text with no values: a phrase marked with N_ where it is written (a table's
#   words, "1 hour"), as a part of another saying, so it is shown in the reader's language too.
def known_saying(text: str) -> dict:
    return {"t": str(text), "v": {}}


# An error kept as its saying (saying()): str() of one is its English (what a model, a log or
#   another Haskap reads); said_error_text(exc) is it in the person's language (what the page
#   shows). Mixed into an exception class before its base: class Refused(Said, ValueError).
class Said:
    def __init__(self, text="", /, **values):
        self.say = text if isinstance(text, dict) else {"t": str(text), "v": values}
        super().__init__(saying_text(self.say, english=True))


# Returns: An error as the person is shown it: one kept as a saying in their language, any
#   other as it is.
def said_error_text(exc: BaseException) -> str:
    say = getattr(exc, "say", None)
    return (saying_text(say) or str(exc)) if isinstance(say, dict) else str(exc)


# saying_text(s, english=False) -> str. Returns: saying s as words: in the language in force, or in English
#   (english=True). A value that is a saying is said the same way; a list of them, one after another. A
#   saying that is not one (an older record's plain text) is said as it is.
saying_text = _WORDS.saying_text


# The crews refusals that keep their words as a saying (harness.crews.store), and an entry's
#   Setup's (harness.entries.setup.SetupRefused), and the machines' (harness.machines.registry
#   .MachineError), and going back to a step's (harness.host.go_back.GoBackError), and a kept home's
#   (harness.entries.homes.HomeAway), and the note of where projects are (harness.entries.project_names.NoteUnread).
_SAYS_ERRORS = frozenset({"CrewsError", "CrewRefused", "CrewWrong", "NeedsInstall", "Blocked",
                          "ChangeRefused", "NoteRefused", "SetupRefused", "MachineError",
                          "NotAccepted", "EntryRefused", "Busy", "GoBackError",
                          "CustomRefused", "HomeAway", "NoteUnread"})


# Returns: (keys, problems): every English text the server gives tr(...), tr_n(...), N_(...)
#   or saying(...) (harness/**/*.py and adapters/**/*.py), and the English of each crews refusal
#   written there; and
#   where a tr( (tr_n, N_, saying) is not given a plain string literal ("path:line").
def server_keys_tr(root: Path | None = None) -> tuple[list[str], list[str]]:
    import ast

    # (Haskap's own code: the harness, and its adapters' code, whose senders ask the person in
    # their language: adapters/gstack_adapter/sender.py. Never an upstream's.)
    roots = [root] if root else [HERE.parent, HERE.parent.parent / "adapters"]
    keys: dict[str, None] = {}
    problems = []
    for f in sorted(f for r in roots for f in r.rglob("*.py")):
        # (This file defines them: tr_known passes on a text that is not a literal here.)
        if f.resolve() == Path(__file__).resolve():
            continue
        text = f.read_text(encoding="utf-8")
        if not any(w in text for w in ("tr(", "tr_n(", "N_(", "saying(",
                                       *(f"{n}(" for n in _SAYS_ERRORS))):
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            # (A crews refusal keeps its words as a saying, harness.crews.store: its English
            # when written here is collected; one passed on from elsewhere is not a problem.)
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            if name in _SAYS_ERRORS:
                arg = node.args[0] if node.args else None
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    keys.setdefault(arg.value, None)
                continue
            if not (isinstance(fn, ast.Name) and fn.id in ("tr", "tr_n", "N_", "saying")):
                continue
            # (tr's text is its first argument; tr_n's, its second and third: one and other.)
            args = node.args[1:3] if fn.id == "tr_n" else node.args[:1]
            for arg in args or [None]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    keys.setdefault(arg.value, None)
                else:
                    problems.append(f"{f.relative_to(root.parent)}:{node.lineno}")
    return list(keys), problems


# tr_n(n, one, other, /, **values) -> str. Returns: tr(one, n=n, **values) when n takes the "one" form in the
#   language in force, else tr(other, n=n, **values): both whole phrases with {n} in them ("{n} file",
#   "{n} files"). (Its texts are its caller's literals, found by server_keys_tr.)
tr_n = _WORDS.tr_n
