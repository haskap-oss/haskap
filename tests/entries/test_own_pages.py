# tests/entries/test_own_pages.py
# Purpose: The entry points that open a project's own page or terminal for the person
#   (adapters/_shared/page.py), each in its real jail against its pinned program: Marp's server,
#   Slidev's live editing, Strudel's live playing, Motion Canvas's editor, HyperFrames' Studio,
#   D2's watch mode, `vhs record` and PM Claude Skills' playground. The page is opened in the pinned Chrome through the run's
#   preview as the person's browser reaches it; what is changed there is in the working copy, and
#   Done completes the run with it.
# Used by: pytest (scripts/run_tests.py collects it). Each is skipped where its entry is not
#   installed or bubblewrap cannot start a sandbox.

from __future__ import annotations

import sys

import pytest

from adapters._shared import page as page_of
from harness.entries import install, registry
from harness.runtime import toolchains
from tests.support import live_page, preview_run


# Returns: The mark that skips a test where entry ``entry_id`` cannot run here.
def _needs(entry_id: str):
    from tests.entries.test_run_entry import _bwrap_works

    ok = sys.platform.startswith("linux") and install.installed(registry.get(entry_id)) \
        is not None and _bwrap_works()
    return pytest.mark.skipif(not ok, reason=f"{entry_id} is not installed here, or no sandbox")


# Returns: What chrome_on needs of a browser: the pinned Node, playwright-core and Chrome of the
#   Slidev installation, or whichever of these entries has them.
def _chrome():
    for i in ("slidev", "motion-canvas", "strudel", "hyperframes"):
        at = install.installed(registry.get(i))
        if at is not None and (at / "node_modules" / "playwright-core").is_dir():
            return at / "node/bin/node", at / "node_modules", at / "browser/chrome-headless-shell"
    pytest.skip("no installation here has playwright-core and Chrome")


@_needs("d2")
def test_d2s_watch_mode_draws_a_diagram_again_as_it_is_saved(tmp_path):
    from adapters.d2_adapter import runner

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.d2").write_text("first -> second\n", encoding="utf-8")
    port = page_of.free(runner.WATCH_PORT)
    with preview_run.serving("d2", "watch", tmp_path, "", port) as page:
        assert page.ports == [port], (page.ports, page.outcome)
        code, html = live_page.ask(page, port, "/", tab=True)
        assert code == 200 and b"/__haskap/bar.js" in html
        with live_page.chrome_on(page, port, *_chrome()) as chrome:
            got = chrome("""
                await page.goto(base + "/");
                await page.waitForSelector("text=second");
                await page.evaluate(async () => {
                  const f = await (await fetch("/__haskap/file?path=a.d2")).json();
                  await fetch("/__haskap/file", { method: "POST", headers: { "X-Haskap": "1" },
                    body: JSON.stringify({ path: "a.d2", text: "first -> third", mark: f.mark }) });
                });
                await page.waitForSelector("text=third");
                """ + live_page.PRESS_DONE + "return true;")
        assert got == {"got": True, "said": []}, got
        live_page.ended(page)
    assert page.outcome.status == "completed", page.outcome
    assert (ws / "a.d2").read_text(encoding="utf-8") == "first -> third"
    assert [p.name for p in ws.iterdir()] == ["a.d2"]
    assert "third" in (tmp_path / "out" / "diagrams" / "a.svg").read_text(encoding="utf-8")


@_needs("marp")
def test_marps_server_shows_a_deck_as_it_is_saved_and_gives_its_other_forms(tmp_path):
    from adapters.marp_adapter import runner

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "talk.md").write_text("---\nmarp: true\n---\n\n# First words\n", encoding="utf-8")
    port = page_of.free(runner.PORT)
    with preview_run.serving("marp", "server", tmp_path, "marp: --html", port) as page:
        # (Its watcher's own port is not offered as a page.)
        assert page.ports == [port], (page.ports, page.outcome)
        code, index = live_page.ask(page, port, "/", tab=True)
        assert code == 200 and b"talk.md" in index and b"/__haskap/bar.js" in index
        for form, magic in (("pdf", b"%PDF"), ("pptx", b"PK"), ("png", b"\x89PNG")):
            code, got = live_page.ask(page, port, f"/talk.md?{form}")
            assert code == 200 and got[:200].find(magic) >= 0, (form, got[:300])
        with live_page.chrome_on(page, port, *_chrome()) as chrome:
            # In "Edit files": the deck's text beside its page, saved with Ctrl+S, and the deck
            # in another tab drawn again by Marp's own watcher.
            got = chrome("""
                const deck = await page.context().newPage();
                await deck.goto(base + "/talk.md");
                await deck.waitForSelector("text=First words");
                await page.goto(base + "/__haskap/edit");
                await page.waitForFunction(() => document.querySelector("#text").value.includes("First"));
                await page.fill("#text", "---\\nmarp: true\\n---\\n\\n# Second words\\n");
                await page.keyboard.press("Control+s");
                await deck.waitForSelector("text=Second words", { timeout: 20000 });
                await page.bringToFront();
                """ + live_page.PRESS_DONE + "return true;")
        assert got == {"got": True, "said": []}, got
        live_page.ended(page)
    assert page.outcome.status == "completed", page.outcome
    assert "# Second words" in (ws / "talk.md").read_text(encoding="utf-8")
    assert [p.name for p in ws.iterdir()] == ["talk.md"]


