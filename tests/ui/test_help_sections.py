# tests/ui/test_help_sections.py
# Purpose: Checks in Chrome that every supported provider route has its own Help section
#   and every linked Help address opens a section that exists.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A provider card's Learn more opens #help/provider-<route>; the addresses come from the
# page, its scripts and the server.

from __future__ import annotations

import re
from pathlib import Path

import pytest

from harness import providers
from harness.providers import connections, route_policy
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

UI = Path(__file__).resolve().parents[2] / "harness" / "ui"
SHOTS = shots_folder("help-sections")


# Collects every Help id something links to: #help/<id> addresses and helpLink('<id>')
# calls in index.html, server.py and the page scripts, the NOTE_HELP map, each supported
# route's help id and the route policy's help topic.
def _linked_ids() -> set[str]:
    ids: set[str] = set()
    for f in [UI / "index.html", UI / "server.py", *sorted((UI / "page").glob("*.js"))]:
        s = f.read_text(encoding="utf-8")
        ids |= set(re.findall(r"#help/([a-z0-9]+(?:-[a-z0-9]+)*)(?![-<\w])", s))
        ids |= set(re.findall(r"helpLink\('([a-z0-9-]+)'", s))
        for m in re.finditer(r"NOTE_HELP\s*=\s*\{([^}]*)\}", s):
            ids |= set(re.findall(r":\s*'([a-z0-9-]+)'", m.group(1)))
    ids |= {connections.help_id(r) for r in _routes()} | {route_policy.HELP_TOPIC}
    return ids


# Returns the sorted ids of the provider routes Haskap supports.
def _routes() -> list[str]:
    return sorted(k for k in providers.registry() if providers.supported(k))


# Each supported route has a Help section at #help/provider-<route>, the contents list
# every section in page order, and every linked address focuses an existing section.
# Each address is opened from the Providers settings page; screenshots at desktop
# 1280x900 and phone 390x844 when HASKAP_TEST_SHOTS is set.
def test_every_supported_route_and_every_help_link_opens_a_section(journey, tmp_path):
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    page = Page(tmp_path / "chrome")
    _signed_in(page, journey)
    linked = _linked_ids()
    try:
        page.js("location.hash = '#help'; await until(() => document.getElementById('help-heading'), 15000); return 1")
        # Help shows one topic at a time; its contents at #help list every section.
        sections = page.js("return HELP.map(x => 'help-' + x.id)")
        # The GLM Coding Plan help says which key type to make in the Z.ai console.
        glm_help = page.js("return (HELP.find(x => x.id === 'provider-glm-coding').a || []).join(' ')")
        toc = page.js("return [...document.querySelectorAll('#help-page [data-part=help-toc] a')].map(a => a.getAttribute('href'))")
        # The order the contents are expected in: every non-Experiment topic in Help's order,
        # then (while the Experiments are on) the Experiments section and its features.
        toc_want = page.js("""const base = HELP.filter(x => !x.exp).map(x => x.id);
            const exp = HELP.filter(x => x.exp).map(x => x.id);
            return (experimentsOn() && exp.length ? [...base, 'experiments', ...exp] : base)
                .map(id => '#help/' + id)""")
        opened = {}
        for hid in sorted(linked | {f"provider-{r}" for r in _routes()}):
            # Each address is opened as a link would open it: from another page.
            page.js("location.hash = '#settings/providers'; await until(() => document.getElementById('settings-heading'), 15000); return 1")
            opened[hid] = page.js(f"""location.hash = '#help/{hid}';
                await until(() => document.activeElement && /^help-h-/.test(document.activeElement.id), 15000);
                return {{focus: document.activeElement.id, hash: location.hash}}""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            for name, (w, h) in {"desktop": (1280, 900), "phone": (390, 844)}.items():
                page.size(w, h)
                for hid in ("", "/provider-glm-coding"):
                    page.js("location.hash = '#settings/providers'; await until(() => document.getElementById('settings-heading'), 15000); return 1")
                    page.js(f"location.hash = '#help{hid}'; await until(() => document.getElementById('help-heading'), 15000);"
                            " await new Promise(r => setTimeout(r, 300)); return 1")
                    page.shot(SHOTS / f"{name}-help{hid.replace('/', '-') or '-index'}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    # The GLM Coding Plan help tells the person to make a Personal Coding Plan key in the
    # Z.ai console, not a Standard key, and what a Compatible key does (docs.z.ai/devpack/
    # notice/api-key-management: it "retains its existing usage and billing rules").
    assert "Coding Plan" in glm_help and "Standard" in glm_help
    assert "Compatible" in glm_help and "z.ai/manage-apikey/apikey-list" in glm_help
    # One section per supported provider route, reached at its own address.
    assert {"anthropic", "claude-code", "openai", "chatgpt", "kimi", "kimi-code", "glm-coding"} <= set(_routes())
    for r in _routes():
        assert f"help-provider-{r}" in sections, r
        assert opened[f"provider-{r}"] == {"focus": f"help-h-provider-{r}", "hash": f"#help/provider-{r}"}
    # The contents list every non-Experiment section in Help's order, then the Experiments
    # section and its features (Crews, voice calls) while the Experiments are on.
    assert toc == toc_want, (toc, toc_want)
    # Every linked address opens a section that exists, and the address shown
    # is that section's own.
    for hid, got in opened.items():
        sec = got["focus"].removeprefix("help-h-")
        assert "help-" + sec in sections and got["hash"] == "#help/" + sec, (hid, got)
