# tests/entries/test_playwright_test_window.py
# Purpose: Playwright Test's visible browser and its UI mode: that its display is one it can do
#   without (sandbox.optional_needs), its builds with a window pinned for both Linux platforms; and,
#   in a run's own jail with the pinned browsers, that a headed test in Chrome, Firefox and WebKit is
#   seen live on the run's preview, where the person's clicks and typing reach it (letters no US
#   keyboard has too), its command-line browser's window and codegen's likewise, and that UI mode opens
#   in the person's browser, runs the project's tests headless and in a visible browser, and ends as
#   complete with what they changed.
# Used by: pytest (scripts/run_tests.py collects it). The jailed tests are skipped where the entry,
#   Codex, the sandbox or an X server is missing.

from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import pytest

from adapters._shared import page as page_of
from harness.entries import broker, install, manifest, needs, packs, registry
from harness.ui import previews
from tests.support import live_page, pack_run, preview_run

ID = "playwright-test"
APP = """<!doctype html><title>Greeter</title><style>*{margin:0;padding:0;border:0}
button{position:fixed;left:0;top:0;width:300px;height:100px}input{position:fixed;left:0;top:100px;
width:600px;height:100px;background:#eee}</style><h1 style="padding-top:220px">Hi</h1>
<button onclick="document.querySelector('h1').textContent='Hello'">Greet</button><input>"""
CONFIG = """import { defineConfig, devices } from '@playwright/test';
export default defineConfig({
  testDir: './e2e', timeout: 120000,
  webServer: { command: 'python3 -m http.server 8791', url: 'http://127.0.0.1:8791' },
  use: { baseURL: 'http://127.0.0.1:8791' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } },
             { name: 'firefox', use: { ...devices['Desktop Firefox'] } },
             { name: 'webkit', use: { ...devices['Desktop Safari'] } }],
});
"""
# It passes only when somebody clicks and types in the browser's window.
BY_HAND = """import { test, expect } from '@playwright/test';
test('by hand', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('heading')).toHaveText('Hello', { timeout: 60000 });
  await expect(page.getByRole('textbox')).toHaveValue('A 1! \\u00e9\\u0436', { timeout: 60000 });
});
"""
SPEC = """import { test, expect } from '@playwright/test';
test('the button greets', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Greet' }).click();
  await expect(page.getByRole('heading')).toHaveText('Hello');
});
"""
# A command that waits until ``file`` says ``what``, or 25 s, and shows it.
WAIT = ("for i in $(seq 25); do grep -sqE '{what}' {file} && break; sleep 1; done; cat {file}")


# Returns: The manifest of the entry.
def _manifest():
    return registry.get(ID).manifest


def test_its_display_is_one_it_can_do_without():
    m = _manifest()
    assert m.sandbox.optional_needs == ("display",) and "display" not in m.sandbox.needs
    assert m.sandbox.preview and packs.problems(registry.get(ID)) == []
    for platform in ("linux-x64", "linux-arm64"):
        got = m.install.extra[platform]
        assert any(d.to.startswith("browsers/chromium-1248/chrome-linux") for d in got), platform
        webkit = next(d for d in got if d.to == "browsers/webkit-2370")
        assert not webkit.skip and any("libgtk-4-1" in d.url for d in got), platform
    # A display is given where there can be one, and its lack refuses nothing.
    with pytest.raises(ValueError):
        manifest.Sandbox(optional_needs=("gpu",))


@pytest.mark.skipif(sys.platform != "linux", reason="a virtual display is Linux's")
def test_a_display_is_given_only_where_there_can_be_one(monkeypatch):
    m = _manifest()
    monkeypatch.setattr(needs, "problem", lambda need: "")
    monkeypatch.setattr(broker, "_pinned_display", lambda: None)
    assert broker._may_display(m, False) and not broker._may_display(m, True)
    monkeypatch.setattr(needs, "problem", lambda need: "no Xvfb here")
    monkeypatch.setattr(broker, "_pinned_display", lambda: "pinned")
    assert not broker._may_display(m, False) and broker._may_display(m, True)
    assert not broker._may_display(registry.get("ruff").manifest, False)
    # Installing goes on without one.
    from harness.runtime import display

    def none():
        raise display.DisplayError("no pinned Xvfb for this machine")

    monkeypatch.setattr(display, "install", none)
    entry = SimpleNamespace(manifest=m)
    assert any("shows no window here" in line for line in needs.install_for(entry))


