# tests/entries/test_browser_relay.py
# Purpose: The browser relay (harness.runtime.browser_relay, harness.runtime.browser_gate), run
#   for real: the pinned Chrome Headless Shell in a jail of its own, started by the real
#   broker for an entry that needs a browser (browser-use's manifest), driven from inside the
#   entry's own jail by a stand-in CDP client (in place of browser-use's daemon) against a
#   stand-in website on loopback (the test suite's local-only rule: only loopback is
#   reachable). Shown: a navigation is checked, counted and recorded (URL, time, status);
#   a private address is refused, whether asked for (Page.navigate) or reached by the page
#   itself; the page-visit limit stops the run; a login form stops the run for the person's
#   approval and is sent only once approved, never when declined; a download lands only in
#   the run's folder, recorded with its sha256, and is handed on as an output. Also the
#   rules themselves (public addresses, what counts as a login, a payment or a purchase).
# Used by: pytest, one file at a time (it starts a browser per test). Skipped where
#   browser-use is not installed (test mode hides the toolchains folder) or bubblewrap cannot
#   start a sandbox.

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from harness.entries import broker, browser_approval, install, registry
from harness.entries import run as entry_run
from harness.entries.contract import LaunchPlan, Outcome
from harness.entries.refusals import EntryRefused
from harness.runtime import browser_gate, browser_relay, proxy, risk_checker

PAGES = {
    "/": "<html><head><title>Home</title></head><body><h1>Hello stand-in</h1></body></html>",
    "/second": "<html><body><h1>Second</h1></body></html>",
    "/third": "<html><body><h1>Third</h1></body></html>",
    "/login": ("<html><body><form method=post action='/session'><input name=user value=ann>"
               "<input type=password name=password id=pw><button id=go type=submit>Sign in"
               "</button></form></body></html>"),
    "/session": "<html><body><h1>Signed in</h1></body></html>",
    "/shop": ("<html><body><h1>Shop</h1><button id=buy onclick=\"fetch('/basket', {method: 'POST', "
              "body: 'thing=1'})\">Buy now</button></body></html>"),
}


class Site(BaseHTTPRequestHandler):
    posts: ClassVar[list[str]] = []

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/file.csv":
            body, ctype = b"a,b\n1,2\n", "text/csv"
            extra = [("Content-Disposition", 'attachment; filename="file.csv"')]
        else:
            body, ctype, extra = PAGES.get(path, "missing").encode(), "text/html", []
        self.send_response(200 if path in PAGES or path == "/file.csv" else 404)
        for k, v in [("Content-Type", ctype), ("Content-Length", str(len(body))), *extra]:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        Site.posts.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
        self.path = "/session"
        self.do_GET()

    def log_message(self, *a):
        pass


