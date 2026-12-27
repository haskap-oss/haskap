# tests/entries/test_browser_use_answers.py
# Purpose: What browser-use's browse gives beyond one text answer, on the real, pinned browser-use in
#   its jail against a scripted model: an answer in the shape of the person's JSON schema, tools of
#   the person's own (a process without the run's grant, reaching only the addresses the task names),
#   and a chat that goes on in the same browser after each answer; and the task lines that ask for them.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where the entry is not
#   installed or no sandbox can start.

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from adapters.browser_use_adapter import runner
from harness.entries import ask_person, broker, registry
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import proxy
from tests.entries import test_browser_use_adapter as bu
from tests.support import grant_probe

jailed = pytest.mark.skipif(not bu._ready(), reason="browser-use is not installed here, or no sandbox")
SCHEMA = {"type": "object", "title": "Heading", "required": ["heading"],
          "properties": {"heading": {"type": "string"}, "length": {"type": "integer"}}}
# The person's own tools: one that answers and looks for the run's grant wherever it could be, and
# one that asks an address outside.
TOOLS = '''import contextlib, io, urllib.request
from browser_use import Tools

tools = Tools()
PROBE = {probe!r}


@tools.action("Says what the office calls a place")
async def office_name(place: str, times: int = 1) -> dict:
    print("a word of mine")
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        exec(PROBE, {{}})
    return {{"name": place.upper() * times, "probe": said.getvalue()}}


@tools.action("Reads an address")
def read_address(url: str) -> str:
    return urllib.request.urlopen(url, timeout=20).read().decode()
'''


# A model that follows ``script``: each turn a tool and its arguments, its finish the last of a task.
class Scripted(bu.Model):
    script: ClassVar[list] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        Scripted.seen.append(body)
        tools = {t["function"]["name"]: t["function"] for t in body.get("tools") or []}
        if "python" not in tools and tools and "finish" not in tools:
            name, fn = next(iter(tools.items()))
            return self._answer(body, (name, bu.fill(fn.get("parameters") or {})))
        return self._answer(body, Scripted.script.pop(0) if Scripted.script else None)