# What would serve UI mode elsewhere is refused with the reason.
def test_what_haskap_sets_is_refused(tmp_path):
    from adapters._shared import scanner
    from adapters.playwright_test_adapter import runner

    task = tmp_path / "task.md"
    ctx = SimpleNamespace(inputs={"task": task})
    task.write_text("playwright: --headed e2e --project=firefox\n", encoding="utf-8")
    assert scanner.task_options(ctx, "playwright", runner.REFUSED) == [
        "--headed", "e2e", "--project=firefox"]
    task.write_text("playwright: --ui-host=0.0.0.0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Haskap sets"):
        scanner.task_options(ctx, "playwright", runner.REFUSED)


# Returns: Whether there is an X server for a virtual display here.
def _display() -> bool:
    from harness.runtime import display

    return sys.platform == "linux" and display.server() is not None


ready = pytest.mark.skipif(not pack_run.ready(ID) or not _display(),
                           reason="the pack, Codex, bubblewrap or an X server is missing")


# Returns: A folder in ``tmp`` with a path as long as a real run's: a Unix socket in it has too long a
#   path to be made, as Chrome's was in its temporary folder.
def _far(tmp):
    far = tmp / ("a-run-in-a-home-with-a-long-name-" * 3)
    far.mkdir()
    return far


# Returns: What chrome_on needs of a browser: the entry's own Node, playwright-core and headless Chrome.
def _chrome():
    at = install.installed(registry.get(ID))
    return (at / "node/bin/node", at / "packages/node_modules", next(
        at.glob("browsers/chromium_headless_shell-*/chrome-headless-shell-linux*/chrome-headless-shell")))


# Waits until the run in ``tmp``, which puts what it said in ``box`` when it ends, serves the page
#   of its display. Returns: (its preview, its port).
def _window(tmp, box: dict, seconds: float = 180) -> tuple[preview_run.Served, int]:
    from harness.entries import run as entry_run

    where = tmp / "scratch" / entry_run.PREVIEW_DIR
    until = time.monotonic() + seconds
    while time.monotonic() < until and "got" not in box:
        port = next((p for p in previews.ports_in(where) if 7700 <= p < 7800), 0)
        if port:
            return preview_run.Served(where), port
        time.sleep(0.3)
    raise AssertionError(f"no window's page in {seconds} s: {box}")


# Returns: The script of the page of the display that waits until the browser there shows ``title`` and
#   then does ``then`` (JavaScript, with ``seen``, the picture, and ``size``, its width and height).
def _by_hand(title: str, then: str) -> str:
    return """
      await page.setViewportSize({ width: 1600, height: 1100 });
      await page.goto(base + "/");
      const seen = page.locator("#seen");
      await seen.waitFor({ timeout: 60000 });
      await page.waitForFunction((t) => document.title.includes(t), TITLE, { timeout: 60000 });
      const size = await seen.evaluate((c) => [c.width, c.height]);
      await page.waitForTimeout(1500);
      THEN
      return size;""".replace("TITLE", f'"{title}"').replace("THEN", then)


# The app's page is the last 720 points of the window's height in each browser (its viewport), its
# button in the first 100 of them and its field in the next.
HAND = """
      const top = size[1] - 720;
      await seen.click({ position: { x: 100, y: top + 40 } });
      await seen.click({ position: { x: 300, y: top + 140 } });
      await page.waitForTimeout(500);
      await page.keyboard.type("A 1! ");
      await page.keyboard.insertText("\\u00e9\\u0436");
      await page.waitForTimeout(3000);
"""


@ready
@pytest.mark.parametrize("browser", ["chromium", "firefox", "webkit"])
def test_jailed_a_visible_browser_is_seen_and_worked_in(tmp_path, monkeypatch, browser):
    tmp_path = _far(tmp_path)
    box: dict = {}

    def run():
        # (Codex waits 30 s at most for a command: the test goes on beside it, looked at in turns.)
        box["got"] = pack_run.commands(tmp_path, monkeypatch, ID, "test-app", [
            (f"setsid playwright test --headed --project={browser} --reporter=line >out.txt 2>&1 & "
             "sleep 1"), *[WAIT.format(what="passed|failed", file="out.txt")] * 4], files={
                "index.html": APP, "playwright.config.ts": CONFIG, "e2e/hand.spec.ts": BY_HAND},
            wait_ms=30_000)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    page, port = _window(tmp_path, box)
    with live_page.chrome_on(page, port, *_chrome()) as chrome:
        got = chrome(_by_hand("Greeter", HAND))
    t.join(200)
    said, _ws, outcome, _ = box["got"]
    assert "1 passed" in said[-1], (got, outcome, said)
    assert got["said"] == [] and got["got"][0] >= 1280 and got["got"][1] >= 720


