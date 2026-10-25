# tests/execution/test_pause_panel_ui.py
# Purpose: Checks the paused run's recovery panel in the real page at desktop and phone widths:
#   names, routes, credential fixes, Resume/Retry/Wait/Approve actions and allowance figures.
# Used by: pytest (scripts/run_tests.py collects it); tests/providers/test_limit_retry_ui.py
#   imports PANEL, open_run, scenarios and served.
# The panel names the agent and each connection by its card's name, gives one sentence per
# route in chain order, links to the card that updates a connection's credentials, offers
# Resume or Retry now only when it can do what it says, Wait for the reset naming the
# connection and time, Approve more paid work naming the amount and the connection it pays,
# and labels each allowance figure. Nothing a person reads carries an internal identifier.
#
# The runs are the demo scenarios (tests/support/recovery_world.py over
# tests/support/demo_scenarios.py), served by the real UI; connections are saved in the
# test's own state the way the page saves them. HASKAP_TEST_SHOTS names a directory for
# screenshots of each state. Run with HASKAP_BROWSER_TESTS=required where Chrome must be
# present.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from tests.support import glm_coding_fixture, signin
from tests.support import recovery_world as rw
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.toolchain, pytest.mark.slow,
              glm_coding_fixture.needs_claude(),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("pause-panel-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
INTERNAL = ("glm-coding", "builder-a", "api_fallback", "plan -> paused", "allowance_exhausted",
            "auth_expired", "chain_exhausted", "paused_limit", "security-reviewer", "credentials_refused")


# Module-scoped: builds the chain-failed, chain-blocked and chain-exhausted recovery
# scenario runs once. Returns: dict of scenario kind to run folder.
@pytest.fixture(scope="module")
def scenarios(tmp_path_factory):
    base = tmp_path_factory.mktemp("recovery-ui")
    return {kind: rw.scenario(kind, base / kind)
            for kind in ("chain-failed", "chain-blocked", "chain-exhausted")}


# Provides the real UI with the scenario runs installed under it, Claude Code declared
# installed, the OpenAI and Anthropic keys saved (not Builder's chain: GLM Coding Plan and
# Kimi Platform), and process spawning replaced by a recorder.
# Returns: the `ui` dict plus `runs` (kind to run folder) and `spawned` (argv lists).
@pytest.fixture
def served(ui, scenarios, monkeypatch):
    from harness.subscription import claude_code

    root = Path(ui["config"].runs_root)
    monkeypatch.setenv("XDG_DATA_HOME", str(root.parent / "data"))
    monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(root.parent / "glm"))
    monkeypatch.setattr(claude_code, "installed", lambda: {
        "version": "2.1.285", "home": Path("/nonexistent"), "binary": Path("/nonexistent/claude")})
    rw.connections("openai", "anthropic")
    spawned: list[list[str]] = []

    # Stand-in for the spawned process: a fixed pid that never exits.
    class Started:
        pid = 4444

        # Returns: None (still running).
        def poll(self):
            return None

    monkeypatch.setattr(ui["state"], "spawn", lambda argv, **kw: spawned.append(argv) or Started())
    runs = {kind: rw.install(path, Path(ui["state"].runs_root)) for kind, path in scenarios.items()}
    return {**ui, "runs": runs, "spawned": spawned}


# Saves a screenshot named `name` when HASKAP_TEST_SHOTS is set, scrolled to the top unless
# `top` is False.
def shot(page, name: str, *, top: bool = True) -> None:
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        if top:
            page.js("window.scrollTo(0, 0); document.getElementById('chat').scrollTop = 0; return 1")
        page.shot(SHOTS / name)