@_needs("slidev")
def test_slidevs_live_editor_writes_the_deck_and_its_presenter_keeps_step(tmp_path):
    from adapters.slidev_adapter import runner

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "talk.md").write_text("# One\n\nhello\n\n---\n\n# Two\n", encoding="utf-8")
    port = page_of.free(runner.PORT)
    with preview_run.serving("slidev", "live", tmp_path, "deck: talk.md", port) as page:
        assert page.ports == [port], (page.ports, page.outcome)
        with live_page.chrome_on(page, port, *_chrome()) as chrome:
            got = chrome("""
                const show = await page.context().newPage();
                await show.goto(base + "/1");
                await show.waitForSelector("text=hello");
                // Its presenter in one tab moves the audience's tab.
                await page.goto(base + "/presenter/1");
                await page.waitForSelector("text=Next");
                await page.locator('button[title="Go to next slide"]').click();
                await show.waitForURL(/\\/2(\\?|$)/);
                // Its side editor writes the slide.
                await show.goto(base + "/1");
                await show.waitForSelector("text=hello");
                await show.locator('button[title="Show editor"]').click();
                const text = show.locator("textarea").first();
                await text.fill("# One\\n\\nwritten in Slidev");
                await text.press("Control+s");
                await show.locator("p", { hasText: "written in Slidev" }).first().waitFor();
                await page.bringToFront();
                """ + live_page.PRESS_DONE + "return show.url();")
        # (A headless browser refuses Slidev's wish to keep the screen on.)
        assert [s for s in got["said"] if "Wake Lock" not in s] == [], got
        live_page.ended(page)
    assert page.outcome.status == "completed", page.outcome
    assert (ws / "talk.md").read_text(encoding="utf-8") == (
        "# One\n\nwritten in Slidev\n\n---\n\n# Two\n")
    # Nothing Slidev needs only to run is left in the change.
    assert [p.name for p in ws.iterdir()] == ["talk.md"]


@_needs("strudel")
def test_strudels_editor_plays_a_pattern_and_saves_what_is_written(tmp_path):
    from adapters.strudel_adapter import runner

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "pattern.js").write_text('note("c3").s("sine")\n', encoding="utf-8")
    port = page_of.free(runner.PORT)
    with preview_run.serving("strudel", "play", tmp_path, "", port) as page:
        assert page.ports == [port], (page.ports, page.outcome)
        with live_page.chrome_on(page, port, *_chrome()) as chrome:
            # (Its synths play whether or not the web's sound banks are reached.)
            got = chrome("""
                await page.goto(base + "/");
                await page.waitForSelector("#play:not([disabled])", { timeout: 60000 });
                await page.click("#play");
                await page.waitForFunction(() => strudelEditor.repl.scheduler.started);
                await page.locator(".cm-content").click();
                await page.keyboard.press("Control+a");
                await page.keyboard.type('note("c3 e3").s("sawtooth")._pianoroll()');
                await page.keyboard.press("Control+Enter");
                await page.waitForSelector(".cm-content canvas");
                const drawn = () => page.evaluate(() => {
                  const c = document.querySelector(".cm-content canvas");
                  return c.getContext("2d").getImageData(0, 0, c.width, c.height).data.some((v) => v);
                });
                for (let i = 0; i < 50 && !(await drawn()); i++) await page.waitForTimeout(100);
                const got = [await drawn(), await page.evaluate(() =>
                  [getAudioContext().state, typeof xen, typeof loadCsound])];
                """ + live_page.PRESS_DONE + "return got;")
        assert got == {"got": [True, ["running", "function", "function"]], "said": []}, got
        live_page.ended(page)
    assert page.outcome.status == "completed", page.outcome
    assert (ws / "pattern.js").read_text(encoding="utf-8") == (
        'note("c3 e3").s("sawtooth")._pianoroll()')
    assert [p.name for p in ws.iterdir()] == ["pattern.js"]


