# tests/entries/test_jcode_person_browser.py
# Purpose: Tests jcode's browser tool in the person's own browser (adapters/jcode_adapter/
#   person_browser.py): only for a task that asks for it, only through the bridge the person set up,
#   each change asked of them with its words. The bridge here is a stand-in that speaks as Browser
#   Agent Bridge's native host does.
# Used by: pytest.

from __future__ import annotations

import base64
import json
import threading
import types

import pytest

from adapters.jcode_adapter import asking, person_browser, runner
from harness.entries import homes
from tests.support import jcode_world
from tests.support.jcode_world import ScriptedModel


# A native host standing in: one window, whose page is where it was last sent; ``did`` keeps every
# action it was given.
class Host:

    def __init__(self, folder):
        from websockets.sync.server import serve

        self.did: list[tuple[str, dict]] = []
        self.url, self.where = "about:blank", {}
        # Other tabs by the name of their fork: (id, address); and the frames of the page in front.
        self.forks: dict[str, tuple[int, str]] = {}
        self.frames: list[dict] = []
        for port in person_browser.PORTS:
            try:
                self.server = serve(self.answer, "127.0.0.1", port, max_size=None)
                break
            except OSError:
                continue
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        folder.mkdir()
        (folder / f"host-{port}.json").write_text(json.dumps(
            {"port": port, "pid": 1, "browser": "firefox", "process": "/usr/lib/firefox/firefox"}))

    def answer(self, ws):
        ws.send(json.dumps({"type": "ready", "sessionId": "s"}))
        for raw in ws:
            msg = json.loads(raw)
            action, params = msg["action"], msg["params"]
            self.did.append((action, params))
            if action in ("navigate", "newSession") and params.get("url"):
                self.url = params["url"]
            tab, url = self.forks.get(params.get("fork"), (7, self.url))
            for other, at in self.forks.values():
                if params.get("tabId") == other:
                    tab, url = other, at
            page = {"tabId": tab, "windowId": 3, "url": url, "title": "Their page"}
            result = {"ping": {"pong": True, "browser": "firefox"},
                      "navigate": {**page, "content": "Signed in as Ann"},
                      "getContent": {**page, "content": "Signed in as Ann"},
                      "listFrames": {"tabId": 7, "frames": self.frames},
                      "evaluate": {"result": 42}}.get(action, page)
            ws.send(json.dumps({"id": "req_1", "ok": True, "result": result}))


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setattr(person_browser, "registry_dir", lambda: tmp_path / "bridge")
    h = Host(tmp_path / "bridge")
    yield h
    h.server.shutdown()


# Returns: A sender's context whose person answers with ``answers`` (label starts) in turn; each
#   question is kept in ``asked``.
def _ctx(tmp_path, answers, asked, chosen="firefox"):
    folder = tmp_path / "scratch" / "senders"
    (folder.parent / "jcode-tools").mkdir(parents=True, exist_ok=True)
    if chosen is not None:
        (folder.parent / person_browser.CHOSEN).write_text(chosen + "\n")

    def ask(question, choices):
        asked.append((question, choices))
        want = answers.pop(0)
        if want is None:
            return {"answered": False, "why": "no answer came"}
        return {"answered": True, "choice": next(i for i, c in enumerate(choices)
                                                 if c.startswith(want))}
    return types.SimpleNamespace(folder=folder, ask=ask)


def _act(ctx, action, **params):
    return json.loads(person_browser.act({"action": action, "params": params}, ctx)["text"])


def test_a_task_without_the_line_never_reaches_their_browser(tmp_path, host):
    got = _act(_ctx(tmp_path, [], [], chosen=None), "getContent")
    assert not got["ok"] and "does not ask" in got["error"] and host.did == []


def test_each_change_is_asked_with_its_words_and_a_site_can_be_allowed(tmp_path, host):
    asked: list = []
    ctx = _ctx(tmp_path, ["Let it", "Allow it", "Don't allow", "Allow everything", None], asked)
    assert _act(ctx, "getContent")["result"]["content"] == "Signed in as Ann"
    assert "firefox" in asked[0][0] and len(asked) == 1
    assert _act(ctx, "navigate", url="https://mail.example/")["ok"]
    assert "mail.example" in asked[1][0] and "https://mail.example/" in asked[1][0]
    # Refused: nothing reaches their browser.
    got = _act(ctx, "click", text="Send")
    assert not got["ok"] and "did not allow" in got["error"]
    assert "text: Send" in asked[2][0] and not [a for a, _p in host.did if a == "click"]
    # Allowed for the site: that site's next actions are not asked, on the tab they were asked for.
    assert _act(ctx, "type", selector="#q", text="hello")["ok"]
    assert _act(ctx, "evaluate", script="return 42")["result"] == {"result": 42}
    assert len(asked) == 4 and host.did[-1][1]["tabId"] == 7
    # Another site, and a list of actions, are asked again; no answer is no.
    host.url = "https://bank.example/"
    assert "did not answer" in _act(ctx, "click", text="Pay")["error"]
    ctx = _ctx(tmp_path, ["Don't allow"], asked)
    batch = {"commands": [{"action": "click", "params": {"text": "Send"}}]}
    assert not _act(ctx, "batch", **batch)["ok"]
    assert '"text": "Send"' in asked[-1][0] and len(asked[-1][1]) == 2


