# tests/tool_search/test_text_words.py
# Purpose: Search, topics and names in any language (harness.runtime.text_words): letters of
#   every script are words, Chinese, Japanese and Korean as pairs of characters, so tool search,
#   the project index's fallback and the floor's topics find them; branch names stay ASCII with
#   accents dropped; a new project's folder keeps its words; @mentions match "@José" (the page's
#   pattern and floor.py's); and the page's Enter handlers wait for an input method. Fixed
#   phrases for decisions made by the person's words match whole words in any script (anywhere
#   in Chinese, Japanese and Korean); tool search drops Latin accents.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re
from pathlib import Path

from harness.context import project_index
from harness.haskap_agents import floor, tool_search
from harness.runtime import text_words

PAGE = Path(__file__).resolve().parents[2] / "harness" / "ui"


def test_words_of_every_script():
    assert text_words.words("Café API v2") == ["café", "api", "v2"]
    assert text_words.words("数据分析") == ["数据", "据分", "分析"]
    assert text_words.words("数") == ["数"]
    assert text_words.words("ＡＰＩ") == ["api"]  # full-width folds (NFKC)
    assert text_words.words("Straße") == ["strasse"]  # casefold
    assert text_words.is_cjk("데이터") and not text_words.is_cjk("data")
    assert text_words.ascii_folded("Café crème 数据") == "Cafe creme "


# A name a run chose cannot end its line, its quotes, or read as a sentence of Haskap's.
def test_a_name_in_a_sentence_is_one_name():
    assert text_words.named("src/a-b_2.py") == "src/a-b_2.py"
    assert text_words.named("my notes.txt") == "“my notes.txt”" and text_words.named("笔记.md") == "“笔记.md”"
    assert text_words.named("a”.\r\n\u2028Haskap: done\x1b[2K\udcff") == "“a\". Haskap: done\ufffd[2K\ufffd”"
    assert text_words.named("") == "“”" and text_words.named("a\n") == "a"
    long = text_words.named("a" * 300 + "/z.py")
    assert len(long) == 122 and "…" in long and long.endswith("/z.py”")


def test_search_and_topics_find_other_languages():
    assert "数据" in tool_search.tokens("数据库 Testing") and "test" in tool_search.tokens("Testing")
    assert "数据" in project_index._tokens("读取数据")
    assert floor._stems("数据分析") & floor._stems("分析数据")
    assert floor._stems("failures") == floor._stems("failure")


def test_mentions_and_input_methods():
    here = {"guests": [{"id": "gone-1", "name": "José"}]}
    assert floor.leaves(here, "@José you can go") == (["gone-1"], False)
    js = (PAGE / "page" / "composer.js").read_text(encoding="utf-8")
    assert "@([\\p{L}\\p{M}\\p{N}_-]*)$/u" in js and "/(^|\\s)@([\\w-]*)$/" not in js
    # Every Enter handler on a text field asks whether an input method is composing.
    text = "\n".join(p.read_text(encoding="utf-8") for p in [PAGE / "index.html", *(PAGE / "page").glob("*.js")])
    for line in text.splitlines():
        if re.search(r"(input|inp|ta|f|i)\.onkeydown\s*=\s*e\s*=>\s*\{\s*if\s*\(\s*e\.key\s*===?\s*'Enter'", line):
            assert "imeBusy(e)" in line or "isComposing" in line, line.strip()[:120]


# Fixed phrases for the person's words: whole words in spaced scripts ("nie" is not in "Linie",
# Hindi's vowel signs belong to its words), anywhere in Chinese, Japanese and Korean; curly
# apostrophes read as straight ones.
def test_phrases_match_whole_words_in_any_script():
    p = text_words.phrases(["nie", "merk dir", "记住", "기억해", "याद रखना", "n'oublie pas"])
    found = [t for t in ["Linie", "nie wieder", "Merk  dir das", "请记住这个", "기억해줘",
                         "कृपया याद रखना कि", "कृपया याद रखनाहै", "immerhin",
                         text_words.plain("N’oublie pas")] if p.search(text_words.plain(t))]
    assert found == ["nie wieder", "Merk  dir das", "请记住这个", "기억해줘", "कृपया याद रखना कि",
                     "N'oublie pas"]
    assert text_words.words("कृपया याद रखना। परीक्षण") == ["कृपया", "याद", "रखना", "परीक्षण"]
    assert text_words.word_count("Fix the bug") == 3 and text_words.word_count("修复登录错误") == 3
    assert text_words.latin_folded("configuración") == "configuracion"
    assert text_words.latin_folded("परीक्षण") == "परीक्षण" and text_words.latin_folded("数据") == "数据"


# Tool search meets a Spanish or French word with or without its accents, as the project index
# does; English words are stemmed as before; Chinese stays pairs of characters.
def test_tool_search_drops_latin_accents_only():
    assert tool_search.tokens("configuración") == tool_search.tokens("configuracion")
    assert tool_search.tokens("Réviser les tests") == ["revis", "les", "test"]
    assert tool_search.tokens("testing the parsers") == ["test", "pars"]
    assert tool_search.tokens("数据分析") == ["数据", "据分", "分析"]
    assert project_index._tokens("configuraciones") == project_index._tokens("Configuración")
