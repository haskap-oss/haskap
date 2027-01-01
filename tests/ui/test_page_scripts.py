# tests/ui/test_page_scripts.py
# Purpose: Checks the page's scripts as files of their own: each named by its version and kept by the browser for good while
#   it stays the same, held in one byte a character with every text as it was written, compressed only for another
#   computer; that the page's policy lets nothing but them run (no script written into the page, no other file of this
#   server); and that the page opens in the theme it had last, before any of its own scripts ran.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import gzip
import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.config import load_config
from harness.ui import server
from tests.support import browser

ROOT = Path(__file__).resolve().parents[2]
NEEDS_CHROME = pytest.mark.skipif(not browser.CHROME, reason="Chrome is not installed")


# A UI server on a free port over a scratch runs folder. Returns: yields its base URL.
@pytest.fixture
def live(tmp_path):
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml", tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _get(address: str, **headers) -> tuple:
    asked = urllib.request.Request(address, headers={k.replace("_", "-"): v for k, v in headers.items()})
    try:
        with urllib.request.urlopen(asked, timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def test_each_script_is_kept_by_its_version(live):
    _s, _headers, page = _get(live + "/")
    named = re.findall(rb'<script src="(/page/[a-z]+\.js)\?v=([0-9a-f]{12})"></script>', page)
    assert [n for n, _v in named] == [b"/page/start.js", b"/page/main.js", b"/page/parts.js"]
    assert page.count(b"<script") == 3, "no script is written into the page"
    for name, version in ((n.decode(), v.decode()) for n, v in named):
        status, got, body = _get(f"{live}{name}?v={version}", Accept_Encoding="gzip")
        assert status == 200 and got["Content-Type"] == "text/javascript; charset=utf-8"
        assert got["Cache-Control"] == "public, max-age=31536000, immutable"
        assert got["X-Content-Type-Options"] == "nosniff" and got["X-Frame-Options"] == "DENY"
        # (On this computer compressing it would only cost time.)
        assert got.get("Content-Encoding") is None and body.isascii()
        # Another version, or none, is not kept.
        assert _get(f"{live}{name}?v=0123456789ab")[1]["Cache-Control"] == "no-cache"
    for none in ("/page/", "/page/other.js", "/page/main", "/page/../index.html", "/page/words-en.js", "/page/words-xx.js"):
        assert _get(live + none)[0] == 404, none


def test_a_script_is_compressed_for_another_computer(live):
    status, got, small = _get(live + "/page/main.js", Accept_Encoding="gzip", X_Forwarded_For="100.64.0.2")
    assert status == 200 and got["Content-Encoding"] == "gzip" and gzip.decompress(small) == server.page_script("main")


# Every character beyond ASCII is an escape, also right after a backslash, and one beyond the first plane is two.
def test_a_script_says_what_it_said(tmp_path, monkeypatch):
    parts = tmp_path / "page"
    parts.mkdir()
    (parts / "a.js").write_text("const a = 'caf\u00e9 \u2026 \U0001f600', b = '\\\u00b7', c = '\\\\\u00b7'; // \u2713", encoding="utf-8")
    (parts / "b.js").write_text("(() => 1)()", encoding="utf-8")
    monkeypatch.setattr(server, "PAGE_PARTS", parts)
    assert server.page_script("parts").decode() == (
        "const a = 'caf\\u00e9 \\u2026 \\ud83d\\ude00', b = '\\u00b7', c = '\\\\\\u00b7'; // \\u2713\n;\n(() => 1)()\n;\n")


def test_the_policy_names_the_pages_scripts_alone(live):
    policy = _get(live + "/")[1]["Content-Security-Policy"]
    assert f"script-src {live.split('//')[1]}/page/; " in policy and policy.count("'unsafe-inline'") == 1
    assert "style-src 'unsafe-inline'" in policy
    assert "script-src 'self';" in server.page_policy("[::1]:8765")
    for odd in ("", "a b", "x;script-src *", "x/y"):
        assert "script-src 'self';" in server.page_policy(odd), odd


# In Chrome, a script or a handler that something wrote into the page does not run, nor another file of this server;
# the page's own do, and none of them is refused.
@NEEDS_CHROME
def test_nothing_else_runs_in_the_page(live, tmp_path):
    page = browser.Page(tmp_path / "profile", width=1100, height=700)
    try:
        page.goto(live + "/")
        got = page.js("""await until(() => typeof T === 'function' && typeof startApp === 'function' && window.HaskapAppearance);
          const refused = []; addEventListener('securitypolicyviolation', e => refused.push(e.effectiveDirective));
          const div = document.createElement('div'); div.innerHTML = '<img src="data:," onerror="window.ran = 1">';
          const own = document.createElement('script'); own.textContent = 'window.ran = 2';
          const file = document.createElement('script'); file.src = '/healthz';
          document.body.append(div, own, file); await new Promise(r => setTimeout(r, 400));
          return {ran: window.ran || 0, refused: [...new Set(refused)].sort(), native: window.nativeOpen !== window.open};""")
        assert not page.errors, page.errors
    finally:
        page.close()
        page.quit()
    assert got == {"ran": 0, "refused": ["script-src-attr", "script-src-elem"], "native": True}, got


# In Chrome, the page is in the theme it had last before the first of its own scripts runs, and the look written then
# is the one the page goes on with.
@NEEDS_CHROME
def test_the_page_opens_in_its_theme_before_its_scripts_ran(live, tmp_path):
    ask = ("return {bg: getComputedStyle(document.body).backgroundColor, material: document.documentElement.dataset.material,"
           " first: !!document.getElementById('appearance-first'), scripts: typeof startApp}")
    page = browser.Page(tmp_path / "profile", width=1100, height=700)
    try:
        page.goto(live + "/")
        page.js("""await until(() => window.HaskapAppearance); HaskapAppearance.choose('terminal'); store.set('theme', 'dark'); applyTheme('dark'); return 1""")
        page.reload()
        page.js("await until(() => window.HaskapAppearance && document.readyState === 'complete'); return 1")
        whole = page.js(ask)
        page.call("Network.enable")
        page.call("Network.setBlockedURLs", urls=["*/page/main.js*", "*/page/parts.js*"])
        page.reload()
        time.sleep(0.5)
        first = page.js(ask)
    finally:
        page.close()
        page.quit()
    assert whole["scripts"] == "function" and whole["first"] is False, whole
    assert first == {**whole, "first": True, "scripts": "undefined"}, json.dumps([first, whole])