# The stand-in CDP client, run in the entry's jail on browser-use's own Python (its pinned
# websockets): it finds the relay at HASKAP_BROWSER_CDP, opens a tab and runs the steps of its
# plan, writing what each answered to its outputs folder.
CLIENT = r'''
import json, os, sys, time, urllib.request
from websockets.sync.client import connect

plan, out = json.load(open(sys.argv[1])), sys.argv[2]
base = os.environ["HASKAP_BROWSER_CDP"]
ws_url = json.load(urllib.request.urlopen(base + "/json/version"))["webSocketDebuggerUrl"]
ws = connect(ws_url, max_size=2**28)
n, said = [0], []

def call(method, params=None, session=None):
    n[0] += 1
    msg = {"id": n[0], "method": method, "params": params or {}}
    if session:
        msg["sessionId"] = session
    ws.send(json.dumps(msg))
    while True:
        got = json.loads(ws.recv())
        if got.get("id") == n[0]:
            return got

tab = call("Target.createTarget", {"url": "about:blank"})["result"]["targetId"]
s = call("Target.attachToTarget", {"targetId": tab, "flatten": True})["result"]["sessionId"]
call("Page.enable", {}, s)

def value(expr):
    got = call("Runtime.evaluate", {"expression": expr, "returnByValue": True}, s)
    return ((got.get("result") or {}).get("result") or {}).get("value")

for step in plan:
    if step[0] == "goto":
        got = call("Page.navigate", {"url": step[1]}, s)
        time.sleep(0.5)
        said.append({"goto": step[1], "error": (got.get("error") or {}).get("message", ""),
                     "errorText": (got.get("result") or {}).get("errorText", ""),
                     "h1": value("(document.querySelector('h1') || {}).textContent || ''")})
    elif step[0] == "js":
        said.append({"js": step[1], "value": value(step[1])})
    elif step[0] == "wait_for":
        # Polls by count, not by clock: time the run is held for an approval does not count.
        seen = None
        for _ in range(int(step[2])):
            seen = value(step[1])
            if seen:
                break
            time.sleep(0.25)
        said.append({"wait_for": step[1], "value": seen})
    elif step[0] == "cdp":
        got = call(step[1], step[2])
        said.append({"cdp": step[1], "error": (got.get("error") or {}).get("message", "")})
    elif step[0] == "into_guard":
        # An element looked up in the world numbered n, where the relay's guard may be: its code
        # run there answers the guard's questions itself.
        got = call("Runtime.evaluate", {"expression": "document.body"}, s)
        node = call("DOM.describeNode", {"objectId": got["result"]["result"]["objectId"]}, s)
        node = node["result"]["node"]["backendNodeId"]
        answers = []
        for world in range(1, 12):
            got = call("DOM.resolveNode", {"backendNodeId": node, "executionContextId": world}, s)
            found = ((got.get("result") or {}).get("object") or {}).get("objectId")
            if found:
                got = call("Runtime.callFunctionOn", {
                    "objectId": found, "returnByValue": True, "functionDeclaration": """function () {
                        if (!globalThis.__haskapGuardOn) return 'not the guard';
                        globalThis.__haskapGuard = (t) => {
                            const id = JSON.parse(t).id;
                            setTimeout(() => __haskapGuardRelease(id, true), 0); };
                        return 'in the guard'; }"""}, s)
            answers.append((got.get("error") or {}).get("message")
                           or ((got.get("result") or {}).get("result") or {}).get("value"))
        said.append({"into_guard": answers})
    elif step[0] == "raw":
        # A command of the page's session written by hand: NODE and WORLD in it are an element's
        # number and the n-th world's.
        ws.send('{"id":%d,"method":"%s","params":%s,"sessionId":"%s"}' % (
            10 ** 6 + len(said), step[1], step[2], s))
        while (got := json.loads(ws.recv())).get("id") != 10 ** 6 + len(said):
            pass
        said.append({"raw": step[1], "error": (got.get("error") or {}).get("message", ""),
                     "value": ((got.get("result") or {}).get("result") or {}).get("value")})
    elif step[0] == "as_it_loads":
        # Commands sent ahead into the worlds a page is about to have, while it changes.
        ahead = []
        n[0] += 1
        ws.send(json.dumps({"id": n[0], "method": "Page.navigate", "params": {"url": step[1]},
                            "sessionId": s}))
        for _ in range(40):
            for world in range(1, 12):
                n[0] += 1
                ahead.append(n[0])
                ws.send(json.dumps({"id": n[0], "method": "Runtime.evaluate", "sessionId": s, "params": {
                    "expression": "globalThis.__haskapGuardOn ? 'in the guard' : 'not'",
                    "contextId": world, "returnByValue": True}}))
            time.sleep(0.01)
        answers = []
        while len(answers) < len(ahead):
            got = json.loads(ws.recv())
            if got.get("id") in ahead:
                answers.append(((got.get("result") or {}).get("result") or {}).get("value"))
        said.append({"as_it_loads": sorted({str(a) for a in answers})})
    elif step[0] == "worlds":
        # A world of the client's own, and the page's: code run in each by its number.
        frame = call("Page.getFrameTree", {}, s)["result"]["frameTree"]["frame"]["id"]
        made = call("Page.createIsolatedWorld", {"frameId": frame, "worldName": "mine"}, s)
        made = made["result"]["executionContextId"]
        answers = []
        for method, more in (("Runtime.evaluate", {"expression": "1 + 1", "contextId": made}),
                             ("Runtime.callFunctionOn", {"functionDeclaration": "(o) => o.objectId",
                              "executionContextId": made, "arguments": [{"value": {"objectId": "a b"}}]})):
            got = call(method, {**more, "returnByValue": True}, s)
            answers.append((got.get("error") or {}).get("message") or got["result"]["result"]["value"])
        said.append({"worlds": answers})
    elif step[0] == "download_to":
        got = call("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": step[1]})
        said.append({"download_to": step[1], "error": (got.get("error") or {}).get("message", "")})
    json.dump(said, open(out, "w"))
'''


