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
# Used by: harness.haskap_agents.tool_search, harness.context.project_index,
#   harness.context.project_sources,
#   harness.haskap_agents.floor, harness.github.branches, harness.runtime.greenfield,
#   harness.haskap_agents.standing, harness.memory, harness.memory.store, harness.loop.detectors,
#   harness.decide.criterion_kind, harness.decide.ticket_gate.

from __future__ import annotations

import re
import unicodedata

# Han (with its extensions and compatibility block), Hiragana, Katakana, Hangul.
_CJK = "぀-ヿㇰ-ㇿ㐀-䶿一-鿿豈-﫿가-힯ᄀ-ᇿ"
# The marks a word is written with that are not letters to Python's \w: accents written apart,
#   and the vowel signs and other marks of the Indian scripts (Devanagari to Sinhala, without the
#   danda that ends a sentence) and Thai.
_MARKS = "\u0300-\u036f\u0900-\u0963\u0966-\u0dff\u0e00-\u0e7f"
_RUN = re.compile(rf"[{_CJK}]+|(?:[^\W_{_CJK}]|[{_MARKS}])+")
_IS_CJK = re.compile(rf"[{_CJK}]")
# What a word goes on with: letters and digits of any script, and those marks.
_GLUE = rf"\w{_MARKS}"


# Returns: Whether ``word`` is written in a script without spaces between words.
def is_cjk(word: str) -> bool:
    return bool(_IS_CJK.search(word))


# Returns: The words of ``text``, lower case (Unicode casefold, after NFKC): each run of letters
#   and digits of one kind, with their marks (Hindi's vowel signs stay in its words); a run of Chinese, Japanese or Korean characters as its overlapping
#   pairs ("数据分析" -> "数据", "据分", "分析"; one character alone stays itself).
def words(text) -> list[str]:
    out: list[str] = []
    for run in _RUN.findall(unicodedata.normalize("NFKC", str(text or "")).casefold()):
        if is_cjk(run) and len(run) > 2:
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
        else:
            out.append(run)
    return out


# Returns: How many words ``text`` has, in any script: a run of letters and digits counts one;
#   a run of Chinese, Japanese or Korean characters one for every two characters (their words
#   are mostly of one to three), at least one.
def word_count(text) -> int:
    return sum(max(1, len(r) // 2) if is_cjk(r) else 1
               for r in _RUN.findall(unicodedata.normalize("NFKC", str(text or ""))))


# Returns: ``text`` with its accents and other marks dropped and anything left that is not ASCII
#   removed ("Café crème" -> "Cafe creme"; Chinese characters go).
def ascii_folded(text) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in decomposed if not unicodedata.combining(c)).encode(
        "ascii", "ignore").decode("ascii")


# Returns: ``word`` with its accents dropped when it is written in Latin letters ("configuración"
#   -> "configuracion", "Straße" stays as words() gave it), so a search meets it typed either
#   way, as the project index's full-text search does (remove_diacritics); a word of another
#   script as it is (Devanagari's vowel signs are marks: never dropped).
def latin_folded(word: str) -> str:
    if word.isascii():
        return word
    bare = "".join(c for c in unicodedata.normalize("NFKD", word) if not unicodedata.combining(c))
    return bare if bare.isascii() else word


# Returns: ``text`` as phrases() reads it: NFKC (full-width letters folded) and curly
#   apostrophes straight ("n’oublie" -> "n'oublie").
def plain(text) -> str:
    return unicodedata.normalize("NFKC", str(text or "")).replace("’", "'").replace("‘", "'")


# Returns: One pattern (case ignored) that finds any of ``items``, fixed phrases each matched as
#   written, with any white space between its words; a phrase written in Latin, Cyrillic,
#   Devanagari or another spaced script only as whole words ("nie" is not found in "Linie"); one
#   in Chinese, Japanese or Korean anywhere (no spaces mark their words; Korean endings are
#   joined on: "기억해" is in "기억해줘"). Read the text through plain() first.
def phrases(items) -> re.Pattern:
    alts = []
    for p in sorted({" ".join(str(x).split()) for x in items if str(x).strip()}, key=len,
                    reverse=True):
        body = r"\s+".join(re.escape(w) for w in p.split(" "))
        left = "" if is_cjk(p[0]) or not re.match(rf"[{_GLUE}]", p) else rf"(?<![{_GLUE}])"
        right = "" if is_cjk(p[-1]) or not re.search(rf"[{_GLUE}]$", p) else rf"(?![{_GLUE}])"
        alts.append(left + body + right)
    return re.compile("|".join(alts) or r"(?!)", re.IGNORECASE)
