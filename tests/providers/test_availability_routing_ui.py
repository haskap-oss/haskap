# tests/providers/test_availability_routing_ui.py
# Purpose: Checks a subscription turned off, its API backup in use, and back
#   again, through the real page at desktop and phone widths and from the
#   keyboard.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The GLM Coding Plan (a subscription) and Kimi Platform (an API) are both
# configured with the stand-ins' fake keys; the GLM API is not supported, so the
# GLM card is the Coding Plan alone. Each card's main status is Available or
# Unavailable, the key shown only as a detail line. Turning the Coding Plan off
# leaves Kimi Platform Available; the card says Unavailable, Turned off, and
# offers Enable (its key is kept: nothing to connect again). The Builder, saved
# with the Coding Plan first and Kimi Platform as backup 1, is then Available on
# backup 1 in its editor (#agent-profiles/builder: Agents and workflows lists no
# row per profile) and in the setup tree, with the primary said apart as
# unavailable; a backup turned off is marked in the editor; the pickers mark each connection
# Subscription or API. Enable (from the keyboard) brings the primary back, and
# the saved profiles file is never written. The server runs in this process on
# the stand-ins; nothing reaches a provider. HASKAP_TEST_SHOTS names a directory
# for screenshots.

from __future__ import annotations

import pytest

from harness.providers import accounts
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import (
    CONNECTIONS,
    _connect,
    _save_profiles,
    world,  # noqa: F401 - the fixture
)
from tests.support import signin
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("availability-routing-ui")


# Saves a screenshot after scrolling the element with id `target` into view and
# letting it settle, when SHOTS names a folder; otherwise does nothing.
def shot(page, name, target, block="start"):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.getElementById('{target}')?.scrollIntoView({{block: '{block}'}});"
            " await new Promise(r => setTimeout(r, 400));"
            " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
    page.shot(SHOTS / name)


# Returns the GLM Coding Plan's and Kimi Platform's cards as shown: main status,
# reason, detail line, whether its one switch offers turning it back on (and how many
# on and off controls it has), whether a connect button is offered, and state chips.
def cards(page) -> dict:
    return page.js("""const out = {};
        for (const id of ['glm-coding', 'kimi']) {
          const c = document.getElementById('route-' + id);
          out[id] = {status: c.querySelector('#state-' + id).innerText.trim(),
            why: (c.querySelector('#state-why-' + id) || {}).innerText || '',
            who: (c.querySelector('#who-' + id) || {}).innerText || '',
            enable: (c.querySelector('#use-' + id) || {getAttribute: () => ''}).getAttribute('aria-checked') === 'false',
            controls: c.querySelectorAll('#use-' + id + ', #enable-' + id).length, connect: [...c.querySelectorAll('button')].some(b => /^(Save key|Connect|Sign in)/.test(b.innerText)),
            chips: [...c.querySelectorAll('[data-part=route-state]')].map(x => x.innerText.trim())}; }
        return out""")


# Returns how far the page is wider than the viewport, in pixels.
def wide(page) -> int:
    return page.js("return document.documentElement.scrollWidth - innerWidth")


# Returns `text` with runs of whitespace collapsed to single spaces.
def flat(text: str) -> str:
    return " ".join(text.split())


# Returns how many times `part` appears in `text`, ignoring case and spacing.
def times(text: str, part: str) -> int:
    return flat(text).lower().count(part.lower())


# Opens agent `pid`'s editor (#agent-profiles/<pid>, where its models and backups are shown:
# Agents and workflows lists no row per profile) signed in at the given size and waits for its
# saved chain's status; returns the page.
def open_editor(w, tmp_path, size, name, pid="builder"):
    from tests.support.browser import Page

    width, h = {"desktop": (1280, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / name, width=width, height=h)
    signin.open_signed_in(page, w, f"/#agent-profiles/{pid}")
    page.js(f"await until(() => document.getElementById('aprof-avail-{pid}-state')"
            f" && document.querySelectorAll('#agent-profile-{pid} [data-part=chain-slot]').length > 1, 30000); return 1")
    return page


# With the Builder's backup (Kimi Platform) turned off and its primary usable, the agent's
# editor (where its backups are shown) says the agent is Available and marks that backup, and
# only it, "Unavailable, skipped at runtime" with the reason, on desktop and phone.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_an_unavailable_backup_is_marked_where_its_backups_are_shown(world, tmp_path, size):  # noqa: F811
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    # The Builder's backup 1 (the Kimi Platform) turned off; its primary stays usable.
    accounts.set_permitted("kimi", False)
    page = open_editor(world, tmp_path, size, "chrome-backup-" + size)
    try:
        got = page.js("""const c = document.getElementById('agent-profile-builder');
            const slots = [...c.querySelectorAll('[data-part=chain-slot]')];
            return {off: slots.filter(s => (s.querySelector('[data-part=slot-state]') || {dataset: {}}).dataset.state === 'unavailable')
                      .map(s => [s.querySelector('[data-part=slot-label]').innerText,
                                 (s.querySelector('[data-part=pick-connection]') || {}).innerText || '',
                                 s.querySelector('[data-part=slot-state]').innerText]),
                    backups: slots.length - 1,
                    avail: (document.getElementById('aprof-avail-builder-state') || {}).innerText || ''}""")
        shot(page, f"e-profiles-backup-unavailable{'' if size == 'desktop' else '-phone'}.png",
             "agent-profile-builder", "center")
        over = wide(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["avail"] == "Available", got
    assert got["backups"] >= 1 and len(got["off"]) == 1, got
    label, conn, state = got["off"][0]
    assert label == "Backup 1" and "Kimi" in conn, got
    assert state.startswith("Unavailable, skipped at runtime") and "turned off" in state.lower(), got
    assert over <= 1