# Opens the run's page in a signed-in headless Chrome at the given size and waits for the
# recovery panel. Returns: the Page; the caller closes it.
def open_run(served, tmp_path, run_id: str, size: str, name: str = "chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"{name}-{size}", width=w, height=h)
    signin.open_signed_in(page, served, f"/#run/{run_id}")
    page.js("await until(() => document.getElementById('continuation'), 30000); return 1")
    return page


PANEL = """
  const c = document.getElementById('continuation');
  const btn = id => { const b = document.getElementById(id); return b ? {disabled: b.disabled, text: b.innerText} : null; };
  return {title: c.querySelector('h3').innerText, text: c.innerText,
          reason: c.dataset.reason,
          routes: [...c.querySelectorAll('ol.pause-routes li')].map(l => l.innerText),
          fixes: [...c.querySelectorAll('a.fix')].map(a => ({text: a.innerText, href: a.getAttribute('href')})),
          figures: [...c.querySelectorAll('li[data-figure]')].map(l => [l.dataset.figure, l.innerText]),
          retry: btn('cont-retry'), wait: btn('cont-wait'), approve: btn('cont-approve'), end: btn('cont-end'),
          sideways: c.scrollWidth - c.clientWidth, doc: document.documentElement.scrollWidth - innerWidth,
          head: document.querySelector('[data-part=run-summary] [role=status]').innerText,
          state: document.querySelector('[data-part=run-summary]').dataset.state,
          spend: document.querySelector('[data-part=run-summary] [data-part=run-facts]').innerText,
          page: document.body.innerText};"""


# Refused keys on both routes show a credentials pause (not a failure) naming Builder and both
# connections, with an update link per connection, Resume disabled and no Wait.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_refused_key_is_a_pause_that_names_the_agent_and_the_connection(served, tmp_path, size):
    run = served["runs"]["chain-failed"]
    rw.connections("glm-coding", rw.API_ROUTE, key_rejected=("glm-coding", rw.API_ROUTE))
    page = open_run(served, tmp_path, run.name, size)
    try:
        got = page.js(PANEL)
        shot(page, f"recovery-credentials-refused-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["reason"] == "credentials" and got["sideways"] <= 0 and got["doc"] <= 0
    assert got["head"].startswith("Paused:") and "Builder" in got["head"]
    # The page's state is the record's, which is a pause and not a failure.
    from harness.record import operations
    from harness.ui import reader

    assert got["state"] == reader.live_view(run)["state"] != operations.FAILED, got["state"]
    assert got["routes"][0].startswith("GLM Coding Plan: Unavailable, key rejected")
    assert got["routes"][1].startswith(f"{rw.API_CONNECTION}: Unavailable, key rejected")
    assert [f["text"] for f in got["fixes"]] == ["Update GLM Coding Plan credentials",
                                                 f"Update {rw.API_CONNECTION} credentials"]
    assert [f["href"] for f in got["fixes"]] == ["#settings/providers/glm-coding",
                                                 f"#settings/providers/{rw.API_ROUTE}"]
    assert got["retry"]["text"] == "Resume" and got["retry"]["disabled"] is True
    assert got["wait"] is None, "no route is at a limit"
    assert got["end"] and got["end"]["disabled"] is False
    for gone in INTERNAL:
        assert gone not in got["page"], gone


# No internal identifier appears anywhere a person can open on the paused run: each Activity
# row's sheet, the unfolded details, the Usage details sheet and the rest of the page text.
def test_nothing_a_person_can_open_on_the_paused_run_carries_an_internal_identifier(served, tmp_path):
    run = served["runs"]["chain-failed"]
    rw.connections("glm-coding", rw.API_ROUTE, key_rejected=("glm-coding", rw.API_ROUTE))
    page = open_run(served, tmp_path, run.name, "desktop", "ids")
    try:
        # Each Activity row opened, one at a time, and what its sheet says read
        # (each row is a button whose id starts with `op-` and opens a sheet).
        rows = page.js("""const rows = [...document.querySelectorAll('#chat button[id^="op-"]')];
          const said = [];
          for (const b of rows) {
            b.click();
            const sh = await until(() => document.querySelector('.modal [role=dialog]'), 10000);
            said.push(sh.innerText);
            [...sh.querySelectorAll('button')].find(x => x.innerText.trim() === 'Close').click();
            await until(() => !document.querySelector('.modal'), 5000);
          }
          // And the helper groups and step summaries unfolded in place.
          document.querySelectorAll('#chat details:not([open])').forEach(d => { d.open = true; });
          return {n: rows.length, said: said.join('\\n')}""")
        assert rows["n"] > 0, "the paused run shows no Activity rows to open"
        opened = page.js("return document.body.innerText") + "\n" + rows["said"]
        page.js("document.getElementById('billing-details').click(); return 1")
        page.js("await until(() => document.querySelector('[role=dialog]')); return 1")
        usage = page.js("return document.querySelector('[role=dialog]').innerText")
        assert not page.errors, page.errors
    finally:
        page.close()
    for gone in INTERNAL:
        assert gone not in opened, gone
        assert gone not in usage, gone
    assert "A connection needs its credentials" in opened and "plan limit" not in opened.lower()


# Update credentials opens that connection's card with its key field; after a corrected key is
# saved the panel shows the route available and Resume spawns `resume` for the same run.
@pytest.mark.parametrize("size", list(SIZES))
def test_update_credentials_opens_that_connections_card_and_resume_follows_the_correction(
        served, tmp_path, size):
    from harness.runtime import provider_keys

    run = served["runs"]["chain-failed"]
    rw.connections("glm-coding", rw.API_ROUTE, key_rejected=("glm-coding", rw.API_ROUTE))
    page = open_run(served, tmp_path, run.name, size)
    try:
        r = rw.API_ROUTE
        page.click(f"#cont-fix-{r}")
        page.js(f"await until(() => document.getElementById('route-{r}'), 30000); return 1")
        assert page.js("return location.hash") == f"#settings/providers/{r}"
        # The refused key's own field is open and focused: replace it as a person would.
        page.js(f"await until(() => document.getElementById('key-{r}') === document.activeElement"
                f" || document.getElementById('keyform-{r}') && !document.getElementById('keyform-{r}').hidden);"
                " return 1")
        shot(page, f"recovery-update-credentials-card-{size}.png", top=False)
        page.click(f"#key-{r}")
        page.type("sk-kimi-platform-corrected-by-the-person-0055")
        page.click(f"#save-{r}")
        page.js(f"await until(() => /Saved/.test(document.getElementById('msg-{r}').innerText), 30000); return 1")
        assert provider_keys.status(r)["state"] != "rejected"
        # Back to the run: its recovery now reads the connection as it is.
        page.js(f"location.hash = '#run/{run.name}'; return 1")
        page.js("await until(() => document.getElementById('cont-retry') && !document.getElementById('cont-retry').disabled,"
                " 30000); return 1")
        got = page.js(PANEL)
        shot(page, f"recovery-after-correction-{size}.png")
        assert got["routes"][0].startswith("GLM Coding Plan: Unavailable, key rejected")
        assert got["routes"][1].startswith(f"{rw.API_CONNECTION}: Available")
        assert rw.API_CONNECTION in got["page"]
        # Resume: the same run, from its checkpoint.
        page.click("#cont-retry")
        deadline = time.time() + 30
        while not served["spawned"] and time.time() < deadline:
            time.sleep(0.1)
        assert not page.errors, page.errors
    finally:
        page.close()
    [argv] = served["spawned"]
    assert "resume" in argv and argv[argv.index("--") + 1] == run.name


# A run blocked by its API allowance labels each figure, matches the header's spend line, and
# offers Approve more paid work naming the Kimi Platform connection it pays.
@pytest.mark.parametrize("size", list(SIZES))
def test_the_blocked_run_labels_its_allowance_and_offers_to_approve_more_for_the_connection_it_pays(
        served, tmp_path, size):
    run = served["runs"]["chain-blocked"]
    rw.connections("glm-coding", rw.API_ROUTE)
    rw.limited("glm-coding", time.time() + 3 * 3600)
    page = open_run(served, tmp_path, run.name, size, "blocked")
    try:
        got = page.js(PANEL)
        shot(page, f"recovery-blocked-allowance-{size}.png")
        page.click("#cont-approve")
        page.js("await until(() => document.getElementById('cont-add-usd'), 30000); return 1")
        sheet = page.js("return document.querySelector('[role=dialog]').innerText")
        shot(page, f"recovery-approve-more-{size}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    figures = dict(got["figures"])
    assert figures["approved"].startswith("API spending limit: $0.15 for the run")
    assert figures["spent"] == "API spend so far: $0.00" and figures["left"] == "Left: $0.15"
    # One Kimi K3 call's admission at the pinned price table: more than is left.
    assert figures["needed"].startswith("Needed to retry this step: about $0.24")
    # The header says the same limit and the recorded API spend.
    assert got["spend"].startswith("API spend so far: $0.00 of $0.15 limit")
    assert "<$0.01" not in got["text"] and "<$0.01" not in got["spend"]
    assert got["approve"] and got["approve"]["disabled"] is False
    # What the paused step still needs beyond what is left, and what one approval adds.
    assert "about $0.09 more lets the paused step run" in got["text"], got["text"]
    assert "one approval adds at most $0.15" in got["text"], got["text"]
    assert rw.API_CONNECTION in sheet and "billed to your Kimi account" in sheet
    assert "Approved now: $0.15" in sheet
    # What each route is, with the reset time of the plan's limit.
    assert got["routes"][0].startswith("GLM Coding Plan: Unavailable, usage limit, resets ")
    assert "the API spending limit left cannot take a call" in got["routes"][1]
    for gone in INTERNAL:
        assert gone not in got["page"], gone


# A chain stopped by a plan limit offers Retry now and Wait for the reset, each hint naming its
# connection, and no Approve more paid work.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_limit_offers_retry_and_wait_each_naming_its_connection(served, tmp_path, size):
    run = served["runs"]["chain-exhausted"]
    reset = time.time() + 3 * 3600
    rw.connections("glm-coding", rw.API_ROUTE)
    rw.limited("glm-coding", reset)
    page = open_run(served, tmp_path, run.name, size, "limit")
    try:
        got = page.js(PANEL)
        shot(page, f"recovery-chain-derived-{size}.png")
        hints = page.js("return [...document.querySelectorAll('ul.cont-actions li p.hint')].map(p => p.innerText)")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["reason"] == "limit" and got["retry"]["text"] == "Retry now"
    assert got["routes"][0].startswith("GLM Coding Plan: Unavailable, usage limit, resets ")
    assert got["wait"]["text"] == "Wait for the reset" and got["wait"]["disabled"] is False
    # The allowance is not what stops this chain (a limit and a provider's balance are), so more
    # paid work is not offered: money would do nothing for either.
    assert got["approve"] is None and got["end"] and got["end"]["disabled"] is False
    text = "\n".join(hints)
    assert "GLM Coding Plan" in text and rw.API_CONNECTION in text
    assert "Resume on the plan now" not in got["page"] and "Resume with API keys" not in got["page"]
    for gone in INTERNAL:
        assert gone not in got["page"], gone
    json.dumps(got)
