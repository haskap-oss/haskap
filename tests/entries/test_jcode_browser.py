# tests/entries/test_jcode_browser.py
# Purpose: Tests jcode's browser tool on the browser Haskap runs for the run (adapters/
#   jcode_adapter/shim/haskap_jcode_browser.mjs): the pinned jcode, in its jail, opens and works
#   the pages of a stand-in site through the relay, with Browser Agent Bridge's own pinned scripts.
# Used by: pytest.

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.entries import homes, registry
from harness.runtime import browser_relay
from tests.support import grant_probe, jcode_world
from tests.support.jcode_world import ScriptedModel

PAGES = {
    "/": "<title>Shop</title><h1>Stand-in shop</h1><a href='/form'>To the form</a>"
         "<button onclick=\"document.querySelector('h1').textContent='Pressed'\">Press me</button>"
         "<iframe src='/frame'></iframe><a href='/list.csv' download>Get the list</a>",
    "/frame": "<h2>In a frame</h2>",
    "/form": "<title>Form</title><h1>Form</h1><form method=post action='/sent'><input name=who>"
             "<input type=file name=f onchange=\"document.title=this.files[0].name+' '"
             "+this.files[0].size\"><button>Send it</button></form>",
    "/login": "<h1>Sign in</h1><form method=post action='/sent'><input type=password name=pw>"
              "<button>Sign in now</button></form>",
}


# The stand-in site; ``sent`` keeps what forms sent it.
class Site(BaseHTTPRequestHandler):
    sent: list = []  # noqa: RUF012 - emptied by each test

    def do_GET(self):
        csv = self.path == "/list.csv"
        self.send_response(200 if csv or self.path in PAGES else 404)
        self.send_header("Content-Type", "text/csv" if csv else "text/html")
        if csv:
            self.send_header("Content-Disposition", "attachment; filename=list.csv")
        self.end_headers()
        self.wfile.write(b"a,b\n1,2\n" if csv else PAGES.get(self.path, "none").encode())

    def do_POST(self):
        Site.sent.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<h1>Thank you</h1>")

    def log_message(self, *a):
        pass


@pytest.fixture
def site():
    Site.sent = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


# The bridge's scripts are its project's at one commit, and it starts only on a run's browser.
def test_it_needs_haskaps_browser_and_pins_the_bridges_scripts():
    m = registry.get("jcode").manifest
    assert "browser" in m.sandbox.needs
    bridge = [d for d in m.install.data if d.to.startswith("bridge/")]
    assert {d.to for d in bridge} == {"bridge/background.js", "bridge/content.js",
                                      "bridge/manifest.json", "bridge/LICENSE"}
    assert all("/b8b0c146bae4e547b227cca3862df511b43ceabe/" in d.url for d in bridge)
    assert set(m.install.extra) == set(m.platforms)


@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_its_browser_tool_works_in_the_runs_own_browser(tmp_path, monkeypatch, site):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "home" / i)
    said: dict[str, str] = {}

    # Returns: The step ``name``: the browser tool with ``args``, the result before it kept.
    def act(name, **args):
        def step(results):
            if results:
                said[last[0]] = results[-1]
            last[0] = name
            return "browser", args
        return step

    # Opens the file the list was saved as, with its shell.
    def read_download(results):
        said[last[0]] = results[-1]
        last[0] = "cat"
        path = json.loads(results[-1][results[-1].index("{"):])["downloads"][0]["filename"]
        return "bash", {"command": f"cat '{path}'; echo x >> '{path}' || echo kept", "intent": "x"}

    def probe(results):
        said[last[0]] = results[-1]
        return "bash", {"command": grant_probe.command() + " > probe.txt", "intent": "x"}

    last = [""]
    ScriptedModel.scripts = {"SHOP TASK": [
        act("status", action="status"),
        act("open", action="open", url=site + "/"),
        act("click", action="click", text="Press me"),
        act("read", action="get_content", format="text"),
        act("frames", action="list_frames"),
        act("shot", action="screenshot"),
        act("get", action="click", text="Get the list"),
        act("eval", action="eval", script="return 6 * 7"),
        act("downloads", action="provider_command", provider_action="listDownloads"),
        read_download,
        act("form", action="open", url=site + "/form"),
        act("type", action="type", selector="[name=who]", text="Ann"),
        act("upload", action="upload", selector="[name=f]", path="notes.txt"),
        act("title", action="eval", script="return document.title"),
        act("send", action="eval", script="document.forms[0].enctype='multipart/form-data';"
                                          "document.forms[0].submit(); return 1"),
        act("parallel", action="provider_command", provider_action="parallel", params={
            "branches": [{"url": site + p, "commands": [
                {"action": "getContent", "params": {"format": "text"}}]} for p in ("/", "/form")]}),
        act("refused", action="open", url="file:///etc/passwd"),
        probe,
        ("text", "Done.")]}
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "notes.txt").write_text("notes", encoding="utf-8")
    outcome = jcode_world.run(tmp_path, "SHOP TASK\n")
    assert outcome.status == "completed", outcome
    assert "Stand-in shop" in said["open"], said
    assert "Pressed" in said["read"] and "In a frame" not in said["read"]
    assert "/frame" in said["frames"]
    assert "42" in said["eval"]
    assert "list.csv" in said["downloads"]
    # What it downloaded, read by its shell where the run's check knows it, never changed.
    assert "a,b\n1,2\n" in said["cat"] and "kept" in said["cat"], said["cat"]
    assert "notes.txt 5" in said["title"]
    assert "Ann" in Site.sent[0] and "notes.txt" in Site.sent[0]
    assert "Stand-in shop" in said["parallel"] and "Form" in said["parallel"]
    assert "only http and https pages" in said["refused"]
    # The picture it took reached its model as one.
    assert "image" in json.dumps(ScriptedModel.seen[-1]["body"]["messages"]).lower()
    # The run's grant is not found from a command, its browser's processes included.
    assert grant_probe.found((tmp_path / "ws" / "probe.txt").read_text("utf-8")) == "none"
    # Each page through the relay, counted and recorded.
    rows = browser_relay.rows(tmp_path / "record" / browser_relay.RECORD)
    opened = [r["url"] for r in rows if r["kind"] == "page" and r["status"] == "opened"]
    assert opened[0] == site + "/" and site + "/form" in opened
    # Its commands went through the kernel's check, and are what its step is seen by.
    rule = next(r for r in registry.get("jcode").manifest.signals.rules if r.step == "browser")
    audit = (tmp_path / "record" / "execve-audit.jsonl").read_text(encoding="utf-8")
    ran = [" ".join(json.loads(ln).get("argv") or []) for ln in audit.splitlines() if ln.strip()]
    assert any(re.search(rule.command, x) for x in ran), ran[:20]
    print(json.dumps(said, indent=1)[:6000])