# A site they allowed covers no address outside it: a file's, or a script's, is asked each time.
def test_an_address_that_is_no_website_is_asked_each_time(tmp_path, host):
    asked: list = []
    ctx = _ctx(tmp_path, ["Let it", "Allow everything", "Don't allow", "Don't allow"], asked)
    host.url = "https://a.example/"
    assert _act(ctx, "click", text="OK")["ok"]
    for url in ("file:///home/ann/.ssh/id_ed25519", "javascript:alert(1)"):
        got = _act(ctx, "navigate", url=url)
        assert not got["ok"] and "did not allow" in got["error"]
        assert url in asked[-1][0] and len(asked[-1][1]) == 2
    assert not [a for a, _p in host.did if a == "navigate"]


# A site in letters that only look like another's is asked about, and opened, in plain ones, also in a list of actions; a
# character nobody sees is shown by its number.
def test_an_address_is_asked_about_as_it_is_opened(tmp_path, host):
    asked: list = []
    ctx = _ctx(tmp_path, ["Let it", "Allow it", "Don't allow", "Don't allow"], asked)
    assert _act(ctx, "navigate", url="https://p\u0430ypal.com/")["ok"]
    assert "xn--pypal-4ve.com" in asked[1][0] and "\u0430" not in asked[1][0]
    assert [p["url"] for a, p in host.did if a == "navigate"] == ["https://xn--pypal-4ve.com/"]
    _act(ctx, "batch", commands=[{"action": "navigate", "params": {"url": "https://p\u0430ypal.com/"}}])
    assert "xn--pypal-4ve.com" in asked[2][0] and "\u0430" not in asked[2][0]
    _act(ctx, "type", selector="#q", text="to\u202eyou")
    assert "to\\u202eyou" in asked[3][0]
    assert _act(ctx, "navigate", url="https://a%2fb.com/")["error"] == "That address cannot be read."


# Nor does it cover another tab named by its fork, a frame of another site in the page, an address
# that only looks like the site, or another site's page it would take away.
def test_a_site_they_allowed_covers_that_site_alone(tmp_path, host):
    asked: list = []
    ctx = _ctx(tmp_path, ["Let it", "Allow everything", *["Don't allow"] * 6], asked)
    host.url = "https://a.example/"
    host.forks = {"f": (9, "https://bank.example/")}
    host.frames = [{"frameId": 0, "url": host.url}, {"frameId": 4, "url": "https://pay.example/x"},
                   {"frameId": 5, "url": "https://a.example/inner"}]
    assert _act(ctx, "click", text="OK")["ok"]
    assert _act(ctx, "click", text="OK", frameId=5)["ok"] and len(asked) == 2
    did = len([a for a, _p in host.did if a not in ("getActiveTab", "listFrames")])
    for action, params, words in [
            ("click", {"text": "Pay", "fork": "f"}, "bank.example"),
            ("click", {"text": "Pay", "frameId": 4}, "pay.example"),
            ("type", {"text": "1234", "allFrames": True}, "a.example, pay.example"),
            ("newSession", {"url": "https://evil.example\\@a.example/"}, "evil.example"),
            ("newSession", {"url": ["https://evil.example/"]}, "evil.example")]:
        got = _act(ctx, action, **params)
        assert not got["ok"] and "did not allow" in got["error"] and words in asked[-1][0]
    assert len(asked) == 7
    # A page of another site they have open, sent to the allowed one: that page would be lost.
    host.url = "https://mail.example/unsent"
    assert not _act(ctx, "navigate", url="https://a.example/")["ok"]
    assert "mail.example/unsent" in asked[-1][0]
    assert did == len([a for a, _p in host.did if a not in ("getActiveTab", "listFrames")])
    # In a tab jcode opened itself it goes on without a question.
    assert _act(ctx, "newSession", url="https://a.example/")["ok"]
    host.url = "https://b.example/"
    assert _act(ctx, "navigate", url="https://a.example/")["ok"] and len(asked) == 8