@_needs("motion-canvas")
def test_motion_canvass_editor_changes_a_project_and_renders_it(tmp_path):
    from adapters.motion_canvas_adapter import runner
    from harness.entries import kinds

    ws = tmp_path / "ws"
    ws.mkdir()
    port = page_of.free(runner.PORT)
    # With no project there, Motion Canvas's own starter is opened.
    with preview_run.serving("motion-canvas", "editor", tmp_path, "", port) as page:
        assert page.ports == [port], (page.ports, page.outcome)
        with live_page.chrome_on(page, port, *_chrome()) as chrome:
            got = chrome("""
                await page.setViewportSize({ width: 1400, height: 900 });
                await page.goto(base + "/");
                await page.waitForSelector("#render");
                // Its size and its exporter, set as the person sets them.
                const sizes = page.locator("label", { hasText: "resolution" }).locator("..").locator("input");
                await sizes.nth(0).fill("320");
                await sizes.nth(0).press("Enter");
                await sizes.nth(1).fill("180");
                await sizes.nth(1).press("Enter");
                await page.locator("label", { hasText: "exporter" }).locator("..").locator("select")
                  .selectOption({ label: "Video (FFmpeg)" });
                await page.waitForTimeout(500);
                await page.click("#render");
                await page.waitForSelector('#render[data-rendering="true"]');
                await page.waitForSelector('#render:not([data-rendering="true"])', { timeout: 120000 });
                """ + live_page.PRESS_DONE + "return true;")
        assert got == {"got": True, "said": []}, got
        live_page.ended(page)
    assert page.outcome.status == "completed", page.outcome
    meta = (ws / "motion" / "src" / "project.meta").read_text(encoding="utf-8")
    assert '"x": 320' in meta and '"y": 180' in meta and "ffmpeg" in meta
    video = next(o for o in page.outcome.outputs if o.name == "video")
    assert kinds.check_file("video", video.path) == ""
    # The link to the installed packages is gone with the run.
    assert not (ws / "motion" / "node_modules").is_symlink()
    assert sorted(p.name for p in (ws / "motion").iterdir()) == [
        "package.json", "public", "src", "tsconfig.json"]


@_needs("hyperframes")
def test_hyperframes_studio_writes_the_composition(tmp_path):
    from adapters.hyperframes_adapter import runner

    ws = tmp_path / "ws"
    ws.mkdir()
    port = page_of.free(runner.PORT)
    with preview_run.serving("hyperframes", "studio", tmp_path, "", port) as page:
        assert page.ports == [port], (page.ports, page.outcome)
        with live_page.chrome_on(page, port, *_chrome()) as chrome:
            got = chrome("""
                await page.setViewportSize({ width: 1400, height: 900 });
                await page.goto(base + "/");
                const clip = page.getByRole("button", { name: /^Title, 0.0 to 10.0/ });
                await clip.waitFor({ timeout: 60000 });
                await clip.click();
                // The title's text, in the Studio's inspector.
                const text = page.locator("textarea").filter({ hasText: /^Title$/ }).first();
                await text.fill("Haskap berries");
                await page.keyboard.press("Tab");
                await page.waitForFunction(async () => (await (await fetch(
                  "/api/projects/video/files/index.html")).text()).includes("Haskap berries"));
                """ + live_page.PRESS_DONE + "return true;")
        assert got == {"got": True, "said": []}, got
        live_page.ended(page)
    assert page.outcome.status == "completed", page.outcome
    html = (ws / "video" / "index.html").read_text(encoding="utf-8")
    assert "Haskap berries" in html and 'data-composition-id="main"' in html
    # What the Studio drew only for itself is not in the change.
    assert not (ws / "video" / ".thumbnails").exists()
    assert not (ws / "video" / ".hyperframes" / "preview").exists()