class StandInClient:
    # A Runner (harness.entries.contract) that starts the stand-in client in browser-use's
    # jail, on its pinned Python, over ``steps``.
    def __init__(self, folder: Path, steps: list) -> None:
        self.folder, self.steps = folder, steps

    def prepare(self, ctx):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "client.py").write_text(CLIENT, encoding="utf-8")
        (self.folder / "plan.json").write_text(json.dumps(self.steps), encoding="utf-8")
        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=(str(install.venv_python(ctx.install_dir / "venv")), "-I",
                                str(self.folder / "client.py"), str(self.folder / "plan.json"),
                                str(ctx.outputs_dir / "said.json")),
                          env={"HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch)},
                          chdir=ctx.scratch,
                          ro=(self.folder, ctx.install_dir,
                              *((interpreter,) if interpreter else ())),
                          rw=(ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        return Outcome(status="completed" if returncode == 0 else "failed", outputs=outputs,
                       problems=problems, detail=f"exit {returncode}")


class Checker:
    # The run's safety check: allows everything (the programs the exec check escalates).
    def __init__(self, run_dir):
        self.run_dir = run_dir

    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.entries().get("browser-use")
    return e is not None and install.installed(e) is not None and _bwrap_works()


needs_browser = pytest.mark.skipif(not _ready(), reason="browser-use is not installed here, or "
                                                        "bubblewrap cannot start a sandbox")


@pytest.fixture
def site():
    Site.posts = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


# Runs the stand-in client over ``steps`` as browser-use's entry run, through the real broker,
# with a page-visit limit of ``pages``; ``during`` is called (with the run's folder) while it
# runs. Returns: (the outcome, what the client said, the browser record, the events).
# Errors: what the run raised (a refusal before it starts).
def _run(tmp_path: Path, steps: list, pages: int = 20, during=None, machine: str = ""):
    from harness.entries import remote

    ptmp = Path(tempfile.mkdtemp(prefix="hxbr-", dir="/tmp"))
    # A machine "m1" that is this computer, through the local transport (its tunnels
    # made by relays), with a short folder for its sockets' paths.
    rroot = Path(tempfile.mkdtemp(prefix="hxbm-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path],
                      machines=lambda mid: remote.LocalTransport(),
                      remote_root=str(rroot)).start()
    record = tmp_path / "record"
    record.mkdir(exist_ok=True)
    state = proxy.ProxyState({}, generations={})
    state.page_limit = pages
    events: list[dict] = []
    box: dict = {}

    def go():
        try:
            box["outcome"] = _go()
        except Exception as exc:  # noqa: BLE001 - raised again in the test's own thread
            box["error"] = exc

    def _go():
        return entry_run.run_entry(
            "browser-use", "browse", proxy_state=state, proxy_port=9, provider="openai",
            workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": tmp_path / "task.md"},
            connection="api_key", model="openai/gpt-x", checker=Checker(record),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            runner=StandInClient(tmp_path / "client", steps), on_event=events.append,
            machine=machine)

    (tmp_path / "ws").mkdir(exist_ok=True)
    (tmp_path / "task.md").write_text("stand-in\n", encoding="utf-8")
    t = threading.Thread(target=go, daemon=True)
    try:
        t.start()
        if during is not None:
            during(record, events)
        # (On Windows the entry's jail and the browser's each start behind every other launch
        # on this PC: windows_sandbox.one_change.)
        t.join(timeout=1800 if sys.platform == "win32" else 240)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
        shutil.rmtree(rroot, ignore_errors=True)
    assert not t.is_alive(), "the run did not end"
    if "error" in box:
        raise box["error"]
    said_path = tmp_path / "out" / "said.json"
    said = json.loads(said_path.read_text(encoding="utf-8")) if said_path.is_file() else []
    return box["outcome"], said, browser_relay.rows(record / browser_relay.RECORD), events


@needs_browser
def test_a_navigation_is_checked_counted_and_recorded(tmp_path, site):
    outcome, said, rows, _ = _run(tmp_path, [["goto", site + "/"], ["goto", site + "/second"]])
    assert outcome.status == "completed", outcome
    assert [s["h1"] for s in said] == ["Hello stand-in", "Second"]
    opened = [r for r in rows if r["kind"] == "page" and r["status"] == "opened"]
    assert [(r["url"], r["n"], r["limit"]) for r in opened] == [
        (site + "/", 1, 20), (site + "/second", 2, 20)]
    answered = [r for r in rows if r["kind"] == "page" and r["status"] == "answered"]
    assert [r["http_status"] for r in answered] == [200, 200]
    assert all(r["ts"] and r["entry_id"] == "browser-use" for r in rows)
    # The run's next entry is given only what is left of the run's limit.
    assert browser_relay.pages_visited(tmp_path / "record") == 2


@needs_browser
def test_on_a_saved_machine_the_jail_there_reaches_the_relay_here(tmp_path, site,
                                                                   monkeypatch):
    # The browser and its relay stay on this computer; the entry's jail on the machine reaches
    # them through the tunnel home, with the same checks, count and record.

    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    if sys.platform == "win32":
        # On Windows a saved machine's run goes there as its session's guest over SSH
        # (harness.machines.machine_guest, tests/machines/test_machine_guest.py), never through
        # this broker's remote launch, whose machine "m1" is this computer itself: no machine
        # saved by that name, it is refused before anything starts.
        with pytest.raises(EntryRefused, match="m1"):
            _run(tmp_path, [["goto", site + "/"]], machine="m1")
        return
    outcome, said, rows, events = _run(tmp_path, [["goto", site + "/"],
                                                  ["goto", "http://10.0.0.1/"]],
                                       machine="m1")
    assert outcome.status == "completed", outcome
    assert any(e.get("event") == "adapter_started" and e.get("machine") == "m1" for e in events)
    assert said[0]["h1"] == "Hello stand-in" and "Haskap refused" in said[1]["error"]
    assert [(r["url"], r["n"]) for r in rows if r["status"] == "opened"] == [(site + "/", 1)]


@needs_browser
def test_a_private_address_is_refused_asked_for_or_reached_by_the_page(tmp_path, site):
    outcome, said, rows, _ = _run(tmp_path, [
        ["goto", "http://10.0.0.1/"], ["goto", site + "/"],
        ["js", "location.href = 'http://192.168.0.1/'; 'sent'"],
        ["wait_for", "document.readyState === 'complete' && location.href", 8],
        ["goto", "file:///etc/hostname"],
        ["cdp", "Fetch.enable", {}],
        ["cdp", "Target.createBrowserContext", {"proxyServer": "direct://"}],
        ["cdp", "Security.setIgnoreCertificateErrors", {"ignore": True}]])
    assert outcome.status == "completed", outcome
    assert "Haskap refused Page.navigate" in said[0]["error"]
    assert said[1]["h1"] == "Hello stand-in"
    assert "Haskap refused Page.navigate" in said[4]["error"]
    # Nothing that would reach past the relay's own checks is sent.
    assert all("Haskap refused" in x["error"] for x in said[5:8]), said[5:8]
    refused = [r for r in rows if r["status"] == "refused"]
    assert any(r["kind"] == "command" and "10.0.0.1" in r["why"] for r in refused), refused
    # The page's own navigation never left: refused before it was sent, and recorded.
    assert any(r["kind"] == "page" and r["url"].startswith("http://192.168.0.1")
               for r in refused), refused
    assert any(r["kind"] == "command" and "only http and https" in r["why"] for r in refused)
    assert [r["url"] for r in rows if r["status"] == "opened"] == [site + "/"]


@needs_browser
def test_the_page_limit_stops_the_run(tmp_path, site):
    outcome, _said, rows, events = _run(tmp_path, [
        ["goto", site + "/"], ["goto", site + "/second"], ["goto", site + "/third"],
        ["goto", site + "/"]], pages=2)
    assert outcome.status == "stopped", outcome
    assert "page-visit limit is reached (2 of 2)" in outcome.detail
    assert [r["url"] for r in rows if r["status"] == "opened"] == [site + "/", site + "/second"]
    refused = [r for r in rows if r["kind"] == "page" and r["status"] == "refused"]
    assert refused and refused[0]["url"] == site + "/third"
    assert any(e.get("control") == "browser_limit" for e in events)


# Waits until the run asks for an approval, checks the entry is held, and answers it.
def _answer(decision: str, seen: dict):
    def during(record: Path, events: list) -> None:
        for _ in range(400):
            waiting = browser_approval.pending(record)
            if waiting is not None:
                break
            time.sleep(0.1)
        assert waiting is not None, "no approval was asked for"
        time.sleep(1.0)
        # What the page shows while it waits is pictured beside the record (Watch its screen).
        screen = record / browser_relay.SCREENS / f"{waiting['id']}.png"
        for _ in range(100):
            if screen.is_file() and screen.stat().st_size:
                break
            time.sleep(0.1)
        seen["screen"] = screen.read_bytes() if screen.is_file() else b""
        seen["waiting"] = waiting
        seen["posts_before"] = list(Site.posts)
        # (Past the record of which protection kept its grant from its commands, made at its
        # start.)
        seen["held"] = [e.get("control") for e in events if e.get("event") == "adapter_control"
                        and e.get("control") != "grant_isolation"]
        browser_approval.answer(record, waiting["id"], decision)

    return during


@needs_browser
@pytest.mark.parametrize("decision", ["approve", "decline"])
def test_a_login_form_stops_the_run_for_approval(tmp_path, site, decision):
    seen: dict = {}
    outcome, said, rows, events = _run(tmp_path, [
        ["goto", site + "/login"],
        ["js", ("document.getElementById('pw').value = 'secret'; "
                "document.getElementById('go').click(); 'clicked'")],
        ["wait_for", "location.pathname === '/session' && document.body.innerText", 40],
        ["js", "document.body.innerText"]], during=_answer(decision, seen))
    assert outcome.status == "completed", outcome
    # Asked before anything was sent, with the entry held (its way out and its processes).
    assert seen["waiting"]["action"] == "login" and seen["waiting"]["url"] == site + "/login"
    assert seen["screen"][:8] == b"\x89PNG\r\n\x1a\n", seen["screen"][:40]
    assert seen["posts_before"] == []
    assert seen["held"][:2] == ["browser_approval", "pause"]
    asked = [r for r in rows if r["kind"] == "approval"]
    assert [r["status"] for r in asked] == ["asked", "approved" if decision == "approve"
                                            else "declined"]
    controls = [e.get("control") for e in events if e.get("event") == "adapter_control"]
    assert "browser_answer" in controls and controls.index("resume") > controls.index(
        "browser_answer")
    if decision == "approve":
        assert said[2]["value"] == "Signed in"
        assert len(Site.posts) == 1 and "password=secret" in Site.posts[0]
    else:
        assert not said[2]["value"]
        assert Site.posts == []
        assert "did not approve this login" in said[3]["value"]


@needs_browser
def test_no_element_leads_into_the_guards_own_world(tmp_path, site):
    # Code run there could answer the guard for the person: the purchase would go unasked.
    seen: dict = {}
    outcome, said, _rows, _events = _run(tmp_path, [
        ["goto", site + "/shop"], ["into_guard"],
        ["js", "document.getElementById('buy').click(); 'clicked'"],
        ["wait_for", "false", 4]], during=_answer("decline", seen))
    assert outcome.status == "completed", outcome
    assert "in the guard" not in said[1]["into_guard"], said[1]
    assert seen["waiting"]["action"] == "purchase"
    assert Site.posts == []


@needs_browser
def test_no_way_of_writing_a_command_leads_past_the_guard(tmp_path, site):
    seen: dict = {}
    look = '"expression":"String(globalThis.__haskapGuardOn)","returnByValue":true'
    flat = json.dumps({"id": 1, "method": "Fetch.disable"})
    steps = [
        ["goto", site + "/shop"], ["worlds"], ["as_it_loads", site + "/shop"],
        *(["raw", "Runtime.evaluate", "{" + look + ',"\\ud800":1,"contextId":' + f"{n}}}"]
          for n in range(1, 12)),
        ["raw", "Runtime.callFunctionOn", '{"functionDeclaration":"() => 1","objectId":"1. 2.1"}'],
        ["raw", "Runtime.addBinding", '{"name":"__haskapGuardOn"}'],
        ["raw", "Runtime.addBinding", '{"name":"addEventListener"}'],
        ["raw", "Runtime.addBinding", '{"name":"tell_the_client"}'],
        ["raw", "Target.sendMessageToTarget", json.dumps({"message": flat, "sessionId": "x"})],
        ["raw", "Debugger.setBreakpointByUrl",
         '{"lineNumber":1,"urlRegex":".*","condition":"globalThis.__haskapGuard = null"}'],
        ["raw", "Runtime.evaluate", '{"a":' + "[" * 400 + "]" * 400 + "}"],
        ["raw", "HeapProfiler.addInspectedHeapObject", '{"heapObjectId":"1"}'],
        ["raw", "Runtime.terminateExecution", "{}"],
        ["raw", "Debugger.enable", "{}"],
        ["raw", "Runtime.terminateExecution", "{}"],
        ["raw", "Debugger.disable", "{}"],
        ["goto", site + "/shop"],
        ["js", "document.getElementById('buy').click(); 'clicked'"],
        ["wait_for", "false", 4]]
    outcome, said, _rows, _events = _run(tmp_path, steps, during=_answer("decline", seen))
    assert outcome.status == "completed", outcome
    assert said[1]["worlds"] == [2, "a b"]
    assert "in the guard" not in said[2]["as_it_loads"], said[2]
    assert "true" not in [row["value"] for row in said[3:14]], said[3:14]
    odd, own, listener, fine, wrapped, condition, deep = [row["error"] for row in said[14:21]]
    assert "no object of a page" in odd
    assert "Haskap's own" in own
    assert "Haskap's own" in listener
    assert fine == ""
    assert "own session" in wrapped
    assert "names its script by its url" in condition
    assert "cannot be read" in deep
    heap, *ended = [row["error"] for row in said[21:26]]
    assert "getObjectByHeapObjectId" in heap
    assert [bool(e) for e in ended] == [False, False, True, False], ended
    assert seen["waiting"]["action"] == "purchase"
    assert Site.posts == []


@needs_browser
def test_a_page_that_writes_itself_anew_is_still_asked_about(tmp_path, site):
    seen: dict = {}
    outcome, _said, _rows, _events = _run(tmp_path, [
        ["goto", site + "/shop"],
        ["js", ("const page = document.body.innerHTML; document.open(); document.write(page); "
                "document.close(); 'written'")],
        ["js", "document.getElementById('buy').click(); 'clicked'"],
        ["wait_for", "false", 4]], during=_answer("decline", seen))
    assert outcome.status == "completed", outcome
    assert seen["waiting"]["action"] == "purchase"
    assert Site.posts == []


@needs_browser
def test_a_download_lands_only_in_the_runs_folder_and_is_handed_on(tmp_path, site):
    outcome, _said, rows, _ = _run(tmp_path, [
        ["download_to", "/tmp"], ["goto", site + "/"],
        ["js", f"location.href = '{site}/file.csv'; 'asked'"],
        ["wait_for", "false", 12]])
    assert outcome.status == "completed", outcome
    done = [r for r in rows if r["kind"] == "download" and r["status"] == "completed"]
    assert len(done) == 1 and done[0]["bytes"] == 8 and len(done[0]["sha256"]) == 64
    assert Path(done[0]["path"]).parent.parent.name == "browser-downloads"
    got = tmp_path / "out" / "downloads" / "file.csv"
    assert got.read_text(encoding="utf-8") == "a,b\n1,2\n"
    assert [o.name for o in outcome.outputs] == ["downloads"]
    # The run's safety check knows it was downloaded this run, where it is now.
    assert str(got) in {d["path"] for d in browser_relay.downloads_of(tmp_path / "record")}


def test_the_rules_are_the_fetchs_public_address_rules():
    for url in ("http://10.0.0.1/", "http://127.0.0.1/", "http://169.254.169.254/latest",
                "http://[::ffff:10.0.0.1]/", "http://[fd00::1]/", "http://100.64.0.1/"):
        assert browser_relay.url_refusal(url, local=False), url
    assert "only http and https" in browser_relay.url_refusal("file:///etc/passwd", local=False)
    assert "user name or password" in browser_relay.url_refusal("http://a:b@1.1.1.1/",
                                                               local=False)
    assert browser_relay.url_refusal("https://1.1.1.1/", local=False) == ""
    assert "port 8080" in browser_relay.url_refusal("http://1.1.1.1:8080/", local=False)
    assert browser_relay.navigation_refusal("about:blank", local=False) == ""
    # The way out refuses the same, by address, whatever the browser asks for.
    assert browser_gate.vetted("10.0.0.1", 443, local=False)[1]
    assert browser_gate.vetted("1.1.1.1", 443, local=False)[1] == ""
    assert "loopback stand-in" in browser_gate.vetted("1.1.1.1", 443, local=True)[1]


def test_what_counts_as_a_login_a_payment_or_a_purchase():
    s = browser_relay.sensitive_request
    assert s("POST", "https://a.example/session", "user=ann&password=secret") == "login"
    assert s("POST", "https://a.example/api", '{"user": "ann", "passwd": "x"}') == "login"
    assert s("POST", "https://a.example/api", "user=ann&password=") == ""
    assert s("POST", "https://a.example/pay", '{"card_number": "4242"}') == "payment"
    assert s("POST", "https://shop.example/checkout", "") == "purchase"
    assert s("POST", "https://shop.example/cart/add", "id=3") == ""
    assert s("GET", "https://a.example/login?password=x", "") == ""



def test_a_body_is_read_as_its_content_type_says_and_one_unread_is_held():
    s = browser_relay.sensitive_request
    url = "https://bank.example/login"
    # A form-encoded body with name="..." in a value is not read as multipart.
    assert s("POST", url, 'password=hunter2&note=name="x"') == "login"
    assert s("POST", url, 'password=hunter2&note=name="x"',
             "application/x-www-form-urlencoded") == "login"
    # Filler before the password does not hide it.
    filler = "&".join(f"f{i}=v" for i in range(200))
    assert s("POST", url, filler + "&password=x") == "login"
    # Too many fields to read is held, not passed.
    assert s("POST", url, "&".join(f"f{i}=v" for i in range(5000))) == "login"
    # Multipart only with its boundary, read part by part.
    form = ('--XB\r\nContent-Disposition: form-data; name="user"\r\n\r\nann\r\n'
            '--XB\r\nContent-Disposition: form-data; name="password"\r\n\r\nhunter2\r\n'
            '--XB--\r\n')
    assert s("POST", url, form, 'multipart/form-data; boundary="XB"') == "login"
    assert s("POST", url, form.replace("hunter2", ""), "multipart/form-data; boundary=XB") == ""
    assert s("POST", url, form, "multipart/form-data") == "login"  # no boundary: unread
    # JSON as its type says; JSON that is not JSON is held; a long list hides nothing.
    assert s("POST", url, '{"user": "ann"}', "application/json") == ""
    assert s("POST", url, '{"password": "x"', "application/json") == "login"
    assert s("POST", url, '{"a": [' + "0," * 60 + '{"password": "x"}]}',
             "text/plain;charset=UTF-8") == "login"
    # The relay reads the type from the paused request's headers.
    assert browser_relay._content_type({"headers": {"content-TYPE": "application/json"}}) \
        == "application/json"


def _service(tmp_path, uploads=()):
    svc = browser_relay.BrowserService(tmp_path / "chrome", record=None,
                                       downloads=tmp_path / "dl", uploads=uploads,
                                       local=True, parent=tmp_path)
    sent = []
    svc._send = lambda method, params=None, session="", **_k: sent.append((method, params))
    return svc, sent


def test_one_approval_passes_only_that_actions_own_requests(tmp_path):
    svc, sent = _service(tmp_path)

    def pause(rid, url, body="password=x"):
        svc._paused({"requestId": rid, "resourceType": "XHR", "request": {
            "method": "POST", "url": url, "postData": body,
            "headers": {"Content-Type": "application/x-www-form-urlencoded"}}})

    pause("r1", "https://bank.example/login")
    (aid,) = [w["id"] for w in svc.waiting()]
    assert svc.answer(aid, True)
    sent.clear()
    pause("r2", "https://bank.example/login")  # the approved login's own request passes
    pause("r3", "https://evil.example/login")  # another site's login is asked again
    pause("r4", "https://bank.example:8443/login")
    pause("r5", "https://bank.example/pay", '{"card_number": "4242"}')  # another action
    assert [m for m, p in sent] == ["Fetch.continueRequest"]
    assert sent[0][1] == {"requestId": "r2"}
    assert {w["url"] for w in svc.waiting()} == {"https://evil.example/login",
                                                  "https://bank.example:8443/login",
                                                  "https://bank.example/pay"}


def test_a_file_reaches_a_page_only_from_inside_the_upload_folders(tmp_path):
    up = tmp_path / "up"
    up.mkdir()
    (up / "ok.txt").write_text("ok", encoding="utf-8")
    (tmp_path / "secret").write_text("no", encoding="utf-8")
    (up / "link").symlink_to(tmp_path / "secret")
    svc, _sent = _service(tmp_path, uploads=(up,))
    for method, params in (("DOM.setFileInputFiles", lambda f: {"files": [f]}),
                           ("Input.dispatchDragEvent", lambda f: {"data": {"files": [f]}})):
        assert svc._refusal(None, "", method, params(str(up / "ok.txt"))) == ""
        for bad in (str(up / "link"), str(up / ".." / "secret"), "ok.txt"):
            assert "upload folders" in svc._refusal(None, "", method, params(bad)), bad


# What the relay checked is what the browser reads: of a name a command has twice the last counts,
# and only that one is sent; and a message ends where the relay ends it.
def test_the_browser_is_sent_the_command_that_was_checked(tmp_path):
    svc, _sent = _service(tmp_path)
    written, answered = [], []
    svc._write = written.append
    key = svc._relay.join("root")
    svc._clients[key] = SimpleNamespace(send=answered.append)
    svc._from_client(key, '{"id": 1, "method": "Input.dispatchDragEvent", "params": {"data": '
                          '{"files": ["/etc/passwd"], "files": []}, "x": 1, "x": 2}}')
    (one,) = written
    assert one.endswith(b"\0") and one.count(b"\0") == 1
    assert b"passwd" not in one and b'"x":1' not in one.replace(b" ", b"")
    assert json.loads(one[:-1])["params"] == {"data": {"files": []}, "x": 2}
    svc._from_client(key, '{"id": 2, "method": "Browser.\\u0063lose"}')
    svc._from_client(key, '{"id": 3, "method": "Page.reload", "params": {"a": "\0{}"}}')
    assert len(written) == 1 and "Haskap refused Browser.close" in answered[0]


def test_the_run_page_shows_the_pages_and_asks_for_the_approval(tmp_path, monkeypatch):
    from harness.ui import host_runs

    rec = browser_relay.Record(tmp_path / browser_relay.RECORD, entry_id="browser-use",
                               launch="L1")
    rec.add({"kind": "page", "status": "opened", "url": "https://a.example/", "request": "r1",
             "n": 1, "limit": 20})
    rec.add({"kind": "page", "status": "answered", "url": "https://a.example/", "request": "r1",
             "http_status": 200})
    rec.add({"kind": "page", "status": "refused", "url": "http://10.0.0.1/",
             "why": "10.0.0.1, a private address"})
    shown = host_runs.browser_of(tmp_path)
    assert [(r["kind"], r["status"], r["http_status"]) for r in shown] == [
        ("page", "opened", 200), ("page", "refused", 0)]
    assert host_runs.browser_approval_of(tmp_path) is None
    asked = browser_approval.ask(tmp_path, {"id": "b1-x", "action": "purchase",
                                            "url": "https://shop.example/cart",
                                            "what": "Place order"}, "browser-use")
    got = host_runs.browser_approval_of(tmp_path)
    assert got["id"] == "b1-x" and "a purchase on https://shop.example/cart" in got["question"]
    # Only the person's answer to the approval waiting is taken; nothing else answers it.
    with pytest.raises(ValueError):
        browser_approval.answer(tmp_path, "b2-other", "approve")
    with pytest.raises(ValueError):
        browser_approval.answer(tmp_path, "b1-x", "maybe")
    assert browser_approval.take(tmp_path, asked["id"]) is None
    monkeypatch.setattr(host_runs, "view", lambda state, rid: (200, {"browser_approval": got}))
    monkeypatch.setattr(host_runs, "root_of", lambda state: tmp_path.parent)
    code, said = host_runs.approve_action(None, tmp_path.name, {"id": "b1-x",
                                                                "decision": "decline"})
    assert code == 200 and said["ok"]
    assert browser_approval.take(tmp_path, "b1-x")["decision"] == "decline"
    assert browser_approval.pending(tmp_path) is None


# A link planted where the approval's temporary file would be guessed, and one at
# pending.json itself, are never written through: the file they point at is unchanged
# and the approval waiting is the one asked for.
def test_a_planted_link_is_not_written_through_for_an_approval(tmp_path):
    folder = tmp_path / browser_approval.FOLDER
    folder.mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("the person's own file")
    (folder / ".pending.json.tmp").symlink_to(victim)
    (folder / browser_approval.PENDING).symlink_to(victim)
    asked = browser_approval.ask(tmp_path, {"id": "b1-x", "action": "login",
                                            "url": "https://example.test/"}, "browser-use")
    assert victim.read_text() == "the person's own file"
    assert not (folder / browser_approval.PENDING).is_symlink()
    assert browser_approval.pending(tmp_path)["id"] == asked["id"] == "b1-x"


# On Windows the browser's control channel is the two pipe handles it inherits (Chrome reads them
# from --remote-debugging-io-pipes beside --remote-debugging-pipe), its network service's own
# sandbox is off (the AppContainer is its sandbox), and everything else is CHROME_FLAGS: its
# proxy the gate's forwarder, no sandbox of Chrome's own, a kept profile where one is given.
def test_on_windows_chrome_is_given_its_pipes_by_handle():
    flags = browser_relay.win_flags(120, 124)
    assert flags[-1] == "--remote-debugging-io-pipes=120,124"
    assert "--remote-debugging-pipe" in flags and "--no-sandbox" in flags
    assert f"--proxy-server=http://127.0.0.1:{browser_relay.GATE_PORT}" in flags
    (features,) = [f for f in flags if f.startswith("--disable-features=")]
    assert "NetworkServiceSandbox" in features and "Translate" in features
    kept = browser_relay.win_flags(1, 2, Path("C:/kept/profile"))
    assert f"--user-data-dir={Path('C:/kept/profile')}" in kept
    assert not any(f.startswith("--user-data-dir=/tmp") for f in kept)


# On Windows the entry's jail is given the relay as a socket served on its loopback by a
# forwarder in its own container (windows_jail.SERVE_MOUNT), its command not wrapped.
def test_on_windows_the_entry_reaches_the_relay_by_a_served_socket(tmp_path, monkeypatch):
    from harness.platform.windows import windows_jail

    monkeypatch.setattr(browser_relay, "WIN", True)
    monkeypatch.setattr(browser_relay, "MAC", False)
    svc = browser_relay.BrowserService.__new__(browser_relay.BrowserService)
    svc.socket = tmp_path / "cdp.sock"
    assert svc.mounts() == ((windows_jail.SERVE_MOUNT, str(svc.socket),
                             str(browser_relay.CDP_PORT)),)
    assert browser_relay.BrowserService.wrap(["prog", "a"], "py") == ["prog", "a"]


def _windows_ready() -> str:
    import sys

    from harness.platform.windows import windows_jail
    from harness.runtime import toolchains

    if sys.platform != "win32":
        return "Windows' sandbox"
    if windows_jail.problem():
        return "Windows' sandbox does not pass its checks here"
    if toolchains.pinned_tool("relay_browser") is None:
        return "the relay's pinned browser is not installed here"
    return ""


# For real on Windows: the pinned Chrome Headless Shell in an AppContainer of its own (no network
# but its gate's forwarder, readable only its folder), driven through the relay's socket, opens
# a page of the stand-in site on loopback through its gate, counted and recorded; a private
# address is refused; it is gone with its job when the relay closes.
@pytest.mark.skipif(bool(_windows_ready()), reason=_windows_ready() or "ready")
def test_on_windows_the_relay_s_browser_runs_in_a_jail_of_its_own(tmp_path, site):
    from websockets.sync.client import connect

    from harness.platform.windows import windows_sandbox
    from harness.runtime import toolchains, winsock_unix

    record = tmp_path / "browser.jsonl"
    svc = browser_relay.BrowserService(toolchains.pinned_tool("relay_browser"), record=record,
                                       downloads=tmp_path / "dl", local=True)
    try:
        svc.start()
        assert "HeadlessChrome" in svc.version.get("product", "")
        job = svc._jail.job_name
        pids = windows_sandbox.job_pids(job)
        assert pids
        ws = connect(f"ws://127.0.0.1:{browser_relay.CDP_PORT}/devtools/browser/{svc.endpoint}",
                     sock=winsock_unix.unix_connect(str(svc.socket)), unix=True,
                     max_size=2 ** 28)
        n = [0]

        def call(method, params=None, session=None):
            n[0] += 1
            msg = {"id": n[0], "method": method, "params": params or {}}
            if session:
                msg["sessionId"] = session
            ws.send(json.dumps(msg))
            while True:
                got = json.loads(ws.recv())
                if got.get("id") == n[0]:
                    return got

        tab = call("Target.createTarget", {"url": "about:blank"})["result"]["targetId"]
        s = call("Target.attachToTarget", {"targetId": tab, "flatten": True})["result"][
            "sessionId"]
        call("Page.enable", {}, s)
        assert "error" not in call("Page.navigate", {"url": site + "/"}, s)
        text = ""
        for _ in range(80):
            got = call("Runtime.evaluate", {"expression": "(document.querySelector('h1') || "
                                            "{}).textContent || ''", "returnByValue": True}, s)
            text = got["result"]["result"].get("value") or ""
            if text:
                break
            time.sleep(0.25)
        assert text == "Hello stand-in"
        refused = call("Page.navigate", {"url": "http://10.0.0.1/"}, s)
        assert "error" in refused or refused["result"].get("errorText")
        ws.close()
    finally:
        svc.close()
    rows = browser_relay.rows(record)
    assert [r["status"] for r in rows if r.get("url") == site + "/"][:2] == ["opened",
                                                                              "answered"]
    # Every process of its job ended with it.
    for _ in range(40):
        if not any(windows_sandbox.process_alive(p) for p in pids):
            break
        time.sleep(0.25)
    assert not any(windows_sandbox.process_alive(p) for p in pids)
