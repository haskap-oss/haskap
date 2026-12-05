# tests/tool_search/test_text_words.py
# Purpose: Search, topics and names in any language (harness.runtime.text_words): letters of
#   every script are words, Chinese, Japanese and Korean as pairs of characters, so tool search,
#   the project index's fallback and the floor's topics find them; branch names stay ASCII with
#   accents dropped; a new project's folder keeps its words; @mentions match "@José" (the page's
#   pattern and floor.py's); and the page's Enter handlers wait for an input method.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re
from pathlib import Path

from harness.context import project_index
from harness.github import branches
from harness.haskap_agents import floor, tool_search
from harness.runtime import greenfield, text_words

PAGE = Path(__file__).resolve().parents[2] / "harness" / "ui"


def test_words_of_every_script():
    assert text_words.words("Café API v2") == ["café", "api", "v2"]
    assert text_words.words("数据分析") == ["数据", "据分", "分析"]
    assert text_words.words("数") == ["数"]
    assert text_words.words("ＡＰＩ") == ["api"]  # full-width folds (NFKC)
    assert text_words.words("Straße") == ["strasse"]  # casefold
    assert text_words.is_cjk("데이터") and not text_words.is_cjk("data")
    assert text_words.ascii_folded("Café crème 数据") == "Cafe creme "


def test_search_and_topics_find_other_languages():
    assert "数据" in tool_search.tokens("数据库 Testing") and "test" in tool_search.tokens("Testing")
    assert "数据" in project_index._tokens("读取数据")
    assert floor._stems("数据分析") & floor._stems("分析数据")
    assert floor._stems("failures") == floor._stems("failure")


def test_names():
    assert branches.slug("Fix the Café menu") == "fix-the-cafe-menu"
    assert branches.slug("修复菜单") == "change"  # a branch name stays ASCII
    assert greenfield.slug_for("构建 数据 仪表板") == "构建-数据-仪表板"
    assert greenfield.slug_for("Build a café site") == "café-site"


def test_mentions_and_input_methods():
    assert floor._LEAVE_ONE.findall("@José you can go") == ["José"]
    js = (PAGE / "page" / "composer.js").read_text(encoding="utf-8")
    assert "@([\\p{L}\\p{M}\\p{N}_-]*)$/u" in js and "/(^|\\s)@([\\w-]*)$/" not in js
    # Every Enter handler on a text field asks whether an input method is composing.
    text = "\n".join(p.read_text(encoding="utf-8") for p in [PAGE / "index.html", *(PAGE / "page").glob("*.js")])
    for line in text.splitlines():
        if re.search(r"(input|inp|ta|f|i)\.onkeydown\s*=\s*e\s*=>\s*\{\s*if\s*\(\s*e\.key\s*===?\s*'Enter'", line):
            assert "imeBusy(e)" in line or "isComposing" in line, line.strip()[:120]