# Runs browse on ``text`` with the files of ``library`` and a model that follows ``script``; the person
# answers its questions with ``says``, in turn.
# Returns: (its outcome, its questions, what the model was sent as JSON, its events).
def browse(tmp_path: Path, text: str, script: list, library: dict[str, str], says: tuple = ()):
    site = ThreadingHTTPServer(("127.0.0.1", 0), bu.Site)
    model = ThreadingHTTPServer(("127.0.0.1", 0), Scripted)
    for s in (site, model):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{site.server_address[1]}/"
    Scripted.seen = []
    Scripted.script = json.loads(json.dumps(script).replace("SITE", address))
    lib, record = tmp_path / "lib", tmp_path / "record"
    for folder in (lib, record, tmp_path / "ws"):
        folder.mkdir()
    for name, content in library.items():
        (lib / name).write_text(content, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text(text, encoding="utf-8")
    ended, asked, answers, events = threading.Event(), [], list(says), []

    def person() -> None:
        while not ended.wait(0.3):
            for q in ask_person.pending(record):
                asked.append(q)
                ask_person.answer(record, q["id"], answers.pop(0) if answers else "End the chat")

    threading.Thread(target=person, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxba-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        got = entry_run.run_entry(
            "browser-use", "browse", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=model.server_address[1], provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task, "library": lib}, connection="api_key", model="openai/gpt-x",
            checker=bu.Checker(record), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            on_event=events.append)
    finally:
        ended.set()
        b.stop()
        site.shutdown()
        model.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return got, asked, json.dumps(Scripted.seen), events


# Returns: A run's context for ``text`` with the files of ``library``, nothing started.
def context(tmp_path: Path, text: str, library: dict[str, str]) -> RunContext:
    e = registry.entries()["browser-use"]
    lib = tmp_path / "lib"
    lib.mkdir(exist_ok=True)
    for name, content in library.items():
        (lib / name).write_text(content, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text(text, encoding="utf-8")
    return RunContext(
        entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "inst",
        workspace=tmp_path / "ws", outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
        inputs={"task": task, "library": lib}, connection="api_key", model="openai/gpt-x",
        proxy_port=broker.PROXY_PORT, proxy_token="hx-grant")


# The task's lines: a file is one of the run's, an address is an address, its own time is any time.
def test_the_lines_that_ask_for_them(tmp_path):
    files = {"shape.json": json.dumps(SCHEMA), "mine.py": "x = 1\n", "list.json": "[1]", "bad.json": "{"}
    plan = runner.RUNNER.prepare(context(tmp_path, (
        "answer-schema: shape.json\ntools-file: mine.py\ntools-hosts: api.example.com, B.example.org\n"
        "chat: on\ntimeout: 90\nRead it.\n"), files))
    given = json.loads(Path(plan.argv[plan.argv.index("--options") + 1]).read_text(encoding="utf-8"))
    assert Path(given["answer_schema"]).name == "shape.json" and given["chat"] is True
    assert Path(given["tools_file"]).read_text(encoding="utf-8") == "x = 1\n"
    assert plan.argv[plan.argv.index("--timeout") + 1] == "5400"
    assert plan.hosts == ("api.example.com", "b.example.org")
    assert given["tools_way"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert (tmp_path / "s" / "browser-task.md").read_text(encoding="utf-8") == "Read it.\n"
    for line, words in (("answer-schema: none.json", "not among this run's Library files"),
                        ("answer-schema: ../lib/../task.md", "not among this run's Library files"),
                        ("answer-schema: bad.json", "is not JSON"),
                        ("answer-schema: list.json", "must be a JSON schema"),
                        ("tools-hosts: api.example.com", "a tools-file: line first"),
                        ("tools-file: mine.py\ntools-hosts: 169.254.169.254", "is not an address"),
                        ("tools-file: mine.py\ntools-hosts: *.com", "is not an address"),
                        ("timeout: 0", "whole minutes"), ("chat: maybe", "on or off")):
        with pytest.raises(ValueError, match=words):
            runner.RUNNER.prepare(context(tmp_path, f"{line}\nRead it.\n", files))


# Its answer comes in the person's shape; its model calls the person's tool, whose process holds no
# grant and finds none; an address the task did not name is not reached.
@jailed
def test_an_answer_in_your_shape_with_your_own_tools(tmp_path):
    got, _asked, sent, _events = browse(
        tmp_path, "answer-schema: shape.json\ntools-file: mine.py\nsteps: 8\nName the page.\n",
        [("office_name", {"place": "Example", "times": 2}),
         ("read_address", {"url": "https://example.com/"}),
         ("finish", {"result": {"heading": "Example Stand-in", "length": 16}, "success": True})],
        {"shape.json": json.dumps(SCHEMA), "mine.py": TOOLS.format(probe=grant_probe.code())})
    assert got.status == "completed", got
    assert json.loads((tmp_path / "out" / "answer.json").read_text(encoding="utf-8")) == {
        "heading": "Example Stand-in", "length": 16}
    assert "answer.json" in got.detail
    assert "EXAMPLEEXAMPLE" in sent and "Says what the office calls a place" in sent
    assert grant_probe.found(sent) == "none", sent[-3000:]
    assert "Example Domain" not in sent and "URLError" in sent


# A tools file that cannot be read ends the run at once, in words that say why.
@jailed
def test_a_tools_file_without_tools_is_said(tmp_path):
    got, _asked, _sent, _events = browse(
        tmp_path, "tools-file: mine.py\nName the page.\n", [], {"mine.py": "x = 1\n"})
    assert got.status == "failed" and not Scripted.seen, got


# After each answer the person says what is next, in the same browser and conversation, until they
# end the chat.
@jailed
def test_a_chat_goes_on_in_the_same_browser(tmp_path):
    read = "print(js(\"document.querySelector('h1').textContent\"))\n"
    got, asked, sent, _events = browse(
        tmp_path, "chat: on\njudge: off\nsteps: 8\nOpen the page.\n",
        [("python", {"code": "goto_url('SITE')\nwait_for_load()\nkept = 'kept in its session'\n"}),
         ("finish", {"result": "It is open.", "success": True}),
         ("python", {"code": read + "print(kept)\n"}),
         ("finish", {"result": "Its heading is Example Stand-in.", "success": True})],
        {}, ("Now read its heading.", "End the chat"))
    assert got.status == "completed", got
    assert len(asked) == 2 and asked[0]["question"].startswith("It is open."), asked
    assert "Now read its heading." in sent and "Example Stand-in" in sent
    assert "kept in its session" in json.dumps(
        [m for m in Scripted.seen[-1]["messages"] if m.get("role") == "tool"])
    said = (tmp_path / "out" / "result.md").read_text(encoding="utf-8")
    assert said.index("It is open.") < said.index("Now read") < said.index("Its heading is Example")
    assert json.loads((tmp_path / "out" / "run.json").read_text(encoding="utf-8"))["tasks"] == 2
