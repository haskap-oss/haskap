# tests/entries/test_jcode_mac_computer.py
# Purpose: Tests jcode's macos_computer_use tool (adapters/jcode_adapter/mac_computer.py): the same
#   tool as upstream's, what is asked of the person first, and one call of a tool done by the real
#   pinned jcode outside its jail. No Mac is needed: what only a Mac does (the tool itself, and
#   AppleScript) is stood in for, and that call is made with another of its tools that gives a picture.
# Used by: pytest.

from __future__ import annotations

import base64
import json
import re
import struct
import types
import zlib

import pytest

from adapters.jcode_adapter import mac_computer, runner
from harness.entries import homes, install, registry
from tests.support import jcode_world
from tests.support.jcode_world import ScriptedModel

SHIM = runner.SHIM / "macos_computer_use.json"


# Returns: A PNG picture, 2 by 2.
def _png() -> bytes:
    def part(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(
            ">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + part(b"IDAT", zlib.compress(b"\0" + b"\xff\0\0" * 2 + b"\0" + b"\xff\0\0" * 2))
            + part(b"IEND", b""))


# Returns: The Rust source of upstream's tool, its lines' continuations joined.
def _source() -> str:
    path = (registry.get("jcode").source_dir / "crates" / "jcode-app-core" / "src" / "tool"
            / "computer" / "mod.rs")
    return re.sub(r"\\\n\s*", "", path.read_text(encoding="utf-8"))


# A Mac standing in: its calls in ``mac.done``, the person's answers from ``mac.choose``.
@pytest.fixture
def mac(monkeypatch, tmp_path):
    here = types.SimpleNamespace(done=[], asked=[], scripts=[], choose=lambda q, c: 0)
    monkeypatch.setattr(mac_computer, "sys", types.SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(mac_computer, "_ALLOWED", {})

    def tool(program, name, given, timeout_s=0):
        assert name == "macos_computer_use"
        here.done.append(given)
        if given["action"] == "screenshot":
            return "Captured main display", [("image/png", base64.b64encode(_png()).decode())]
        return f"did {given['action']}", []

    def script(text):
        here.scripts.append(text)
        return "77"

    monkeypatch.setattr(mac_computer, "tool", tool)
    monkeypatch.setattr(mac_computer, "_osascript", script)
    monkeypatch.setattr(install, "installed", lambda _e: tmp_path)

    def ask(question, choices):
        here.asked.append((question, choices))
        n = here.choose(question, choices)
        return {"answered": n is not None, "choice": n, "why": "the time ran out"}

    here.ctx = types.SimpleNamespace(folder=tmp_path / "senders", ask=ask,
                                     entry=registry.get("jcode"),
                                     record=tmp_path / "record" / "hosts.jsonl")
    # Returns: (whether it was done, its words, its pictures) of one call.
    def do(**given):
        got = mac_computer.act({"input": given}, here.ctx)
        said = json.loads(got["text"])
        return got["sent"], said["text"], said["pictures"]
    here.do = do
    return here


def test_the_tool_is_upstreams_own():
    source, ours = _source(), json.loads(SHIM.read_text(encoding="utf-8"))
    said = re.search(r'fn description\(&self\) -> &str \{\s*"(.*?)"\s*\n    \}', source).group(1)
    assert ours["description"] == said and ours["name"] == mac_computer.NAME
    text = source[source.index("json!({", source.index("fn parameters_schema")) + 6:]
    schema, _ = json.JSONDecoder().raw_decode(
        text.replace("super::intent_schema_property()", "null"))
    del schema["properties"]["intent"]
    assert ours["inputSchema"] == schema


# Every action upstream says changes something is asked, and every one it has is known here.
def test_what_only_looks_is_what_upstream_does_not_call_a_change():
    source = _source()
    changes = set(re.findall(r'"(\w+)"', re.search(
        r"fn is_mutating.*?matches!\((.*?)\)\n", source, re.DOTALL).group(1)))
    dispatch = source[source.index("fn dispatch("):source.index("other => bail!(")]
    actions = {a for arm in re.findall(r'^        ((?:"\w+"(?: \| )?)+) =>', dispatch, re.MULTILINE)
               for a in re.findall(r'"(\w+)"', arm)}
    assert len(actions) > 40 and changes < actions
    assert actions - changes == mac_computer.LOOKS
    assert (mac_computer.SCRIPTS | mac_computer.TO_THE_FRONT) <= changes


def test_looking_is_asked_once_and_each_change_shown_whole(mac):
    assert mac.do(action="discover")[0] and not mac.asked
    ok, text, pictures = mac.do(action="screenshot", intent="to see")
    assert ok and pictures[0]["type"] == "image/png" and "Captured" in text
    assert len(mac.asked) == 1 and "screen" in mac.asked[0][0]
    assert mac.do(action="ui", app="Notes")[0] and len(mac.asked) == 1
    assert mac.done[1] == {"action": "screenshot"}
    # A click: shown, then done with the app that was in front put back.
    assert mac.do(action="click", x=3, y=4)[0]
    assert "x: 3" in mac.asked[-1][0] and "y: 4" in mac.asked[-1][0]
    assert mac.scripts == [mac_computer._FRONT, mac_computer._TO_FRONT.format("77")]
    # "All but its scripts": no more questions, but for a script, shown whole.
    mac.choose = lambda q, c: 1
    assert mac.do(action="type", text="hello")[0]
    n = len(mac.asked)
    assert mac.do(action="quit_app", app="Notes")[0] and len(mac.asked) == n
    script = 'do shell script "echo hi"'
    ok, text, _ = mac.do(action="run_applescript", script=script)
    assert not ok and "did not allow" in text and script in mac.asked[-1][0]
    assert len(mac.asked[-1][1]) == 2 and mac.done[-1]["action"] == "quit_app"
    kept = [json.loads(x) for x in (mac.ctx.folder / mac_computer.RECORD).read_text(
        "utf-8").splitlines()]
    assert [(k["asked"], k["decision"]) for k in kept] == [
        ("use", "yes"), ("click", "yes"), ("type", "yes"), ("run_applescript", "no")]


def test_without_a_yes_nothing_is_done(mac):
    for answer in (1, None):
        mac.choose = lambda q, c, a=answer: a
        ok, _, pictures = mac.do(action="screenshot")
        assert not ok and not pictures and not mac.done
    mac.choose = lambda q, c: 0 if len(c) == 2 and "screen" in q else len(c) - 1
    assert not mac.do(action="click", x=1, y=1)[0] and not mac.done
    assert mac.do(action="click", x=1, y=1, dry_run=True)[0]


# A click it was allowed cannot answer a question of the run that waits on the same screen.
def test_nothing_is_done_while_another_question_waits(mac, monkeypatch):
    mac.ctx.record.parent.mkdir()
    from harness.entries import ask_person

    waiting = []
    monkeypatch.setattr(ask_person, "pending", lambda _run: waiting)
    mac.choose = lambda q, c: 1 if len(c) == 3 else 0
    assert mac.do(action="click", x=1, y=1)[0]
    waiting.append({"id": "q"})
    ok, text, _ = mac.do(action="click", x=1, y=1)
    assert not ok and "is waiting" in text and len(mac.done) == 1
    assert mac.do(action="screenshot")[0]


# Nor one of another run on the same page; a question its run left behind long ago stops nothing.
def test_nothing_is_done_while_another_run_asks(mac):
    from harness.entries import ask_person

    other = mac.ctx.record.parent.parent / "another-run"
    mac.choose = lambda q, c: 1 if len(c) == 3 else 0
    ask_person.ask(other, "Long ago?", max_s=0)
    assert mac.do(action="click", x=1, y=1)[0]
    q = ask_person.ask(other, "Pay this?", ["Yes", "No"])
    ok, text, _ = mac.do(action="click", x=1, y=1)
    assert not ok and "is waiting" in text and len(mac.done) == 1
    ask_person.finish(other, q["id"], "withdrawn")
    assert mac.do(action="click", x=1, y=1)[0]


def test_it_is_offered_on_a_mac_alone(monkeypatch):
    asks = types.SimpleNamespace(asks=True)
    assert mac_computer.offered(asks) == (mac_computer.sys.platform == "darwin")
    monkeypatch.setattr(mac_computer, "sys", types.SimpleNamespace(platform="darwin"))
    assert mac_computer.offered(asks) and not mac_computer.offered(types.SimpleNamespace(asks=False))
    monkeypatch.setattr(mac_computer, "sys", types.SimpleNamespace(platform="linux"))
    got = mac_computer.act({"input": {"action": "screenshot"}}, None)
    assert not got["sent"] and "only supported on macOS" in got["text"]


# The real pinned jcode does one call of one tool for Haskap, and its words and picture come back.
@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_the_real_jcode_does_one_call_and_gives_its_picture(tmp_path):
    entry = registry.get("jcode")
    program = install.program(entry, install.installed(entry))
    (tmp_path / "red.png").write_bytes(_png())
    text, pictures = mac_computer.tool(program, "read", {"file_path": str(tmp_path / "red.png")})
    assert "red.png" in text
    ((kind, data),) = pictures
    assert kind.startswith("image/") and len(base64.b64decode(data)) > 20
    # Its tool's own error is its words.
    assert "File not found" in mac_computer.tool(
        program, "read", {"file_path": str(tmp_path / "no")})[0]
    if mac_computer.sys.platform != "darwin":
        words, _ = mac_computer.tool(program, mac_computer.NAME, {"action": "screenshot"})
        assert "Unknown tool: macos_computer_use" in words


# In a real run: the tool in its jail, its picture seen by the model through jcode's read tool.
@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_a_real_run_sees_the_screen_and_clicks_on_a_yes(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "home" / i)
    done, asked, heard = [], [], []
    monkeypatch.setattr(mac_computer, "sys", types.SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(mac_computer, "_osascript", lambda _t: "")

    def tool(program, name, given, timeout_s=0):
        done.append(given)
        return ("Captured", [("image/png", base64.b64encode(_png()).decode())]) \
            if given["action"] == "screenshot" else ("clicked at (1, 2)", [])

    monkeypatch.setattr(mac_computer, "tool", tool)
    use = "mcp__jcode__macos_computer_use"
    ScriptedModel.scripts = {"Look at the screen": [
        (use, {"action": "screenshot"}),
        lambda r: ("read", {"file_path": re.search(r"picture is in (\S+):", r[-1]).group(1)}),
        (use, {"action": "click", "x": 1, "y": 2}),
        lambda r: (heard.extend(r), ("text", "Done."))[1]]}
    got = jcode_world.run(tmp_path, "Look at the screen", asked=asked, choose=lambda q: 0)
    assert got.status == "completed", got
    assert [d["action"] for d in done] == ["screenshot", "click"] and len(asked) == 2
    assert "clicked at (1, 2)" in heard[-1]
    assert "data:image/" in json.dumps(ScriptedModel.seen[2]["body"]["messages"])
