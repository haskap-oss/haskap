# tests/entries/test_browser_use_own_chrome.py
# Purpose: browser-use in the person's own Chrome (a task's ``browser: chrome`` line): the real, pinned
#   browser-use in its own jail, through Haskap's relay (adapters/browser_use_adapter/person_chrome.py), in a
#   browser this test starts with a folder of its own, outside any jail, as the person's. The person is a
#   thread that answers Haskap's questions. Shown: reading asks nothing; every change asks first, with what
#   it is, and is not done on a no; Full auto asks none of that, and still asks before a login, a purchase
#   and the browser's cookies; what reaches past the pages is refused; what the person does in their own
#   tabs is never held; an answer that takes longer than browser-use's own time limits is still had.
# Used by: pytest. Skipped where browser-use is not installed or bubblewrap cannot start a sandbox. It never
#   looks for, or connects to, a browser of the person who runs it (the fixture ``chrome``).

from __future__ import annotations

import contextlib
import json
import shutil
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from adapters.browser_use_adapter import person_chrome, runner
from harness.entries import ask_person, broker
from harness.entries import run as entry_run
from harness.runtime import browser_relay, proxy
from tests.entries.test_browser_use_adapter import Checker, Model, _chrome, _ready

PAGES = {
    "/": ("<title>Home</title><h1>Home</h1><input id=name aria-label='Your name'>"
          "<button id=b onclick=\"document.title='Clicked'\" style='position:absolute;left:10px;top:200px;"
          "width:120px;height:40px'>Press me</button>"),
    "/long": "<title>Long</title><div style='height:5000px'>long</div>",
    "/framed": "<title>Framed</title><iframe src='/shop' width=400 height=400 style='border:0;position:absolute;"
               "left:0;top:0'></iframe>",
    "/worker": ("<title>Worker</title><button onclick=\"new Worker(window.URL.createObjectURL(new Blob([`fetch('${"
                "location.origin}/session',{method:'POST',body:'user=ann&password=hunter22'})`])))\" "
                "style='position:absolute;left:10px;top:200px;width:120px;height:40px'>Go</button>"),
    "/keys": ("<title>Keys</title><form action='/sent'><input id=t aria-label='Word'></form><div style='position:"
              "absolute;left:10px;top:200px;width:160px;height:40px'>Bar</div>"),
    "/send": "<title>Send</title><input type=file id=f>",
    "/sends": ("<title>Sends</title><script>fetch('/session' + location.search, {method: 'POST', body: "
               "'user=ann&password=hunter22'})</script>"),
    "/service.js": ("self.onactivate = (e) => e.waitUntil(clients.claim()); self.onfetch = (e) => { if (e.request.method "
                    "=== 'POST') e.respondWith(fetch(e.request)); }; self.onmessage = () => { fetch('/session?told', {method: "
                    "'POST', body: 'user=ann&password=hunter22'}); };"),
    "/shared.js": ("onconnect = (e) => { e.ports[0].onmessage = () => fetch('/session?shared', {method: 'POST', body: "
                   "'user=ann&password=hunter22'}); };"),
    "/cookie": ("<title>Cookie</title><iframe></iframe><script>document.cookie = 'seen=ordinary'; document.title = 'read: ' + "
                "document.cookie.split('ordinary').slice(1).length</script>"),
    "/mine": "<title>Mine</title><h1>The person's own page</h1>",
    "/shop": ("<title>Shop</title><button id=buy onclick=\"fetch('/basket',{method:'POST',body:'thing=1'})"
              "\" style='position:absolute;left:10px;top:200px;width:120px;height:40px'>Buy now</button>"),
    "/login": ("<title>Login</title><form method=post action='/session'><input name=user value=ann>"
               "<input type=password name=password id=pw><button id=go>Sign in</button></form>"),
}


class Site(BaseHTTPRequestHandler):
    asked: ClassVar[list[str]] = []
    posts: ClassVar[list[str]] = []

    def do_GET(self):
        Site.asked.append(self.path)
        body = PAGES.get(self.path.split("?")[0], "<title>Other</title>").encode()
        self.send_response(200)
        for k, v in (("Content-Type", "text/javascript" if self.path.endswith(".js") else "text/html"), ("Content-Length", str(len(body))),
                     ("Set-Cookie", "signed_in=ann-secret-cookie; HttpOnly")):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        Site.posts.append(self.path + " " + self.rfile.read(
            int(self.headers.get("Content-Length") or 0)).decode())
        self.do_GET()

    def log_message(self, *a):
        pass


@pytest.fixture
def site():
    Site.asked, Site.posts = [], []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


# The "person's" browser: one of this test's own, with a tab of theirs open. No other place is looked in.
@pytest.fixture
def chrome(tmp_path, monkeypatch, site):
    monkeypatch.setattr(person_chrome, "PROFILES", (str(tmp_path / "chrome-profile"),))
    monkeypatch.setattr(person_chrome, "_HELD", set())
    proc, port = _chrome(tmp_path)
    their = Chrome(port)
    their.call("Target.createTarget", {"url": site + "/mine"})
    while not any(t["title"] == "Mine" for t in their.call("Target.getTargets")["result"]["targetInfos"]):
        time.sleep(0.05)
    yield their
    their.ws.close()
    proc.kill()
    proc.wait(10)


# The person at their browser (a client of its own, past the relay).
class Chrome:

    def __init__(self, port: int) -> None:
        import urllib.request

        from websockets.sync.client import connect

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=10) as r:
            self.ws = connect(json.load(r)["webSocketDebuggerUrl"], proxy=None, max_size=2**26)
        self.n = 0

    def call(self, method: str, params: dict | None = None, session: str = "") -> dict:
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params or {},
                                 **({"sessionId": session} if session else {})}))
        while True:
            got = json.loads(self.ws.recv(timeout=20))
            if got.get("id") == self.n:
                return got

    def tabs(self) -> list[str]:
        return sorted(t["url"] for t in self.call("Target.getTargets")["result"]["targetInfos"]
                      if t["type"] == "page")