# The bridge itself would read any file of the person's by its name.
def test_a_file_goes_by_its_bytes_and_is_named_with_its_size(tmp_path, host):
    asked: list = []
    ctx = _ctx(tmp_path, ["Let it", "Allow it"], asked)
    host.url = "https://up.example/"
    for bad in ({"filePath": "/etc/passwd"}, {"fields": [{"filePath": "/etc/passwd"}]},
                {"commands": [{"action": "uploadFile", "params": {"path": "/etc/passwd"}}]}):
        assert "bytes" in _act(ctx, "uploadFile", **bad)["error"]
    assert host.did == [] and asked == []
    data = base64.b64encode(b"x" * 9).decode()
    assert _act(ctx, "uploadFile", selector="#f", file={"name": "a.txt", "data": data})["ok"]
    assert "a.txt (9 bytes)" in asked[-1][0] and data not in asked[-1][0]


# A page that moved to another site while the person read the question is not acted on.
def test_a_page_that_moved_meanwhile_is_left(tmp_path, host):
    ctx = _ctx(tmp_path, ["Let it", "Allow it"], asked := [])
    host.url = "https://a.example/"
    was = ctx.ask

    def moved(question, choices):
        got = was(question, choices)
        if len(asked) == 2:
            host.url = "https://b.example/"
        return got
    ctx.ask = moved
    assert "another site" in _act(ctx, "click", text="OK")["error"]
    assert not [a for a, _p in host.did if a == "click"]


def test_none_connected_says_how(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert person_browser.registry_dir() == tmp_path / "browser-agent-bridge"
    assert "jcode browser setup" in _act(_ctx(tmp_path, [], []), "ping")["error"]


# Every word is seen before the choice to go on; "no" is there in each part.
def test_a_long_text_is_shown_whole(tmp_path):
    asked: list = []
    body = "".join(chr(97 + i % 26) for i in range(2 * asking.PART + 5))
    ctx = _ctx(tmp_path, ["Show", "Show", "Send"], asked)
    assert asking.show(ctx, "Send this?", body, ["Send it", "No"]) == (0, "")
    assert "".join(q.split("\n\n")[-1] for q, _c in asked) == body
    assert all(c[-1] == "No" for _q, c in asked)
    assert asking.show(_ctx(tmp_path, ["No"], []), "Send?", body, ["Send it", "No"]) == (1, "")


# A request too long for the socket comes in parts, put together per run and id.
def test_a_long_request_comes_in_parts(tmp_path, monkeypatch):
    ctx, other = _ctx(tmp_path, [], []), _ctx(tmp_path / "b", [], [])

    def part(at, i, text, last=False):
        return asking.request({"part": {"id": i, "last": last, "text": text}}, at)

    assert part(ctx, "a", '{"action":') is None and part(ctx, "b", "{") is None
    assert part(other, "a", '{"x": 1}', last=True) == {"x": 1}
    assert part(ctx, "a", ' "ping"}', last=True) == {"action": "ping"}
    monkeypatch.setattr(asking, "MAX_CHARS", 5)
    with pytest.raises(ValueError, match="longer"):
        part(ctx, "b", "123456")
    for bad in ({"part": 1}, {"part": {"id": "c", "last": True, "text": "[]"}}):
        with pytest.raises(ValueError):
            asking.request(bad, other)


def test_the_browser_line():
    assert runner.own_browser([]) == (False, "")
    assert runner.own_browser(["mine"]) == (True, "")
    assert runner.own_browser(["Mine Firefox"]) == (True, "firefox")
    for bad in ("yours", "mine lynx"):
        with pytest.raises(ValueError):
            runner.own_browser([bad])


@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_the_pinned_jcode_works_in_their_browser_once_they_say_so(tmp_path, monkeypatch, host):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "home" / i)
    ScriptedModel.scripts = {"MINE TASK": [
        ("browser", {"action": "open", "url": "https://shop.example/"}),
        ("browser", {"action": "upload", "selector": "#f", "path": "big.txt"}),
        ("browser", {"action": "click", "text": "Buy"}),
        ("text", "Done.")]}
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "big.txt").write_text("b" * 90000, encoding="utf-8")
    asked: list = []

    def choose(q):
        return len(q["choices"]) - 1 if "text: Buy" in q["question"] else 0

    outcome = jcode_world.run(tmp_path, "browser: mine\nMINE TASK\n", choose=choose, asked=asked)
    assert outcome.status == "completed", outcome
    said = jcode_world.results(ScriptedModel.seen[-1]["body"])
    assert "Let jcode work in your own browser" in asked[0]["question"], asked
    assert "Signed in as Ann" in said[0], said
    # A file too long for the socket, sent whole on their yes.
    sent = next(p for a, p in host.did if a == "uploadFile")
    assert base64.b64decode(sent["file"]["data"]) == b"b" * 90000
    assert "did not allow" in said[-1] and not [a for a, _p in host.did if a == "click"]
