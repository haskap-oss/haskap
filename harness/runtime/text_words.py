# harness/runtime/text_words.py
# Purpose: The words of a text for search and topics, in any language: letters and digits of
#   every script (not only a-z), lower-cased the Unicode way; text in scripts written without
#   spaces between words (Chinese, Japanese, Korean) is cut into overlapping pairs of characters,
#   so a search for part of a phrase finds it. And a text folded to ASCII letters for names that
#   must stay ASCII (Git branch names): accents dropped ("José" -> "jose"). And, for decisions
#   made by a person's words in any language, a pattern of fixed phrases that matches a phrase
#   only as whole words (``phrases``: a Latin, Cyrillic or Devanagari phrase not inside a longer
#   word; a Chinese, Japanese or Korean one anywhere, since those are written without spaces or
#   with endings joined on), and text made plain for it (``plain``). And how many words a text
#   has in any script (``word_count``), and a Latin word without its accents (``latin_folded``).
#   And a name that an agent's run chose, as a sentence the person reads can carry it (``named``).
#   The words themselves are found in Rust (harness/platform/shared/native/src/runtime/text_words.rs).
# Used by: harness.haskap_agents.tool_search, harness.context.project_index,
#   harness.context.project_sources,
#   harness.haskap_agents.floor, harness.github.branches, harness.runtime.greenfield,
#   harness.haskap_agents.standing, harness.haskap_agents.recall, harness.memory,
#   harness.entries.brought_home, harness.entries.remote, harness.entries.entry_cache, harness.host.routes,
#   harness.record.reclaim, harness.runtime.rust_tests, harness.entries.setup, adapters.strix_adapter.runner.

from __future__ import annotations

import functools
import re
import unicodedata

from harness.platform import native

# The marks a word is written with that are not letters to Python's \w: accents written apart,
#   and the vowel signs and other marks of the Indian scripts (Devanagari to Sinhala, without the
#   danda that ends a sentence) and Thai.
_MARKS = "\u0300-\u036f\u0900-\u0963\u0966-\u0dff\u0e00-\u0e7f"
# What a word goes on with: letters and digits of any script, and those marks.
_GLUE = rf"\w{_MARKS}"


_RULES = native.part("text_words")
# Returns: Whether ``word`` is written in a script without spaces between words.
is_cjk = _RULES.is_cjk
# Returns: The words of ``text``, lower case (Unicode casefold, after NFKC): each run of letters
#   and digits of one kind, with their marks (Hindi's vowel signs stay in its words); a run of Chinese, Japanese or Korean characters as its overlapping
#   pairs ("数据分析" -> "数据", "据分", "分析"; one character alone stays itself).
words = _RULES.words
# Returns: How many words ``text`` has, in any script: a run of letters and digits counts one;
#   a run of Chinese, Japanese or Korean characters one for every two characters (their words
#   are mostly of one to three), at least one.
word_count = _RULES.word_count
# Returns: The Chinese, Japanese and Korean words of ``text`` (pairs of characters), one space
#   between; "" for a text with none.
pairs = _RULES.pairs
# Returns: ``word`` with its accents dropped when it is written in Latin letters ("configuración"
#   -> "configuracion", "Straße" stays as words() gave it), so a search meets it typed either
#   way, as the project index's full-text search does (remove_diacritics); a word of another
#   script as it is (Devanagari's vowel signs are marks: never dropped).
latin_folded = _RULES.latin_folded


# Returns: ``text`` with its accents and other marks dropped and anything left that is not ASCII
#   removed ("Café crème" -> "Cafe creme"; Chinese characters go).
def ascii_folded(text) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in decomposed if not unicodedata.combining(c)).encode(
        "ascii", "ignore").decode("ascii")


# Returns: ``text`` as phrases() reads it: NFKC (full-width letters folded) and curly
#   apostrophes straight ("n’oublie" -> "n'oublie").
def plain(text) -> str:
    return unicodedata.normalize("NFKC", str(text or "")).replace("’", "'").replace("‘", "'")


# Every mark that could pass for one of those a name is told in.
_QUOTES = re.compile("[\u201c-\u201f\u2033\u2036\u275d\u275e\u301d-\u301f\uff02]")
# A name that needs no quotes: nothing in it ends a word.
_ONE_WORD = re.compile(r"[A-Za-z0-9_./+@~=#%-]+")


# Returns: ``name`` of a file, a folder or the like, which a run may have chosen, for a sentence the person reads: one line, what
#   is not seen in it marked, shortened in the middle, and in quotes it cannot end itself unless it is one plain word; so none
#   of it reads as Haskap's own words.
def named(name, most: int = 120) -> str:
    text = "".join(c if c.isprintable() else " " if c.isspace() else "\ufffd" for c in str(name))
    text = _QUOTES.sub('"', " ".join(text.split()))
    if len(text) > most:
        text = f"{text[:most // 2]}…{text[most // 2 + 1 - most:]}"
    return text if _ONE_WORD.fullmatch(text) else f"“{text}”"


# One pattern of phrases(), made when it is first looked for: making one of a few hundred phrases takes longer than
#   loading the module that names them, and a window that opens looks for none.
class Phrases:
    def __init__(self, items) -> None:
        self._items = tuple(items)

    @functools.cached_property
    def _made(self) -> re.Pattern:
        return _pattern(self._items)

    # Returns: The first of them in ``text``, a re.Match, or None.
    def search(self, text: str):
        return self._made.search(text)


# Returns: One pattern (case ignored) that finds any of ``items``, fixed phrases each matched as
#   written, with any white space between its words; a phrase written in Latin, Cyrillic,
#   Devanagari or another spaced script only as whole words ("nie" is not found in "Linie"); one
#   in Chinese, Japanese or Korean anywhere (no spaces mark their words; Korean endings are
#   joined on: "기억해" is in "기억해줘"). Read the text through plain() first.
def phrases(items) -> Phrases:
    return Phrases(items)


# Returns: phrases()'s pattern.
def _pattern(items) -> re.Pattern:
    alts = []
    for p in sorted({" ".join(str(x).split()) for x in items if str(x).strip()}, key=len,
                    reverse=True):
        body = r"\s+".join(re.escape(w) for w in p.split(" "))
        left = "" if is_cjk(p[0]) or not re.match(rf"[{_GLUE}]", p) else rf"(?<![{_GLUE}])"
        right = "" if is_cjk(p[-1]) or not re.search(rf"[{_GLUE}]$", p) else rf"(?![{_GLUE}])"
        alts.append(left + body + right)
    return re.compile("|".join(alts) or r"(?!)", re.IGNORECASE)