@_needs("vhs")
def test_vhs_record_writes_what_is_typed_as_a_tape(tmp_path):
    from adapters._shared import terminal
    from tests.entries.test_mini_swe_agent_adapter import terminal_session

    if toolchains.ttyd() is None:
        pytest.skip("the terminal's page (ttyd) is not installed here")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "recording.tape").write_text("# mine", encoding="utf-8")
    with preview_run.serving("vhs", "record", tmp_path, "", terminal.PORT) as page:
        assert page.ports == [terminal.PORT], (page.ports, page.outcome)
        drawn = terminal_session(page, terminal.PORT, seconds=8.0, keys=(
            (1.5, b"echo haskap berries"), (3.0, b"\r"), (5.0, b"exit\r")))
        assert b"haskap berries" in drawn, drawn[-2000:]
        page.run.join(60)
        assert not page.run.is_alive()
    assert page.outcome.status == "completed", page.outcome
    assert (ws / "recording.tape").read_text(encoding="utf-8") == "# mine"
    tape = (ws / "recording-2.tape").read_text(encoding="utf-8")
    assert 'Type "echo haskap berries"' in tape and "Enter" in tape and "Sleep" in tape, tape
    assert "exit" not in tape
    assert sorted(p.name for p in ws.iterdir()) == ["recording-2.tape", "recording.tape"]


# Its playground, a skill tried there on the person's own Ollama (a stand-in, which the browser asks
# itself), a skill of the person's own written in "Edit files" and served beside its own, and a
# review session kept for the next time. Its analytics are off and it leaves nothing in the browser.
@_needs("pm-claude-skills")
def test_pm_claude_skills_playground_opens_with_your_own_skills(tmp_path, monkeypatch):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from adapters.pm_claude_skills_adapter import runner
    from harness.entries import homes

    asked = []

    class Ollama(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_OPTIONS(self):
            self._answer(b"")

        def do_POST(self):
            asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self._answer(b'data: {"choices": [{"delta": {"content": "OLLAMAWORDS"}}]}\n\ndata: [DONE]\n\n')

        def _answer(self, body):
            self.send_response(200)
            for k, v in (("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Headers", "*"),
                         ("Content-Type", "text/event-stream"), ("Content-Length", str(len(body)))):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Ollama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    mine = tmp_path / "ws/our-skills/house-style/SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("---\nname: house-style\ndescription: Our house style.\n---\nWrite short.\n")
    port = page_of.free(runner.PORT)
    with preview_run.serving("pm-claude-skills", "library", tmp_path,
                             "pm-skills: --private our-skills", port) as page:
        assert page.ports == [port], (page.ports, page.outcome)
        got = json.loads(live_page.ask(page, port, "/v1/search?q=house-style")[1])
        assert got["matches"][0]["source"] == "private", got
        made = json.loads(live_page.ask(page, port, "/v1/sessions", {"title": "Referral PRD"})[1])
        live_page.save(page, port, "our-skills/house-style/SKILL.md", mine.read_text() + "And plain.\n")
        with live_page.chrome_on(page, port, *_chrome()) as chrome:
            got = chrome("""
                const out = [];
                page.on("request", (r) => out.push(new URL(r.url()).hostname));
                await page.addInitScript(() => {
                  localStorage.setItem("pm_provider", "ollama");
                  localStorage.setItem("pm_tour_done", "1");
                  localStorage.setItem("ollama_base_url", "http://127.0.0.1:OLLAMA_PORT");
                });
                await page.goto(base + "/?skill=prd-template");
                await page.waitForSelector("#inputForm textarea, #inputForm input");
                await page.evaluate(() => document.querySelectorAll("#inputForm textarea, #inputForm input")
                  .forEach((f) => { f.value = "a referral program"; }));
                await page.click("#runBtn");
                await page.waitForFunction(() => document.querySelector("#output").textContent.includes("OLLAMAWORDS"));
                const kept = await page.evaluate(async () => (await navigator.serviceWorker.getRegistrations()).length);
                await page.goto(base + "SESSION_URL");
                await page.waitForSelector("text=Referral PRD");
                await page.goto(base + "/__haskap/edit");
                """.replace("OLLAMA_PORT", str(srv.server_address[1])).replace("SESSION_URL", made["url"])
                         + live_page.PRESS_DONE + "return [kept, [...new Set(out)]];")
        live_page.ended(page)
    srv.shutdown()
    kept, hosts = got["got"]
    assert kept == 0 and got["said"] == [], got
    assert not [h for h in hosts if "goatcounter" in h or "zgo.at" in h], hosts
    assert "a referral program" in json.dumps(asked[0])
    assert page.outcome.status == "completed", page.outcome
    sessions = homes.home("pm-claude-skills") / runner.KEPT / "sessions"
    assert [p.stem for p in sessions.glob("*.json")] == [made["id"]]
    assert [p.name for p in (tmp_path / "ws").iterdir()] == ["our-skills"]
    assert mine.read_text().endswith("And plain.\n")
