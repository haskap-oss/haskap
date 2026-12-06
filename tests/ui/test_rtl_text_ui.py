# tests/ui/test_rtl_text_ui.py
# Purpose: Checks text people and agents write runs in its own direction on the page: a paragraph in
#   Arabic or Hebrew right to left, aligned right, beside English left to right, in a message
#   (.md) and in a text box; code stays left to right (harness/ui/index.html's unicode-bidi rules
#   and its logical box properties).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The page's own styles are loaded into a small page of their own in headless Chrome
# (tests/support/browser.py); nothing is served.

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.support import browser

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(not browser.CHROME, reason="Chrome is not installed")
def test_right_to_left_text_runs_and_aligns_its_own_way(tmp_path):
    page_html = (ROOT / "harness/ui/index.html").read_text(encoding="utf-8")
    styles = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", page_html, re.DOTALL))
    doc = tmp_path / "rtl.html"
    doc.write_text(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<style>{styles}</style><style>body{{width:600px;margin:0}} .md{{width:600px}}</style></head>
<body><div class="md">
<p id="ar">مرحبا، اكتملت الاختبارات.</p>
<p id="en">Hello, the tests passed.</p>
<p id="mix">النص <code id="code">git push -u origin main</code> هنا.</p>
</div><textarea id="box" style="width:600px">שלום עולם</textarea></body></html>""",
                   encoding="utf-8")
    page = browser.Page(tmp_path / "profile", width=800, height=600)
    try:
        page.goto(doc.as_uri())
        got = page.js("""await until(() => document.getElementById('ar'));
          const box = id => { const r = document.createRange(); const n = document.getElementById(id);
            r.selectNodeContents(n); const b = r.getBoundingClientRect(); return [Math.round(b.left), Math.round(b.right)]; };
          return {ar: box('ar'), en: box('en'), code: getComputedStyle(document.getElementById('code')).direction,
                  box: getComputedStyle(document.getElementById('box')).unicodeBidi};""")
    finally:
        page.close()
        page.quit()
    v = got
    # Arabic ends at the right edge (600 px wide), English starts at the left.
    assert v["ar"][1] >= 590 and v["ar"][0] > 200, v
    assert v["en"][0] <= 10 and v["en"][1] < 400, v
    assert v["code"] == "ltr" and v["box"] == "plaintext", v
