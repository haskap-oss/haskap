# tests/ui/test_locale_formatting.py
# Purpose: Checks the page's dates, numbers, money, sorting and plurals follow the language in force
#   (Settings, System, Language: harness/ui/index.html viewerLocale and its helpers), with English
#   written exactly as before.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The helpers are taken from the page itself and run in Node (with its full ICU data); nothing is
# served.

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


# Returns: what the page's helpers give for each case, with the browser in ``browser`` and the
#   server naming ``in_force`` (or nothing).
def _run(browser: str, in_force: str, cases: str) -> list:
    page = (ROOT / "harness/ui/index.html").read_text(encoding="utf-8")
    start = page.index("// Money as a person reads it")
    end = page.index("// A fragment from a record", start)
    helpers = page[start:end]
    when = re.search(r"function whenText\(iso\)\{.*?\n\}\n", page, re.DOTALL).group(0)
    script = (f"const VIEWER_LANG = {json.dumps(browser)};\n{helpers}\n{when}\n"
              f"noteInForce({{headers: {{get: () => {json.dumps(in_force)}}}}});\n"
              f"console.log(JSON.stringify([{cases}]));")
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


CASES = ("dayText(new Date(2026, 11, 5), true), dayText(new Date(2026, 8, 5)), monthText(8), "
         "numText(1234567.5), money(1.5), money(0.001), plural(1, 'run', 'runs'), "
         "plural(2, 'run', 'runs'), pluralS(0), pluralS(1), viewerLocale(), "
         "['b', 'é', 'a', 'z'].sort(compareText).join('')")


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_english_is_written_as_before():
    assert _run("en-US", "en", CASES) == [
        "5 Dec 2026", "5 Sep", "Sep", "1,234,567.5", "$1.50", "<$0.01", "run", "runs", "s", "",
        "en-US", "abéz"]
    # (A British browser keeps its region; the page's own day-month form stays.)
    assert _run("en-GB", "en", "dayText(new Date(2026, 11, 5), true), viewerLocale()") == [
        "5 Dec 2026", "en-GB"]


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_another_language_writes_them_its_own_way():
    fr = _run("en-US", "fr", CASES)
    assert fr[0] == "5 déc. 2026" and fr[2] == "sept."
    assert fr[3].replace(" ", " ").replace("\xa0", " ") == "1 234 567,5"
    assert "1,50" in fr[4] and "$" in fr[4] and fr[5].startswith("<")
    assert fr[6:10] == ["run", "runs", "s", ""] and fr[10] == "fr"
    de = _run("de-DE", "de", "dayText(new Date(2026, 11, 5), true), numText(1234.5), viewerLocale()")
    assert de == ["5. Dez. 2026", "1.234,5", "de-DE"]
    # Before the server names a language, the browser's own is used.
    assert _run("pt-BR", "", "viewerLocale(), numText(1234.5)") == ["pt-BR", "1.234,5"]


# The page writes no date by hand outside the helpers, and asks no locale but the viewer's.
def test_the_page_writes_dates_and_numbers_only_through_the_helpers():
    page = (ROOT / "harness/ui/index.html").read_text(encoding="utf-8") + "".join(
        p.read_text(encoding="utf-8") for p in sorted((ROOT / "harness/ui/page").glob("*.js")))
    assert not re.search(r"toLocale\w*String\((?!viewerLocale\(\))", page)
    assert all("viewerLocale()" in line for line in page.splitlines() if ".localeCompare(" in line)
    assert page.count("MONTHS[") == 4  # dayText and monthText, each with its fallback