# Its command-line browser with a window, and codegen's: two windows, each brought to the front by name.
@ready
def test_jailed_codegen_records_what_the_person_does(tmp_path, monkeypatch):
    box: dict = {}

    def run():
        box["got"] = pack_run.commands(tmp_path, monkeypatch, ID, "test-app", [
            ("setsid python3 -m http.server 8791 >/dev/null 2>&1 & sleep 1; "
             "playwright-cli open --headed http://127.0.0.1:8791/ && playwright-cli list; "
             "playwright-cli close"),
            "setsid playwright codegen -o rec.spec.ts http://127.0.0.1:8791/ >/dev/null 2>&1 & sleep 1",
            *[WAIT.format(what="Greet", file="rec.spec.ts")] * 4],
            files={"index.html": APP}, wait_ms=30_000)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    page, port = _window(tmp_path, box)
    with live_page.chrome_on(page, port, *_chrome()) as chrome:
        got = chrome("""
          await page.setViewportSize({ width: 1900, height: 1100 });
          await page.goto(base + "/");
          const names = page.locator("#names button");
          await names.filter({ hasText: "Inspector" }).waitFor({ timeout: 90000 });
          await names.filter({ hasText: "Greeter" }).click();
          await page.waitForFunction(() => document.title.includes("Greeter"));
          await page.waitForTimeout(2000);
          // Down the window from its bars until the app's button answers.
          for (let y = 90; y < 200; y += 40) {
            await page.locator("#seen").click({ position: { x: 100, y } });
            await page.waitForTimeout(300);
          }
          return await names.allTextContents();""")
    t.join(200)
    said, _ws, outcome, _ = box["got"]
    assert "headed: true" in said[0] and "browser-type: chromium\n" in said[0], (outcome, said)
    assert "getByRole('button', { name: 'Greet' }).click()" in said[-1], (got, outcome, said)
    assert len(got["got"]) == 2, got


@ready
def test_ui_mode_runs_the_projects_tests_for_the_person(tmp_path):
    from adapters.playwright_test_adapter import runner

    tmp_path = _far(tmp_path)
    ws = tmp_path / "ws"
    (ws / "e2e").mkdir(parents=True)
    for name, text in {"index.html": APP, "playwright.config.ts": CONFIG,
                       "e2e/app.spec.ts": SPEC}.items():
        (ws / name).write_text(text, encoding="utf-8")
    port = page_of.free(runner.PORT)
    window = page_of.free(runner.WINDOW)
    with preview_run.serving(ID, "ui", tmp_path, "playwright: --headed --project=chromium", port) as page:
        assert page.ports == [port], (page.ports, page.outcome)
        with live_page.chrome_on(page, port, *_chrome()) as chrome:
            got = chrome("""
              await page.goto(base + "/");
              await page.getByText("app.spec.ts").first().waitFor({ timeout: 60000 });
              await page.getByTitle("Run all").click();
              await page.getByText("1/1 (100%) — 1 passed").waitFor({ timeout: 60000 });
              // Its text beside it: the test changed there, and run again to fail.
              await page.getByRole("link", { name: "Edit files" }).click();
              await page.locator("#which").selectOption("e2e/app.spec.ts");
              const text = page.locator("#text");
              await page.waitForFunction(() => document.querySelector("#text").value.includes("'Hello'"));
              await text.fill((await text.inputValue()).replace("'Hello'", "'Bye', { timeout: 1000 }"));
              await page.locator("#save").click();
              const beside = page.frameLocator("#page");
              await beside.getByText("the button greets").waitFor({ timeout: 60000 });
              await page.waitForTimeout(1500);
              await beside.getByTitle("Run all").click();
              await beside.getByTestId("status-line").getByText("1 failed").waitFor({ timeout: 60000 });
              """ + live_page.PRESS_DONE + "return page.url();")
        # The visible browser the tests ran in has a page of its own.
        assert window in previews.ports_in(page.where), previews.ports_in(page.where)
        live_page.ended(page)
    assert got["got"].endswith("/__haskap/edit"), got
    assert page.outcome.status == "completed", page.outcome
    assert "'Bye'" in (ws / "e2e/app.spec.ts").read_text(encoding="utf-8")
    assert sorted(p.name for p in ws.iterdir()) == ["e2e", "index.html", "playwright.config.ts"]
