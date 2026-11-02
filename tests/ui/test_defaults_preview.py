# tests/ui/test_defaults_preview.py
# Purpose: Checks the recommended-setup preview in Chrome: a standing usage limit and
#   profiles with no record of who chose them.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A connection at a usage limit that stands is said ("... is at its usage limit, so its
# models are placed after others"), and a saved profile nothing records as chosen by
# anyone is shown as that ("No record of who chose this"), kept unless ticked, apart
# from the person's own choices.
# The connections are SIMULATED (accounts._limit_route on a ChatGPT plan whose record
# says limited until a reset an hour away); nothing is sent to any provider.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import time

import pytest

from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from harness.runtime import profile_defaults as pd
from tests.planning.test_limits_and_provenance import (
    LINE,
    MINE,
    NOW,
    RECORDS,
    _raw_write,
    world,
)
from tests.support.browser import CHROME
from tests.ui.test_profile_defaults_ui import _page, _shot

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]


# The journey world with the ChatGPT plan at a standing limit, every profile cleared,
# the builder saved without a record of who chose it and the coordinator saved as the
# person's own choice.
# Returns: the journey dict.
@pytest.fixture
def limited(journey, monkeypatch):
    standing = {**RECORDS["standing"], "reset_at": time.time() + 3600}
    rts = world(standing)
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    for d in ap.PROFILES:
        ap.clear(d.id)
    pd._save_state({})
    _raw_write({"builder": {"primary": MINE, "backups": [], "saved_at": NOW - 86400}})
    ap.save("coordinator", MINE, [], rts=rts)
    return journey


# The preview names the standing limit, lists the builder under "No record of who chose
# this" with an unticked replace box and the coordinator as kept; applying without
# ticking keeps both and the notice says so.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_preview_says_the_limit_and_who_chose_nothing(limited, tmp_path, size):
    page = _page(limited, tmp_path, size)
    try:
        page.js("await until(() => document.querySelector('#defaults-apply:not([disabled])'), 30000); return 1")
        page.click("#defaults-apply")
        got = page.js("""await until(() => document.querySelector('#defaults-preview[open] [data-part=defaults-row]'), 30000);
            const d = document.getElementById('defaults-preview');
            const rows = sel => [...d.querySelectorAll(sel + ' [data-part=defaults-row]')].map(r => ({
              profile: r.dataset.profile, text: r.innerText,
              box: (r.querySelector('[data-part=defaults-replace]') || {ariaLabel: ''}).ariaLabel}));
            return {limits: [...d.querySelectorAll('[data-part=defaults-limit]')].map(x => x.innerText),
              unknown: rows('[data-part=defaults-unknown]'), kept: rows('[data-part=defaults-kept]'),
              text: d.innerText}""", timeout=60)
        assert got["limits"] == [LINE], got["limits"]
        assert [r["profile"] for r in got["unknown"]] == ["builder"], got["unknown"]
        assert "No record of who chose this" in got["unknown"][0]["text"]
        assert got["unknown"][0]["box"] == "Replace it with the recommendation"
        assert [r["profile"] for r in got["kept"]] == ["coordinator"], got["kept"]
        assert "No record of who chose this, kept (1)" in got["text"]
        _shot(page, f"defaults-preview-limit-unknown-{size}-standin.png")
        page.js("document.querySelector('#defaults-preview [data-part=defaults-unknown]').scrollIntoView({block: 'center'});"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        _shot(page, f"defaults-preview-unknown-{size}-standin.png")
        # Applied without ticking it: kept as it is, and said so.
        page.click("#defaults-preview-apply")
        page.js("await until(() => { const n = document.getElementById('defaults-notice');"
                " return n && !n.hidden && n.textContent.startsWith('Applied'); }, 30000); return 1")
        notice = page.js("return document.getElementById('defaults-notice').textContent")
        assert "1 profile with no record of who chose it kept" in notice, notice
        assert "1 of your own choices kept" in notice, notice
        assert ap.get("builder").primary == MINE and ap.get("coordinator").primary == MINE
        assert not page.errors, page.errors
    finally:
        page.quit()
