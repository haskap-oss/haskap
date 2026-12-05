# harness/runtime/text_words.py
# Purpose: The words of a text for search and topics, in any language: letters and digits of
#   every script (not only a-z), lower-cased the Unicode way; text in scripts written without
#   spaces between words (Chinese, Japanese, Korean) is cut into overlapping pairs of characters,
#   so a search for part of a phrase finds it. And a text folded to ASCII letters for names that
#   must stay ASCII (Git branch names): accents dropped ("José" -> "jose").
# Used by: harness.haskap_agents.tool_search, harness.context.project_index,
#   harness.haskap_agents.floor, harness.github.branches, harness.runtime.greenfield.

from __future__ import annotations

import re
import unicodedata

# Han (with its extensions and compatibility block), Hiragana, Katakana, Hangul.
_CJK = "぀-ヿㇰ-ㇿ㐀-䶿一-鿿豈-﫿가-힯ᄀ-ᇿ"
_RUN = re.compile(rf"[{_CJK}]+|[^\W_{_CJK}]+")
_IS_CJK = re.compile(rf"[{_CJK}]")


# Returns: Whether ``word`` is written in a script without spaces between words.
def is_cjk(word: str) -> bool:
    return bool(_IS_CJK.search(word))


# Returns: The words of ``text``, lower case (Unicode casefold, after NFKC): each run of letters
#   and digits of one kind; a run of Chinese, Japanese or Korean characters as its overlapping
#   pairs ("数据分析" -> "数据", "据分", "分析"; one character alone stays itself).
def words(text) -> list[str]:
    out: list[str] = []
    for run in _RUN.findall(unicodedata.normalize("NFKC", str(text or "")).casefold()):
        if is_cjk(run) and len(run) > 2:
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
        else:
            out.append(run)
    return out


# Returns: ``text`` with its accents and other marks dropped and anything left that is not ASCII
#   removed ("Café crème" -> "Cafe creme"; Chinese characters go).
def ascii_folded(text) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in decomposed if not unicodedata.combining(c)).encode(
        "ascii", "ignore").decode("ascii")