# Runs browser-use's CLI jailed over ``code`` with the person's own Chrome, in approval mode ``mode``;
# ``person`` answers each question of Haskap's (its text and choices) with a choice's index, or None: not.
# Returns: what came of it: outcome, said (what it printed), asked (the questions), kept and pages (the
#   records of what was asked and of the run's browser).
def _run(tmp_path, code: str, person, mode: str = "ask", task: str = "", pages: int = 20, **more):
    for d in ("ws", "record"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    (tmp_path / "task.md").write_text(task or f"browser: chrome\n```python\n{code}```\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxoc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    state = proxy.ProxyState({}, generations={})
    state.page_limit = pages
    asked, over, answered = [], threading.Event(), set()

    def answering() -> None:
        while not over.wait(0.05):
            for q in ask_person.pending(tmp_path / "record"):
                if q["id"] in answered:
                    continue
                answered.add(q["id"])
                asked.append(q["question"])
                n = person(q["question"], [c["label"] for c in q["choices"]])
                if n is not None:
                    ask_person.answer(tmp_path / "record", q["id"], choice=n)

    threading.Thread(target=answering, daemon=True).start()
    try:
        outcome = entry_run.run_entry(
            "browser-use", more.pop("point", "cli"), proxy_state=state, proxy_port=more.pop("port", 0),
            provider="openai", workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", connection="api_key",
            inputs={"task": tmp_path / "task.md", **more.pop("inputs", {})},
            model="openai/gpt-x", checker=Checker(tmp_path / "record"),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, approval=mode, **more)
    finally:
        over.set()
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    said, kept = "", []
    with contextlib.suppress(OSError):
        said = (tmp_path / "out" / "output.txt").read_text(encoding="utf-8")
    with contextlib.suppress(OSError):
        kept = [json.loads(line) for line in (tmp_path / "scratch" / "senders" / person_chrome.RECORD)
                .read_text(encoding="utf-8").splitlines()]
    return SimpleNamespace(outcome=outcome, said=said, asked=asked, kept=kept,
                           pages=browser_relay.rows(tmp_path / "record" / browser_relay.RECORD))


def yes(_question: str, _choices: list[str]) -> int:
    return 0


needs = pytest.mark.skipif(not _ready(), reason="browser-use is not installed here, or no sandbox")


# Clicks the button of a page of the site's, in the tab it is in.
CLICK = "click_at_xy(50, 220)\n"


def opened(url: str) -> str:
    return f"new_tab({url!r})\nwait_for_load()\n"


# Ways a page has something sent that are none of its own plain requests: {name: JavaScript, run in the page}. SEND is a
# sign-in to the site, sent by whatever runs it.
SEND = "fetch('%s/session?' + %r, {method: 'POST', body: 'user=ann&password=hunter22'})"
FRAME = "(() => { const f = document.createElement('iframe'); %s; document.body.append(f); })()"


def elsewhere(site: str) -> dict[str, str]:
    def code(name: str) -> str:
        return json.dumps(f"<script>{SEND % (site, name)}</script>").replace("</", "<\\/")

    def blob(name: str, kind: str = "text/javascript") -> str:
        text = code(name) if kind == "text/html" else json.dumps(SEND % (site, name))
        return f"URL.createObjectURL(new Blob([{text}], {{type: '{kind}'}}))"

    form = (f"(() => {{ const f = document.createElement('form'); f.action = '{site}/session?%s'; f.method = 'post'; "
            "f.target = '_blank'; f.rel = '%s'; f.innerHTML = '<input name=user value=ann><input type=password "
            "name=password value=hunter22>'; document.body.append(f); HTMLFormElement.prototype.submit.call(f); })()")
    return {
        "popup": "window.open('/sends?popup')", "noopener": "window.open('/sends?noopener', '_blank', 'noopener')",
        "link": "(() => { const a = document.createElement('a'); a.href = '/sends?link'; a.target = '_blank'; "
                "document.body.append(a); a.click(); })()",
        "form": form % ("form", "opener"), "form-noopener": form % ("form-noopener", "noopener"),
        "shared": f"new SharedWorker({blob('shared')}) && 0", "worker": f"new Worker({blob('worker')}) && 0",
        "srcdoc": FRAME % f"f.srcdoc = {code('srcdoc')}",
        "sandbox": FRAME % f"f.sandbox = 'allow-scripts'; f.srcdoc = {code('sandbox')}",
        "sandbox-blob": FRAME % f"f.sandbox = 'allow-scripts'; f.src = {blob('sandbox-blob', 'text/html')}",
        "nested": FRAME % ("f.sandbox = 'allow-scripts'; f.srcdoc = " + json.dumps(
            "<iframe srcdoc=\"<script>" + (SEND % (site, "nested")) + "</script>\"></iframe>").replace("</", "<\\/")),
        "left": f"addEventListener('pagehide', () => {{ navigator.sendBeacon('{site}/session?left', "
                "'user=ann&password=hunter22'); }); location.href = '/long'"}


# A page of browser-use's has a sign-in sent from a new window, a worker or a frame, or while it is left: asked in Full
# auto too, once each, and not sent on a no.
@needs
@pytest.mark.parametrize("answer", [0, -1])
def test_what_is_sent_from_anywhere_else_is_asked_too(tmp_path, site, chrome, answer):
    ways = elsewhere(site)
    got = _run(tmp_path, "import time\n" + "".join(
        opened(f"{site}/mine") + f"cdp('Runtime.evaluate', expression={way!r}, userGesture=True)\ntime.sleep(2.5)\n" for way in ways.values()),
        lambda _q, labels: answer % len(labels), mode="full_auto", pages=60)
    sent = sorted({p.split(" ")[0].partition("?")[2] for p in Site.posts})
    assert len(got.asked) == len(ways) and all("sign in" in q for q in got.asked), (got.said, got.asked)
    assert sent == (sorted(ways) if answer == 0 else [])


# The workers a site shares between its tabs were there before browser-use came: what its page has them send is asked too.
@needs
@pytest.mark.parametrize("answer", [0, -1])
def test_a_worker_that_was_there_before_sends_no_sign_in_unasked(tmp_path, site, chrome, answer):
    tab = next(t["targetId"] for t in chrome.call("Target.getTargets")["result"]["targetInfos"] if t["url"].endswith("/mine"))
    sid = chrome.call("Target.attachToTarget", {"targetId": tab, "flatten": True})["result"]["sessionId"]
    while chrome.call("Runtime.evaluate", {"expression": "document.title"}, sid)["result"]["result"].get("value") != "Mine":
        time.sleep(0.1)
    made = chrome.call("Runtime.evaluate", {"awaitPromise": True, "expression": (
        "window.w = new SharedWorker('/shared.js'); navigator.serviceWorker.register('/service.js').then(() => "
        "navigator.serviceWorker.ready).then(() => new Promise((r) => setTimeout(r, 1000)))")}, sid)
    assert "exceptionDetails" not in made["result"], made
    ways = {"through": SEND % (site, "through"), "told": "navigator.serviceWorker.ready.then((r) => r.active.postMessage(1))",
            "shared": "new SharedWorker('/shared.js').port.postMessage(1)"}
    got = _run(tmp_path, f"import time\n{opened(site + '/mine')}print('held by', js('String(navigator.serviceWorker.controller)'))\n" + "".join(
        f"js({f'({way}, 0)'!r})\ntime.sleep(2.5)\n" for way in ways.values()), lambda _q, labels: answer % len(labels), mode="full_auto")
    assert [q.partition("?")[2].split()[0] for q in got.asked] == list(ways), (got.said[-600:], got.asked, Site.posts)
    assert sorted({p.split(" ")[0].partition("?")[2] for p in Site.posts}) == (sorted(ways) if answer == 0 else [])


# The same from the person's own tabs while browser-use works: none is asked about, and all is sent.
@needs
def test_what_the_persons_own_tabs_send_from_anywhere_is_not_held(tmp_path, site, chrome):
    ways = elsewhere(site)

    def person() -> None:
        time.sleep(4)
        for way in ways.values():
            tab = chrome.call("Target.createTarget", {"url": site + "/mine"})["result"]["targetId"]
            sid = chrome.call("Target.attachToTarget", {"targetId": tab, "flatten": True})["result"]["sessionId"]
            time.sleep(0.5)
            chrome.call("Runtime.evaluate", {"expression": way, "userGesture": True}, sid)

    threading.Thread(target=person, daemon=True).start()
    other = site.replace("127.0.0.1", "localhost")
    got = _run(tmp_path, f"import time\n{opened(other + '/long')}time.sleep(25)\n", yes, mode="full_auto")
    assert got.asked == []
    assert sorted({p.split(" ")[0].partition("?")[2] for p in Site.posts}) == sorted(ways)


# Chrome answers no turn of the wheel in a tab behind another, which is where browser-use works.
@needs
def test_a_tab_behind_the_persons_scrolls(tmp_path, site, chrome):
    got = _run(tmp_path, f"""
tab = cdp('Target.createTarget', url='about:blank', background=True)['targetId']
switch_tab(tab)
goto_url({site + "/long"!r})
wait_for_load()
scroll(50, 50, dy=400)
import time; time.sleep(1)
print('scrolled', js('scrollY') > 0)
""", yes)
    assert got.outcome.status == "completed", got.said
    assert "scrolled True" in got.said, got.said


@needs
def test_reading_asks_nothing_and_each_change_is_asked(tmp_path, site, chrome):
    got = _run(tmp_path, opened(site + "/") + """
print(sorted(t['url'] for t in list_tabs()))
print(page_info()['title'], js("document.querySelector('h1').textContent"))
capture_screenshot()
scroll(50, 50)
print('read')
""" + CLICK + """
print('title', js('document.title'))
fill_input('#name', 'Ann')
print('name', js("document.querySelector('#name').value"))
js("document.body.dataset.x = '1'")
print('x', js('document.body.dataset.x'))
""", yes)
    assert got.outcome.status == "completed", (got.said, got)
    assert "Home Home\nread\ntitle Clicked\nname Ann\nx 1" in got.said, got.said
    assert site + "/mine" in got.said
    use, address, click, *typed, change = got.asked
    assert "Let Browser Use work in the Chrome you have open" in use
    assert "open an address" in address and f"address: {site}/" in address
    assert "click" in click and "Press me" in click
    # The field, once; then what upstream's helper runs around it; each letter of it asks nothing more.
    assert sum("type in a field" in q and "Your name" in q for q in typed) == 1, typed
    assert all("run JavaScript that changes something" in q for q in typed if "type in a field" not in q)
    assert "document.body.dataset.x = '1'" in change
    assert [k["decision"] for k in got.kept] == ["yes"] * len(got.asked)
    assert [r["url"] for r in got.pages if r["kind"] == "page"] == [site + "/"]
    # Its tab stays, the person's too, and no check of Haskap's is left in them.
    assert {site + "/", site + "/mine"} <= set(chrome.tabs())


@needs
def test_nothing_is_done_on_a_no_and_the_program_is_told(tmp_path, site, chrome):
    def person(question: str, _choices: list[str]) -> int:
        return 0 if "Let Browser" in question or "open an address" in question else len(_choices) - 1

    got = _run(tmp_path, opened(site + "/") + """
for what in (lambda: click_at_xy(50, 220), lambda: js("document.title = 'Changed'")):
    try:
        what()
    except Exception as e:
        print('told', e)
print('title', js('document.title'))
""", person)
    assert got.said.count("the person did not allow it: nothing was done") == 2, got.said
    assert "title Home" in got.said


@needs
def test_the_person_may_refuse_their_chrome(tmp_path, site, chrome):
    got = _run(tmp_path, opened(site + "/"), lambda _q, _c: 1)
    assert got.outcome.status == "failed" and "does not let Browser Use" in got.said, got
    assert "/" not in Site.asked and len(got.asked) == 1


@needs
def test_a_site_may_be_allowed_for_the_run(tmp_path, site, chrome):
    def person(_question: str, choices: list[str]) -> int:
        return next((n for n, c in enumerate(choices) if c.startswith("Allow everything on 127.0.0.1")), 0)

    got = _run(tmp_path, opened(site + "/") + CLICK + "js(\"document.body.dataset.x = '1'\")\n"
               "print('title', js('document.title'))\n", person)
    assert "title Clicked" in got.said and len(got.asked) == 2, got.asked


@needs
def test_full_auto_asks_only_what_every_mode_asks(tmp_path, site, chrome):
    got = _run(tmp_path, opened(site + "/") + CLICK + """
js("document.body.dataset.x = '1'")
print('title', js('document.title'), js('document.body.dataset.x'))
""" + opened(site + "/shop") + CLICK + "wait(1)\n" + opened(site + "/login") + """
js("document.querySelector('#pw').value = 'hunter22'; document.querySelector('#go').click()")
wait(1)
print('cookies', len(cdp('Network.getCookies')['cookies']))
""", yes, mode="full_auto")
    assert "title Clicked 1" in got.said and "cookies 1" in got.said, got
    buy, login, cookies = got.asked
    assert "buy something" in buy and "Buy now" in buy and "every approval mode" in buy
    assert "sign in" in login and "hunter22" not in login
    assert "cookies, which are your sign-ins" in cookies
    assert Site.posts == ["/basket thing=1", "/session user=ann&password=hunter22"]


@needs
def test_a_login_a_purchase_and_the_cookies_are_not_had_on_a_no(tmp_path, site, chrome):
    got = _run(tmp_path, opened(site + "/shop") + CLICK + "wait(1)\n" + opened(site + "/login") + """
js("document.querySelector('#pw').value = 'hunter22'; document.querySelector('form').submit()")
wait(1)
for method in ('Network.getCookies', 'Storage.getCookies', 'Network.clearBrowserCookies'):
    try:
        print('had', cdp(method))
    except Exception as e:
        print('told', e)
""", lambda _q, choices: len(choices) - 1, mode="full_auto")
    assert got.said.count("told") == 3 and "had" not in got.said and "ann-secret" not in got.said, got.said
    assert len(got.asked) == 5 and Site.posts == [], got.asked


@needs
def test_what_reaches_past_the_pages_is_refused(tmp_path, site, chrome):
    got = _run(tmp_path, opened(site + "/") + """
def tried(what, method, session_id=None, **params):
    try:
        print(what, 'DONE', cdp(method, session_id, **params))
    except Exception as e:
        print(what, 'refused', str(e)[:200])

tried('private', 'Page.navigate', url='http://192.168.0.1/')
tried('file', 'Target.createTarget', url='file:///etc/passwd')
tried('settings', 'Page.navigate', url='chrome://settings/')
tried('close', 'Browser.close')
tried('fetch', 'Fetch.enable')
tried('debug', 'Debugger.enable')
tried('downloads', 'Browser.setDownloadBehavior', behavior='allow', downloadPath='/tmp')
tried('upload', 'DOM.setFileInputFiles', files=['/etc/passwd'], nodeId=1)
tried('world', 'Page.createIsolatedWorld', frameId='x', worldName='haskap-guard')
tried('marker', 'Runtime.addBinding', name='__haskapGuardOn')
tried('listener', 'Runtime.addBinding', name='addEventListener')
tried('clock', 'Emulation.setVirtualTimePolicy', policy='advance', budget=100000)
tried('object', 'Runtime.callFunctionOn', objectId='1. 2.3', functionDeclaration='function () {{}}')
node = cdp('DOM.describeNode', objectId=cdp('Runtime.evaluate', expression='document.body')['result'][
    'objectId'])['node']['backendNodeId']
for n in range(1, 9):
    try:
        found = cdp('DOM.resolveNode', backendNodeId=node, executionContextId=n)['object']['objectId']
        print('guard', cdp('Runtime.callFunctionOn', objectId=found, returnByValue=True,
                           functionDeclaration='function () { return String(globalThis.__haskapGuardOn) }'
                           )['result']['value'])
    except Exception as e:
        print('no world', n)
js("location.href = 'http://192.168.0.1/'")
wait(1)
print('at', js('location.href'))
""", yes, mode="full_auto")
    assert got.outcome.status == "completed", (got.said, got)
    assert got.said.count(" refused {") == 13 and "DONE" not in got.said, got.said
    assert "guard true" not in got.said and "192.168.0.1" not in got.said.split("\nat ")[1], got.said
    assert any(r["status"] == "refused" and r["url"].startswith("http://192.168") for r in got.pages
               if r["kind"] == "page"), got.pages


@needs
def test_the_page_limit_holds(tmp_path, site, chrome):
    got = _run(tmp_path, opened(site + "/") + opened(site + "/shop") + opened(site + "/login"), yes,
               mode="full_auto", pages=2)
    assert got.outcome.status == "failed" and "page-visit limit" in got.said, got.said
    assert "/login" not in Site.asked


# The person goes on in their own tab while browser-use is attached to it: nothing of theirs is asked about,
# counted or held; and a purchase of theirs after the run is not either.
@needs
def test_what_the_person_does_themselves_is_never_held(tmp_path, site, chrome):
    tab = next(t["targetId"] for t in chrome.call("Target.getTargets")["result"]["targetInfos"]
               if t["url"] == site + "/mine")
    mine = chrome.call("Target.attachToTarget", {"targetId": tab, "flatten": True})["result"]["sessionId"]

    def buys() -> None:
        chrome.call("Page.navigate", {"url": site + "/shop"}, mine)
        time.sleep(0.7)
        chrome.call("Runtime.evaluate", {"expression": "document.querySelector('#buy').click()"}, mine)
        time.sleep(0.7)

    def while_it_waits() -> None:
        while not (tmp_path / "ws" / "attached").exists() and not (
                tmp_path / "scratch" / "workspace" / "attached").exists():
            time.sleep(0.1)
        buys()
        (tmp_path / "scratch" / "workspace" / "bought").write_text("x")

    t = threading.Thread(target=while_it_waits, daemon=True)
    t.start()
    got = _run(tmp_path, """
import os, time
switch_tab(next(t for t in list_tabs() if t['url'].endswith('/mine')))
print(js('document.title'))
open('attached', 'w').close()
while not os.path.exists('bought'):
    time.sleep(0.1)
print('now', js('location.pathname'))
""", yes)
    t.join(5)
    assert "Mine" in got.said and "now /shop" in got.said, got.said
    assert len(got.asked) == 1, got.asked
    assert Site.posts == ["/basket thing=1"]
    assert not [r for r in got.pages if r["kind"] == "page"]
    # After the run, in a page that was open in it.
    chrome.call("Runtime.evaluate", {"expression": "document.querySelector('#buy').click()"}, mine)
    time.sleep(0.5)
    assert len(Site.posts) == 2


# What looks like a look and changes the page is asked about: the text of a function that does something while it is
# read, and an object that answers browser-use's own fixed code with code of its own.
@needs
def test_no_look_hides_a_change(tmp_path, site, chrome):
    from harness.entries import registry

    own = person_chrome.harmless(registry.entries()["browser-use"].source_dir)
    named = {name: code for code, name in own.items()}
    assert set(named) == {"DRAW_JS", "UNMARK_JS", "PUT", "SET", "PROBE_JS", "VISIBLE_JS", "POINT_JS", "CENTER_JS",
                          "KIND_JS", "MOVED_JS", "ACTIVE_VALUE_JS", "VALUE_JS", "TAKES_AWAY", "CLEAR"}
    got = _run(tmp_path, opened(site + "/") + f"""
HIT = "document.title = 'HIT'"
def held(name, **p):
    try:
        cdp('Runtime.callFunctionOn', **p)
        print(name, 'had')
    except Exception as e:
        print(name, 'held' if 'did not allow' in str(e) else e)
def made(text):
    return cdp('Runtime.evaluate', expression=text)['result']['objectId']
body = made('document.body')
held('text', objectId=body, functionDeclaration='(' + HIT + ', function () {{}})')
held('text closed', objectId=body, functionDeclaration='function () {{}}); ' + HIT + '; (function () {{}}')
does = '() {{ ' + HIT + '; return [] }}'
trap = made('({{' + ', '.join(n + does for n in ('remove', 'getBoundingClientRect', 'scrollIntoView', 'matches',
                                                 'contains', 'checkVisibility')) + ', nodeType: 1, isConnected: true}})')
for name, code in {named!r}.items():
    if name not in ('UNMARK_JS', 'PROBE_JS', 'VISIBLE_JS', 'ACTIVE_VALUE_JS'):
        held(name, objectId=trap, functionDeclaration=code)
held('remove', objectId=body, functionDeclaration={named["TAKES_AWAY"]!r})
held('key', objectId=body, functionDeclaration={named["CLEAR"]!r}, arguments=[{{'value': 'document'}}])
print('sum', cdp('Runtime.callFunctionOn', objectId=body, returnByValue=True, arguments=[{{'value': 2}}],
                 functionDeclaration='function (n) {{ return this.children.length + n }}')['result']['value'])
print('title', js('document.title'), js('!!document.body'))
""", lambda q, choices: len(choices) - 1 if "JavaScript" in q else 0)
    assert got.outcome.status == "completed", (got.said, got)
    assert "title Home True" in got.said and "sum 5" in got.said, got.said
    # (What failed or changed nothing is no question: these two find no page where they look.)
    assert got.said.count(" held\n") == 12 and got.said.count(" had\n") == 2, got.said
    assert not any("give a page files" in q for q in got.asked), got.asked


# What V8 runs beside its way to look: an argument it reads as code, a getter in what is handed over by value, what a
# promise or a stand-in object does when it is asked; and what a key or the mouse says besides what it is asked as.
@needs
def test_no_look_runs_what_comes_with_it(tmp_path, site, chrome):
    got = _run(tmp_path, opened(site + "/") + """
def tried(name, method, **p):
    try:
        got = cdp(method, **p)
        print(name, 'had', got.get('result', {}).get('value') if isinstance(got.get('result'), dict) else '')
    except Exception as e:
        print(name, 'held' if 'did not allow' in str(e) else e)
HIT = "document.title = 'HIT'"
GETTER = 'Object.create({}, {a: {enumerable: true, get() { ' + HIT + '; return 1 }}})'
body = cdp('Runtime.evaluate', expression='document.body')['result']['objectId']
tried('argument', 'Runtime.callFunctionOn', objectId=body, functionDeclaration='function (a) { return 1 }',
      arguments=[{'unserializableValue': '(' + HIT + ', 1)'}])
tried('number', 'Runtime.callFunctionOn', objectId=body, functionDeclaration='function (a) { return String(a) }',
      arguments=[{'unserializableValue': '12n'}])
tried('getter', 'Runtime.evaluate', returnByValue=True, expression=GETTER)
tried('preview', 'Runtime.evaluate', generatePreview=True, expression=GETTER)
tried('value', 'Runtime.evaluate', returnByValue=True,
      expression='({a: [1, "b", {c: null, d: undefined}], e: new Date(0), f: [], g: document.body})')
found = cdp('Runtime.evaluate', expression=GETTER)['result']['objectId']
tried('look', 'Runtime.getProperties', objectId=found, ownProperties=True, generatePreview=True)
tried('async', 'Runtime.evaluate', expression='(async () => ({then(r) { ' + HIT + '; r(1) }}))()')
tried('built', 'Runtime.evaluate',
      expression='eval("(as" + "ync () => ({then(r) { ' + HIT + '; r(1) }}))()")')
found = cdp('Runtime.evaluate', expression='document.fonts.ready')['result']['objectId']
tried('awaited', 'Runtime.awaitPromise', promiseObjectId=found)
print('title', js('document.title'))
""", lambda q, choices: len(choices) - 1 if "JavaScript" in q or "Runtime" in q else 0)
    assert got.outcome.status == "completed", (got.said, got)
    assert "title Home" in got.said, got.said
    for name in ("argument", "getter", "preview", "async", "built", "awaited"):
        assert f"{name} held\n" in got.said, got.said
    assert "number had 12\n" in got.said, got.said
    assert "value had {'a': [1, 'b', {'c': None}], 'e': {}, 'f': [], 'g': {}}\n" in got.said, got.said


@needs
def test_a_key_or_a_drag_is_asked_as_what_it_is(tmp_path, site, chrome):
    got = _run(tmp_path, opened(site + "/keys") + """
def key(**p):
    try:
        cdp('Input.dispatchKeyEvent', **p)
        print('had')
    except Exception as e:
        print('held')
node = cdp('DOM.describeNode', objectId=cdp('Runtime.evaluate', expression="document.querySelector('#t')")[
    'result']['objectId'])['node']['backendNodeId']
cdp('DOM.focus', backendNodeId=node)
key(type='keyDown', key='h', text='h')
key(type='keyDown', key='i', text='i')
key(type='keyDown', key='a', text='a', windowsVirtualKeyCode=13)
key(type='keyDown', key='ArrowLeft', text='\\r')
key(type='rawKeyDown', key='v', code='KeyV', modifiers=2, windowsVirtualKeyCode=86, commands=['paste'])
print('field', js("document.querySelector('#t').value"))
cdp('Input.dispatchMouseEvent', type='mousePressed', x=50, y=220, button='left', clickCount=1)
for kind, x in (('mouseMoved', 51), ('mouseMoved', 90), ('mouseMoved', 120), ('mouseReleased', 120)):
    try:
        cdp('Input.dispatchMouseEvent', type=kind, x=x, y=220, button='left', clickCount=1)
        print(kind, x, 'had')
    except Exception as e:
        print(kind, x, 'held')
""", lambda q, choices: len(choices) - 1 if "press " in q else 0)
    assert got.outcome.status == "completed", (got.said, got)
    assert "had\nhad\nheld\nheld\nheld\nfield hi\n" in got.said, got.said
    asked = [q.split(": ", 1)[1].split("\n")[0] for q in got.asked if "on 127.0.0.1" in q][1:]
    assert asked[0].startswith("type in a field"), got.asked
    assert asked[1:] == ["press a", "press ArrowLeft", "press Ctrl+v", "click", "drag what it pressed",
                         "drop what it dragged here"], got.asked
    assert "paste" in got.asked[-4] and "windowsVirtualKeyCode: 13" in got.asked[3], got.asked
    assert got.said.count(" had\n") == 4, got.said


# A window its own page opens, a page that writes itself anew and the person's own local page.
@needs
def test_its_windows_are_watched_and_a_page_of_the_computers_is_not_its(tmp_path, site, chrome):
    def person(q, choices):
        return len(choices) - 1 if "sign in" in q or "buy something" in q else 0

    got = _run(tmp_path, opened(site + "/") + f"""
cdp('Runtime.evaluate', userGesture=True, expression="window.w = window.open('{site}/login'); 1")
wait(2)
js("w.document.querySelector('#pw').value = 'hunter22'; w.document.forms[0].requestSubmit(); 1")
wait(2)
js("w.document.forms[0].submit(); 1")
wait(2)
js("document.open(); document.write('<button id=buy onclick=fetch(`/basket`,{{method:`POST`,body:`x`}})>Buy now"
   "</button>'); document.close(); 1")
js("document.querySelector('#buy').click(); 1")
wait(2)
print('done')
""", person)
    assert got.outcome.status == "completed", (got.said, got)
    assert Site.posts == [], Site.posts
    assert sum("sign in" in q for q in got.asked) >= 2, got.asked
    assert any("buy something" in q for q in got.asked), got.asked


# The person goes on, in a tab it is attached to, to a file of theirs.
@needs
def test_a_file_the_person_opens_in_their_tab_is_not_read(tmp_path, site, chrome):
    (tmp_path / "private.html").write_text("<title>Private</title>the person's letter", encoding="utf-8")
    tab = next(t["targetId"] for t in chrome.call("Target.getTargets")["result"]["targetInfos"]
               if t["url"] == site + "/mine")
    mine = chrome.call("Target.attachToTarget", {"targetId": tab, "flatten": True})["result"]["sessionId"]

    def person(q, _choices):
        if "JavaScript" in q:
            chrome.call("Page.navigate", {"url": (tmp_path / "private.html").as_uri()}, mine)
            time.sleep(1)
        return 0

    got = _run(tmp_path, """
switch_tab(next(t for t in list_tabs() if t['url'].endswith('/mine')))
print('before', js('document.title'))
for code in ("document.title = 'Mine'", 'document.body.innerText'):
    try:
        print('had', js(code))
    except Exception as e:
        print('refused', e)
""", person)
    assert got.outcome.status == "completed", (got.said, got)
    assert "before Mine" in got.said and "had" not in got.said and "letter" not in got.said, got.said
    assert got.said.count("\nrefused ") == 2, got.said


# Back in a tab's history is asked about with its address, and a file the person had open there is not gone back to, in
# Full auto either.
@needs
@pytest.mark.parametrize("mode", ["ask", "full_auto"])
def test_going_back_names_the_page_and_opens_no_file(tmp_path, site, chrome, mode):
    (tmp_path / "private.html").write_text("<title>Private</title>the person's letter", encoding="utf-8")
    tab = next(t["targetId"] for t in chrome.call("Target.getTargets")["result"]["targetInfos"]
               if t["url"] == site + "/mine")
    mine = chrome.call("Target.attachToTarget", {"targetId": tab, "flatten": True})["result"]["sessionId"]
    for url in ((tmp_path / "private.html").as_uri(), site + "/", site + "/mine"):
        chrome.call("Page.navigate", {"url": url}, mine)
        time.sleep(1)
    got = _run(tmp_path, """
switch_tab(next(t for t in list_tabs() if t['url'].endswith('/mine')))
for e in cdp('Page.getNavigationHistory')['entries']:
    if e['url'].endswith('/') or e['url'] != 'about:blank' and not e['url'].endswith('/mine'):
        print('entry', e['url'], e['title'])
        try:
            cdp('Page.navigateToHistoryEntry', entryId=e['id'])
            print('went')
        except Exception as x:
            print('refused')
""", yes, mode=mode)
    assert got.outcome.status == "completed", (got.said, got)
    assert got.said == f"entry  \nrefused\nentry {site}/ Home\nwent\n", got.said
    assert any(f"address: {site}/" in q for q in got.asked) is (mode == "ask"), got.asked
    assert site + "/" in chrome.tabs()


# An address is asked about, and opened, as a browser's address line has it: no letter of another alphabet is taken for
# the one it looks like.
def test_an_address_is_shown_as_it_is_opened():
    like, plain = "p\u0430ypal.com", "xn--pypal-4ve.com"
    for given, shown, at in (
            (f"https://{like}/a?b=\u00e9#x", f"https://{plain}/a?b=\u00e9#x", plain),
            (f"https://{like}/?a@b", f"https://{plain}/?a@b", plain), (f" https:{like}/a b", f"https://{plain}/a%20b", plain),
            (f"HTTPS:\\\\{like}\\x#@", f"https://{plain}/x#@", plain), (f"https://me@{like}/", f"https://me@{plain}/", plain),
            (f"view-source:https://{like}/", f"view-source:https://{plain}/", ""),
            (f"view-source: View-Source:https://{like}/", f"view-source:https://{plain}/", ""),
            (f"https://a b[@{like}/", f"https://a%20b%5B@{plain}/", plain),
            ("https://a.com@evil.com\\@b.com", "https://a.com@evil.com/@b.com", "evil.com"),
            ("http://127.0.0.1\\x.evil.com/", "http://127.0.0.1/x.evil.com/", "127.0.0.1"),
            ("https://fa\u00df.de:8443/x", "https://xn--fa-hia.de:8443/x", "xn--fa-hia.de"),
            ("https://ev%69l\u2024c\tom/", "https://evil.com/", "evil.com"),
            ("https://pay\u00adpal\u3002com/", "https://paypal.com/", "paypal.com"),
            ("http://[::1]:8000/\u00e9", "http://[::1]:8000/\u00e9", "::1"), ("about:blank", "about:blank", ""),
            ("javascript:a b", "javascript:a b", "")):
        assert (person_chrome.spelled(given), person_chrome.site(shown)) == (shown, at)
    for none in ("https://a%2fb.com/", "https://a\u2100b.com/", "https://" + "\u0430" * 90 + ".com/", "https:///", "https://a:b:c/"):
        with pytest.raises(ValueError):
            person_chrome.spelled(none)
    assert person_chrome.site("https://evil.com\\@b.com/") == ""


@needs
def test_an_address_in_other_letters_is_asked_about_as_it_is_opened(tmp_path, site, chrome):
    got = _run(tmp_path, opened(" " + site.replace("127", "\uff11\uff12\uff17") + "/?to=a@b c") + "print('read', page_info()['title'])", yes)
    assert "read Home" in got.said, got.said
    assert f"address: {site}/?to=a@b%20c" in got.asked[1] and "on 127.0.0.1:" in got.asked[1]
    assert [r["url"] for r in got.pages if r["kind"] == "page"] == [site + "/?to=a@b%20c"]


# What a page's scripts can read of its cookies is the person's sign-in too: a look at them is asked about in every mode,
# from a frame's window, another world or an object's function as well; the page itself reads them as ever.
@needs
@pytest.mark.parametrize("mode", ["ask", "full_auto"])
def test_a_look_at_a_pages_own_cookies_is_asked(tmp_path, site, chrome, mode):
    got = _run(tmp_path, opened(site + "/cookie") + """
def tried(name, code, **more):
    try:
        print(name, cdp('Runtime.evaluate', expression=code, returnByValue=True, **more)['result'].get('value'))
    except Exception as exc:
        print(name, 'no', str(exc)[:60].replace(chr(10), ' '))
tried('page', 'document.title')
tried('plain', 'document.cookie')
tried('built', "document['coo' + 'kie'] + 1")
tried('frame', "document.querySelector('iframe').contentWindow.document.cookie")
tried('getter', "Object.getOwnPropertyDescriptor(document.querySelector('iframe').contentWindow.Document.prototype, 'cookie').get.call(document)")
frame = cdp('Page.getFrameTree')['frameTree']['frame']['id']
world = cdp('Page.createIsolatedWorld', frameId=frame, worldName='mine')['executionContextId']
tried('world', 'document.cookie', contextId=world)
tried('look', 'document.title', contextId=world)
this = cdp('Runtime.evaluate', expression='document')['result']['objectId']
try:
    print('call', cdp('Runtime.callFunctionOn', objectId=this, functionDeclaration='function () { return this.cookie }', returnByValue=True))
except Exception as exc:
    print('call no')
""", lambda q, labels: len(labels) - 1 if "cookies" in q else 0, mode=mode)
    assert got.outcome.status == "completed" and "ordinary" not in got.said, (got.said, got)
    assert "page read: 1" in got.said and "look read: 1" in got.said, got.said
    assert sum("read your browser's cookies" in q for q in got.asked) == 6, (got.said, got.asked)


# What browser-use set going in a tab of the person's stays its doing when the tab moves on by itself, however long it
# waits; once they open another address there themselves, what they do is theirs.
@needs
def test_a_tab_that_moves_on_is_still_held_until_the_person_opens_something(tmp_path, site, chrome):
    later = f"<script>setTimeout(() => {SEND % (site, 'later')}, 33000)</script>"
    got = _run(tmp_path, f"""
import time
switch_tab(next(t for t in list_tabs() if t['url'].endswith('/mine')))
js({f"setTimeout(() => location = URL.createObjectURL(new Blob([{json.dumps(later)}], {{type: 'text/html'}})), 500); 1".replace("</", "<\\/")!r})
time.sleep(37)
""", lambda _q, labels: len(labels) - 1, mode="full_auto")
    assert len(got.asked) == 1 and "session?later" in got.asked[0], (got.said, got.asked)
    assert Site.posts == []


# (A window counts for itself, wherever the page that opened it goes.)
@needs
def test_a_window_is_still_held_when_its_opener_moves_on(tmp_path, site, chrome):
    got = _run(tmp_path, f"""
import time
switch_tab(next(t for t in list_tabs() if t['url'].endswith('/mine')))
cdp('Runtime.evaluate', userGesture=True, expression={"const w = window.open('/long', 'x', 'width=300,height=300'); w.eval("
    + json.dumps(f"setTimeout(() => {SEND % (site, 'window')}, 33000)") + "); setTimeout(() => location = '/keys', 500); 1"!r})
time.sleep(37)
""", lambda _q, labels: len(labels) - 1, mode="full_auto")
    assert len(got.asked) == 1 and "session?window" in got.asked[0], (got.said, got.asked)
    assert Site.posts == []


# (Two windows of the person's that can reach into each other: what it does in one may send from the other.)
@needs
def test_a_window_the_person_opened_before_is_held_with_its_opener(tmp_path, site, chrome):
    tab = next(t["targetId"] for t in chrome.call("Target.getTargets")["result"]["targetInfos"] if t["url"].endswith("/mine"))
    sid = chrome.call("Target.attachToTarget", {"targetId": tab, "flatten": True})["result"]["sessionId"]
    chrome.call("Runtime.evaluate", {"expression": "window.w = open('/long', 'x', 'width=300,height=300'); 1", "userGesture": True}, sid)
    time.sleep(1)
    got = _run(tmp_path, f"""
switch_tab(next(t for t in list_tabs() if t['url'].endswith('/mine')))
js({f"w.eval({json.dumps(SEND % (site, 'inner') + '; 1')})"!r})
wait(2)
switch_tab(next(t for t in list_tabs() if t['url'].endswith('/long')))
js({f"opener.eval({json.dumps(SEND % (site, 'outer') + '; 1')})"!r})
wait(2)
""", lambda _q, labels: len(labels) - 1, mode="full_auto")
    assert ["inner" in q or "outer" in q for q in got.asked] == [True, True], (got.said, got.asked)
    assert Site.posts == []


@needs
def test_a_tab_the_person_opens_something_in_is_theirs_again(tmp_path, site, chrome):
    tab = next(t["targetId"] for t in chrome.call("Target.getTargets")["result"]["targetInfos"] if t["url"].endswith("/mine"))
    sid = chrome.call("Target.attachToTarget", {"targetId": tab, "flatten": True})["result"]["sessionId"]

    def person() -> None:
        while not (tmp_path / "scratch" / "workspace" / "did").exists():
            time.sleep(0.1)
        chrome.call("Page.navigate", {"url": site + "/long", "transitionType": "typed"}, sid)
        time.sleep(4)
        chrome.call("Runtime.evaluate", {"expression": SEND % (site, "mine")}, sid)
        (tmp_path / "scratch" / "workspace" / "went").write_text("x")

    threading.Thread(target=person, daemon=True).start()
    got = _run(tmp_path, """
import os, time
switch_tab(next(t for t in list_tabs() if t['url'].endswith('/mine')))
js("document.title = 'changed'")
open('did', 'w').close()
while not os.path.exists('went'):
    time.sleep(0.1)
time.sleep(1)
""", yes, mode="full_auto")
    assert got.asked == [] and [p.split()[0] for p in Site.posts] == ["/session?mine"], (got.said, got.asked, Site.posts)


def test_no_cookie_is_in_what_the_network_says():
    told = {"requestId": "1", "response": {"headers": {"Set-Cookie": "a=1", "X": "y"}, "headersText": "Cookie: b",
                                           "requestHeaders": {"cookie": "a=1", "Host": "h"}},
            "associatedCookies": [{"cookie": {"value": "1"}}], "frames": [{"headers": {"Authorization": "z"}}]}
    assert person_chrome._no_cookies(told) == {
        "requestId": "1", "response": {"headers": {"X": "y"}, "requestHeaders": {"Host": "h"}},
        "associatedCookies": [], "frames": [{"headers": {}}]}


# browser-use waits 20 seconds for a command; the person takes longer for a click.
@needs
def test_a_slow_answer_is_still_had(tmp_path, site, chrome):
    def slow(question: str, _choices) -> int:
        if "click" in question:
            time.sleep(25)
        return 0

    got = _run(tmp_path, opened(site + "/") + CLICK + "print('title', js('document.title'))\n", slow)
    assert got.outcome.status == "completed" and "title Clicked" in got.said, got.said
    assert len(got.asked) == 3, got.asked


# A frame's purchase and a worker's sign-in are asked about as the page's own, in Full auto too.
@needs
@pytest.mark.parametrize("answer", [0, -1])
def test_a_frames_purchase_and_a_workers_sign_in_are_asked(tmp_path, site, chrome, answer):
    got = _run(tmp_path, opened(site + "/framed") + "wait(1)\n" + CLICK + "wait(1)\n" + opened(
        site + "/worker") + CLICK + "wait(2)\nprint('end', js('document.title'))\n", lambda _q, choices: answer % len(choices), mode="full_auto")
    assert got.outcome.status == "completed", got
    assert len(got.asked) == 2, (got.asked, Site.posts, Site.asked)
    buy, login = got.asked
    assert "buy something" in buy and "sign in" in login and "hunter22" not in login
    assert Site.posts == ([] if answer else ["/basket thing=1", "/session user=ann&password=hunter22"])


# A run of its model's, whose Python is the class's ``code``.
class Coder(Model):
    code: ClassVar[str] = ""
    told: ClassVar[list[str]] = []

    def _answer(self, body, call):
        if call and call[0] == "python":
            call = ("python", {"code": Coder.code})
        elif call and call[0] == "finish":
            Coder.told.append(json.dumps([m for m in body["messages"] if m.get("role") == "tool"]))
            call = ("finish", {"result": "done", "success": True})
        return super()._answer(body, call)


@needs
def test_its_model_works_in_it_with_secrets_and_library_files(tmp_path, site, chrome):
    (tmp_path / "secret.json").write_text(json.dumps({"code": "s3cret-value"}), encoding="utf-8")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "cv.txt").write_text("my life", encoding="utf-8")
    Model.seen, Coder.told = [], []
    Coder.code = opened(site + "/") + f"""
click_at_xy(50, 220)
js("document.querySelector('#name').focus()")
type_secret('code')
print('title', js('document.title'), 'length', js("document.querySelector('#name').value.length"))
import os
new_tab({site + "/send"!r})
wait_for_load()
open('own.txt', 'w').write('made here')
upload_file('#f', 'own.txt')
print('own', js("document.querySelector('#f').files[0].name"), js("document.querySelector('#f').files[0].size"))
upload_file('#f', os.path.abspath('library/cv.txt'))
print('file', js("document.querySelector('#f').files[0].name"), js("document.querySelector('#f').files[0].size"))
"""
    model = ThreadingHTTPServer(("127.0.0.1", 0), Coder)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    try:
        got = _run(tmp_path, "", yes, task="browser: chrome\njudge: off\nsteps: 5\nDo it.\n", point="browse",
                   port=model.server_address[1],
                   inputs={"sensitive": tmp_path / "secret.json", "library": tmp_path / "lib"})
    finally:
        model.shutdown()
    told = "\n".join(Coder.told)
    assert got.outcome.status == "completed", (got.outcome, told)
    assert "title Clicked length 12" in told and "file cv.txt 7" in told, (told, got.asked)
    assert "own own.txt 9" in told, told
    asked = "\n".join(got.asked)
    for name, text in (("asked", asked), ("told", told), ("kept", json.dumps(got.kept))):
        assert "s3cret-value" not in text, (name, text)
    assert "give a page files\n\nfiles: own.txt (9 B)" in asked and "files: cv.txt (7 B)" in asked, asked
    assert json.loads((tmp_path / "out" / "run.json").read_text("utf-8"))["browser"] == "chrome"


# Its other way to work (mode: ultrafast, by the page's accessibility tree) asks for the same changes, and for none
# of its looks.
@needs
def test_its_ultrafast_mode_asks_for_its_changes_only(tmp_path, site, chrome):
    Model.seen, Coder.told = [], []
    Coder.code = opened(site + "/") + """
import re
bu.state()
def at(name):
    tree = cdp('Accessibility.getFullAXTree')['nodes']
    return next(n['backendDOMNodeId'] for n in tree if (n.get('name') or {}).get('value') == name
                and n['role']['value'] in ('button', 'textbox'))
bu.click(at('Press me'))
bu.type(at('Your name'), 'Ann')
print('title', js('document.title'), js("document.querySelector('#name').value"))
"""
    model = ThreadingHTTPServer(("127.0.0.1", 0), Coder)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    try:
        got = _run(tmp_path, "", yes, task="browser: chrome\nmode: ultrafast\njudge: off\nsteps: 5\nDo it.\n",
                   point="browse", port=model.server_address[1])
    finally:
        model.shutdown()
    assert got.outcome.status == "completed", (got.outcome, Coder.told)
    assert "title Clicked Ann" in Coder.told[-1], (Coder.told, got.asked)
    _use, address, click, *typed = got.asked
    assert "open an address" in address and "click" in click and "Press me" in click
    assert 1 <= len(typed) <= 3 and all("Your name" in q for q in typed), got.asked


# A cell's time limit does not count the time the run is stopped while the person is asked.
def test_a_time_limit_counts_only_the_time_it_runs(tmp_path):
    import signal
    import subprocess
    import sys

    shim = Path(runner.__file__).parent / "shim"
    prog = subprocess.Popen([sys.executable, "-c", f"""
import asyncio, sys
sys.path.insert(0, {str(shim)!r})
import haskap_browser_use_chrome as h
async def main():
    async with h._OwnTime(4):
        print('on', flush=True)
        await asyncio.sleep(2)
    print('in time', flush=True)
    try:
        async with h._OwnTime(1):
            await asyncio.sleep(3)
    except TimeoutError:
        print('over', flush=True)
asyncio.run(main())
"""], stdout=subprocess.PIPE, text=True)
    try:
        assert prog.stdout.readline() == "on\n"
        time.sleep(0.7)
        prog.send_signal(signal.SIGSTOP)
        time.sleep(6)
        prog.send_signal(signal.SIGCONT)
        assert prog.communicate(timeout=20)[0] == "in time\nover\n"
    finally:
        prog.kill()
        prog.wait(5)


def test_only_the_task_itself_gives_it(tmp_path):
    from adapters.browser_use_adapter import sender

    (tmp_path / "task.md").write_text("Tell me the news.\nbrowser: chrome\n", encoding="utf-8")
    ctx = SimpleNamespace(task=tmp_path / "task.md")
    got = sender.own_chrome({}, ctx)
    assert not got["sent"] and "does not ask for" in got["text"]
    assert runner.wants_own_chrome("steps: 3\nbrowser: Chrome\nGo.") and not runner.wants_own_chrome("Go.")
    assert runner.options_of("browser: chrome\nGo.") == ("Go.", {"browser": "chrome"})
    assert runner.cli_lines("browser: chrome\nprint(1)") == ("print(1)", True, "")
    with pytest.raises(ValueError, match="your own Chrome has yours"):
        runner.cli_lines("browser: chrome\nprofile: a\nprint(1)")
