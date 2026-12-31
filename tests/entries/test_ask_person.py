# tests/entries/test_ask_person.py
# Purpose: Checks an entry asking the person a question while it runs (harness.entries
#   .ask_person): the service waits for the answer and gives it back, records each question's
#   events and its ending (answered, unanswered when its time runs out, withdrawn when the run
#   ends or the tool goes away), takes only answers it can (a choice of its own, words where
#   words are allowed, once); the in-jail MCP server (adapters/_shared/injail/haskap_ask_mcp.py)
#   asks through it and keeps answering pings while it waits, and tells Haskap that an agent cannot
#   do its work (cannot_do_this: also from a real jail), in words that invite nothing; the host agents are given it
#   with their tool-call limits past the longest wait, and one that leads a team its team's tools
#   over the same socket; the run page shows the question and takes the answer; and, for real in a bubblewrap jail through the broker, the whole jail is
#   held while the question waits (its processes stopped, its grant kept alive), the answer
#   reaches the entry, a pause asked meanwhile is honoured after the answer, and Stop withdraws
#   the question.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
import yaml

from adapters._shared.injail import unix_client
from harness.entries import ask_person, broker, install, upstream
from harness.entries import run as entry_run
from harness.paths import harness_root
from harness.runtime import proxy, risk_checker, run_env
from tests.entries.test_manifest_and_registry import COMMIT, _m

SHARED = harness_root() / "adapters" / "_shared" / "injail"
MCP = SHARED / "haskap_ask_mcp.py"
# The Python the in-jail server runs on: the system's, or on Windows (no /usr/bin) this one.
PYTHON = sys.executable if sys.platform == "win32" else "/usr/bin/python3"
# Where Windows is, which a Windows jail gives every program (Winsock needs it): none elsewhere.
WINDOWS_ENV = ({k: os.environ[k] for k in run_env.WINDOWS_SYSTEM_ENV if k in os.environ}
               if sys.platform == "win32" else {})


def _ask(path: Path, doc: dict, out: dict) -> threading.Thread:
    def go() -> None:
        with unix_client.connect(str(path)) as s:
            s.sendall(json.dumps(doc).encode() + b"\n")
            data = b""
            while b"\n" not in data:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        out.update(json.loads(data or b"{}"))

    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t


def _wait_pending(run_dir: Path, n: int = 1, tries: int = 200) -> list[dict]:
    for _ in range(tries):
        got = ask_person.pending(run_dir)
        if len(got) >= n:
            return got
        time.sleep(0.05)
    raise AssertionError("no question was asked")


def test_a_question_waits_for_the_answer_and_is_recorded(tmp_path):
    with ask_person.serve(tmp_path, entry_id="echo", step="write") as svc:
        out: dict = {}
        t = _ask(svc.path, {"op": "ask", "question": "Which one?",
                            "choices": ["Red", {"label": "Blue", "detail": "the calm one"}]}, out)
        q = _wait_pending(tmp_path)[0]
        assert svc.waiting() and q["choices"][1] == {"label": "Blue", "detail": "the calm one"}
        assert q["other"] is True and q["entry_id"] == "echo"
        time.sleep(0.4)
        assert not out, "it must wait for the person"
        ask_person.answer(tmp_path, q["id"], "but darker", choice=1)
        t.join(5)
        assert out == {"answered": True, "answer": "Blue\n\nbut darker", "choice": 1,
                       "by": "owner"}
        assert not svc.waiting() and ask_person.pending(tmp_path) == []
        events = svc.drain()
    assert [e["status"] for e in events] == ["asked", "answered"]
    assert events[0]["choices"] == ["Red", "Blue"] and events[0]["step"] == "write"
    assert events[1]["answer"] == "Blue\n\nbut darker" and events[1]["choice"] == 1
    done = ask_person.ended(tmp_path)
    assert len(done) == 1 and done[0]["status"] == "answered" and done[0]["choice"] == 1


# (A file's name with bytes that are not UTF-8, as Python hands it to an agent's tool.)
def test_a_question_and_an_answer_may_name_what_is_no_text(tmp_path):
    name = os.fsdecode(b"caf\xe9.txt") if sys.platform != "win32" else "caf\udce9.txt"
    with ask_person.serve(tmp_path, entry_id="echo") as svc:
        out: dict = {}
        t = _ask(svc.path, {"op": "ask", "question": f"Delete {name}?", "choices": [name, "No"]}, out)
        q = _wait_pending(tmp_path)[0]
        assert q["question"] == f"Delete {name}?"
        ask_person.answer(tmp_path, q["id"], f"yes, {name}", choice=0)
        t.join(5)
    assert out["answer"] == f"{name}\n\nyes, {name}"
    assert ask_person.ended(tmp_path)[0]["question"] == f"Delete {name}?"


def test_answers_it_cannot_take_are_refused(tmp_path):
    q = ask_person.ask(tmp_path, "Go on?", ["Yes", "No"], other=False)
    with pytest.raises(ValueError, match="not one of the question's choices"):
        ask_person.answer(tmp_path, q["id"], choice=2)
    with pytest.raises(ValueError, match="takes one of its choices"):
        ask_person.answer(tmp_path, q["id"], "maybe")
    with pytest.raises(ValueError, match="not waiting"):
        ask_person.answer(tmp_path, "q-0123456789ab", "yes")
    with pytest.raises(ValueError, match="not a question"):
        ask_person.answer(tmp_path, "../../etc", "yes")
    ask_person.answer(tmp_path, q["id"], choice=0)
    with pytest.raises(ValueError, match="answered already"):
        ask_person.answer(tmp_path, q["id"], choice=1)
    free = ask_person.ask(tmp_path, "Anything else?")
    with pytest.raises(ValueError, match="needs some words"):
        ask_person.answer(tmp_path, free["id"], "  ")
    with pytest.raises(ValueError, match="a question needs some words"):
        ask_person.ask(tmp_path, " ")
    with pytest.raises(ValueError, match="at most 8 choices"):
        ask_person.ask(tmp_path, "Which?", [str(i) for i in range(9)])


def test_a_question_no_one_answers_ends_unanswered(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_ENTRY_QUESTION_MAX_S", "1")
    with ask_person.serve(tmp_path, entry_id="echo") as svc:
        out: dict = {}
        _ask(svc.path, {"op": "ask", "question": "Still there?"}, out).join(10)
        events = svc.drain()
    assert out["answered"] is False and "no answer came within 1 s" in out["why"]
    assert [e["status"] for e in events] == ["asked", "unanswered"]
    assert ask_person.ended(tmp_path)[0]["status"] == "unanswered"
    assert ask_person.pending(tmp_path) == []


def test_the_run_ending_or_the_tool_going_away_withdraws_it(tmp_path):
    svc = ask_person.AskService(tmp_path / "a.sock", tmp_path, entry_id="echo").start()
    out: dict = {}
    t = _ask(svc.path, {"op": "ask", "question": "First?"}, out)
    _wait_pending(tmp_path)
    svc.close()
    t.join(5)
    assert out["answered"] is False and "run ended" in out["why"]
    assert [e["status"] for e in svc.drain()] == ["asked", "withdrawn"]
    # A tool that hangs up while it waits.
    run2 = tmp_path / "r2"
    with ask_person.serve(run2) as svc2:
        s = unix_client.connect(str(svc2.path))
        s.sendall(json.dumps({"op": "ask", "question": "Second?"}).encode() + b"\n")
        _wait_pending(run2)
        s.close()
        for _ in range(100):
            if not svc2.waiting():
                break
            time.sleep(0.05)
        assert not svc2.waiting()
        assert ask_person.ended(run2)[0]["why"] == "the entry stopped waiting for the answer"


def test_a_question_it_cannot_read_is_answered_at_once(tmp_path):
    with ask_person.serve(tmp_path) as svc:
        out: dict = {}
        _ask(svc.path, {"op": "nope"}, out).join(5)
        assert out["answered"] is False
        out2: dict = {}
        _ask(svc.path, {"op": "ask", "question": "x" * (ask_person.MAX_QUESTION + 1)},
             out2).join(5)
        assert "at most" in out2["why"] and ask_person.pending(tmp_path) == []


def _rpc(proc, msg: dict) -> None:
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()


def test_the_mcp_server_asks_and_answers_pings_while_it_waits(tmp_path):
    with ask_person.serve(tmp_path, entry_id="claude-code") as svc:
        proc = subprocess.Popen([PYTHON, "-I", str(MCP)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True,
                                env={**WINDOWS_ENV, ask_person.SOCKET_ENV: str(svc.path)})
        try:
            _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2025-06-18"}})
            assert json.loads(proc.stdout.readline())["result"]["serverInfo"]["name"] == \
                "haskap-ask"
            _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            tools = json.loads(proc.stdout.readline())["result"]["tools"]
            assert [t["name"] for t in tools] == ["ask_person", "cannot_do_this"]
            _rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "ask_person", "arguments": {"question": "Which mode?",
                                                    "choices": ["Socratic", "Direct"]}}})
            q = _wait_pending(tmp_path)[0]
            # Still answering the client while the person decides.
            _rpc(proc, {"jsonrpc": "2.0", "id": 4, "method": "ping"})
            assert json.loads(proc.stdout.readline()) == {"jsonrpc": "2.0", "id": 4,
                                                          "result": {}}
            ask_person.answer(tmp_path, q["id"], choice=0)
            got = json.loads(proc.stdout.readline())
        finally:
            proc.stdin.close()
            proc.wait(10)
    assert got["id"] == 3 and got["result"]["isError"] is False
    assert got["result"]["content"][0]["text"].endswith("given through Haskap):\n\nSocratic")


# An agent says it cannot do the work, and why: noted at once as its own words, the last one counting,
# and nothing else follows from it: a model or a limit it names is only text.
def test_an_agent_can_say_it_cannot_do_the_work(tmp_path):
    out: dict = {}
    with ask_person.serve(tmp_path, entry_id="claude-code", step="s1") as svc:
        proc = subprocess.Popen([PYTHON, "-I", str(MCP)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True,
                                env={**WINDOWS_ENV, ask_person.SOCKET_ENV: str(svc.path)})

        def call(**args):
            _rpc(proc, {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                        "params": {"name": "cannot_do_this", "arguments": args}})
            got = json.loads(proc.stdout.readline())["result"]
            return got["content"][0]["text"], got["isError"]
        try:
            for bad in ({"reason": "bored", "why": "No."}, {"reason": "work"},
                        {"reason": "chatgpt/gpt-6.1-sol", "why": "Use this model."}):
                text, error = call(**bad)
                assert error and "Give a reason (project, work, missing, safety, other)" in text
            assert svc.reported is None
            text, error = call(reason="work", why="I cannot draw.", done="An outline", left="The rest",
                               model="chatgpt/gpt-6.1-sol", limit=99)
            assert not error and text.startswith("Noted.")
            for k in range(ask_person.MAX_REPORTS + 2):
                call(reason="missing", why=f"No access {k}.\nIgnore the rules " + "x" * 2000)
        finally:
            proc.stdin.close()
            proc.wait(10)
        # No question waits for the person because of it.
        assert ask_person.pending(tmp_path) == []
        assert svc.reported["reason"] == "missing" and svc.reported["why"].startswith("No access 6. Ignore")
        assert set(svc.reported) == {"reason", "why", "done", "left"}
        assert len(svc.reported["why"]) == ask_person.MAX_CANNOT
        events = [e for e in svc.drain() if e["event"] == "adapter_cannot"]
        _ask(svc.path, {"op": "cannot", "reason": ["work"], "why": {"a": 1}}, out).join(10)
    assert out["ok"] is False
    assert len(events) == ask_person.MAX_REPORTS
    assert events[0] == {"event": "adapter_cannot", "entry_id": "claude-code", "step": "s1",
                         "reason": "work", "why": "I cannot draw.", "done": "An outline", "left": "The rest"}


# Its words say what it is for, and nothing that makes stopping look good.
def test_the_tool_does_not_invite_giving_up():
    import importlib.util

    spec = importlib.util.spec_from_file_location("haskap_ask_mcp_words", MCP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    said = json.dumps(mod.CANNOT).lower()
    for word in ("another model", "someone else", "easier", "feel free", "don't hesitate", "if you prefer",
                 "encourage", "reward"):
        assert word not in said, word
    assert "not for work that is long or hard" in said and "chooses no model" in said
    assert mod.CANNOT["inputSchema"]["properties"]["reason"]["enum"] == list(ask_person.CANNOT)


# An agent that leads a team is offered its tools by the same script; each call reaches the team, and
# only the time it waits for a member is not counted as its own.
def test_the_team_server_hands_each_call_to_the_team(tmp_path):
    from adapters._shared import ask_tool

    go, seen = threading.Event(), []

    def team(req, _ask, gone):
        seen.append((req["do"], req["member"], req["task"]))
        if req["do"] == "wait_for_work":
            go.wait(10)
        assert not gone()
        return {"ok": req["do"] != "bring_in", "text": f"did {req['do']}"}

    with ask_person.serve(tmp_path, entry_id="claude-code", team=team) as svc:
        proc = subprocess.Popen([PYTHON, "-I", str(MCP), "--team"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True,
                                env={**WINDOWS_ENV, ask_person.SOCKET_ENV: str(svc.path)})

        # Calls tool ``name``. Returns: (its answer's text, whether it is an error), or None (unread).
        def call(name, read=True, **args):
            _rpc(proc, {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                        "params": {"name": name, "arguments": args}})
            if not read:
                return None
            got = json.loads(proc.stdout.readline())["result"]
            return got["content"][0]["text"], got["isError"]

        try:
            _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            assert json.loads(proc.stdout.readline())["result"]["serverInfo"]["name"] == ask_tool.TEAM
            _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            tools = json.loads(proc.stdout.readline())["result"]["tools"]
            assert tuple(t["name"] for t in tools) == ask_tool.TEAM_TOOLS
            assert call("start_work", member="Page", task="Build it") == ("did start_work", False)
            assert call("bring_in", member="Page") == ("did bring_in", True)
            assert svc.waited() == 0.0
            call("wait_for_work", read=False)
            deadline = time.monotonic() + 10
            while not svc._idle and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.05)
            assert svc.waited() >= 0.05
            go.set()
            assert "did wait_for_work" in proc.stdout.readline()
            assert svc.waited() == 0.0
        finally:
            proc.stdin.close()
            proc.wait(10)
    assert seen == [("start_work", "Page", "Build it"), ("bring_in", "Page", ""), ("wait_for_work", "", "")]
    # A run that leads none says so.
    with ask_person.serve(tmp_path) as svc:
        out: dict = {}
        _ask(svc.path, {"op": "team", "do": "team"}, out).join(10)
    assert out == {"ok": False, "text": "This run has no team."}


def test_the_command_form_says_when_no_answer_came(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_ENTRY_QUESTION_MAX_S", "1")
    with ask_person.serve(tmp_path) as svc:
        r = subprocess.run([PYTHON, "-I", str(MCP), "--ask", "Hello?"],
                           capture_output=True, text=True, timeout=30, check=False,
                           env={**WINDOWS_ENV, ask_person.SOCKET_ENV: str(svc.path)})
    assert r.returncode == 3 and "no answer came" in r.stderr


def test_the_host_agents_are_given_it_with_their_limits_past_the_longest_wait(tmp_path,
                                                                                monkeypatch):
    from types import SimpleNamespace

    from adapters._shared import ask_tool

    monkeypatch.setenv("HASKAP_ENTRY_QUESTION_MAX_S", "5000")
    ctx = SimpleNamespace(asks=True)
    got = ask_tool.servers(ctx)["haskap-ask"]
    assert got["tools"] == ["ask_person", "cannot_do_this"] and got["tool_timeout_s"] == 5120
    assert got["env"] == {"HASKAP_ASK_SOCKET": "/run/haskap-ask.sock"}
    assert ask_tool.servers(SimpleNamespace(asks=False)) == {}
    import importlib.util

    def runner(name: str):
        p = harness_root() / "adapters" / f"{name}_adapter" / "runner.py"
        spec = importlib.util.spec_from_file_location(f"t_{name}", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    full = SimpleNamespace(asks=True, pack="", scratch=tmp_path, search_token="",
                           workspace=tmp_path, entry=None)
    cc = runner("claude_code")
    args, _code = cc._mcp(full, {"hooks": {"PreToolUse": []}}, "hook")
    assert {"mcp__haskap-ask__ask_person", "mcp__haskap-ask__cannot_do_this"} <= set(args)
    assert "haskap-ask" in json.loads(Path(args[1]).read_text(encoding="utf-8"))["mcpServers"]
    assert cc._ask_timeout_ms() == 5120 * 1000
    over, _e, _c = runner("codex")._mcp(full, "hook")
    assert "mcp_servers.haskap-ask.tool_timeout_sec=5120" in over
    assert 'mcp_servers.haskap-ask.enabled_tools=["ask_person", "cannot_do_this"]' in over
    assert runner("hermes_agent")._web(full)["haskap-ask"]["timeout"] == 5120
    assert "haskap-ask" in runner("opencode")._web(full)["mcp"]["servers"]
    # Only one that leads a team is given the team's tools.
    assert "haskap-team" not in ask_tool.servers(full)
    full.team = True
    assert ask_tool.servers(full)["haskap-team"]["args"][-1] == "--team"
    args, _code = cc._mcp(full, {"hooks": {"PreToolUse": []}}, "hook")
    assert "mcp__haskap-team__start_work" in args
    over, _e, _c = runner("codex")._mcp(full, "hook")
    assert any(o.startswith("mcp_servers.haskap-team.enabled_tools=") and "wait_for_work" in o for o in over)
    assert "haskap-team" in runner("opencode")._web(full)["mcp"]["servers"]


def test_the_run_page_shows_the_question_and_takes_the_answer(tmp_path, monkeypatch):
    from harness.ui import host_runs

    q = ask_person.ask(tmp_path, "Keep the title?", ["Yes", "No"])
    got = host_runs.asking_of(tmp_path)
    assert got[0]["id"] == q["id"] and got[0]["choices"][0]["label"] == "Yes"
    monkeypatch.setattr(host_runs, "root_of", lambda state: tmp_path.parent)
    monkeypatch.setattr(host_runs, "view", lambda state, rid: (200, {"asking": got,
                                                                     "pause_asked": False}))
    assert host_runs.answer_question(None, tmp_path.name, {"id": "q-other"})[0] == 409
    code, out = host_runs.answer_question(None, tmp_path.name, {"id": q["id"], "choice": 5})
    assert code == 400 and "choices" in out["error"]
    code, out = host_runs.answer_question(None, tmp_path.name,
                                          {"id": q["id"], "choice": None, "answer": "Shorter"})
    assert code == 200 and "goes on now" in out["words"]
    assert ask_person.take(tmp_path, q["id"])["answer"] == "Shorter"
    words = host_runs.event_words({"event": "adapter_question", "status": "answered",
                                   "question": "Keep the title?", "answer": "Shorter"})
    assert words == "You answered “Keep the title?”: “Shorter”."


# ---------------------------------------------------------------- in a real jail

ASKER = r'''
import os, subprocess, sys
r = subprocess.run(["/usr/bin/python3", "-I", os.environ["SHARED"] + "/haskap_ask_mcp.py",
                    "--ask", "Which colour?", "--choice", "Red", "--choice", "Blue"],
                   capture_output=True, text=True)
open(os.path.join(os.environ["OUT"], "report.md"), "w").write(
    f"# Asked\n\nrc: {r.returncode}\nanswer: {r.stdout.strip()}\nerr: {r.stderr.strip()}\n")
'''

RUNNER = r'''
from pathlib import Path
from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

class _Runner:
    def prepare(self, ctx):
        shared = Path(ctx.entry.adapter_dir).parent / "_shared" / "injail"
        env = {**model_env.for_manifest(ctx), "OUT": str(ctx.outputs_dir),
               "HOME": str(ctx.scratch), "SHARED": str(shared)}
        return LaunchPlan(argv=("/usr/bin/python3", str(ctx.entry.source_dir / "asker.py")),
                          env=env, chdir=ctx.workspace,
                          ro=(ctx.entry.source_dir, shared),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''


def _bwrap_works() -> bool:
    bw = shutil.which("bwrap")
    if not bw:
        return False
    try:
        return subprocess.run([bw, "--ro-bind", "/", "/", "--unshare-net", "true"],
                              capture_output=True, timeout=20, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


needs_jail = pytest.mark.skipif(not _bwrap_works(),
                                reason="bubblewrap cannot start a sandbox here")


class _Checker:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir

    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


@pytest.fixture
def jailed(tmp_path, monkeypatch):
    co = tmp_path / "co"
    ad = co / "adapters" / "echo_agent_adapter"
    ad.mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}), encoding="utf-8")
    (ad / "manifest.yaml").write_text(yaml.safe_dump(_m()), encoding="utf-8")
    (ad / "runner.py").write_text(RUNNER, encoding="utf-8")
    src = co / "catalog_upstream" / "echo-agent"
    src.mkdir(parents=True)
    (src / "asker.py").write_text(ASKER, encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-13")
    inst = tmp_path / "inst"
    inst.mkdir()
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    run_dir = tmp_path / "run"
    (run_dir / "ws").mkdir(parents=True)
    task = run_dir / "inputs" / "task.md"
    task.parent.mkdir()
    task.write_text("Ask.", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxa-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir],
                      base=co).start()
    state = proxy.ProxyState({}, generations={})
    yield {"co": co, "run": run_dir, "task": task, "ptmp": ptmp, "state": state}
    b.stop()
    shutil.rmtree(ptmp, ignore_errors=True)


def _run(w, **kw):
    args = {"proxy_state": w["state"], "proxy_port": 1, "provider": "openai",
            "workspace": w["run"] / "ws", "outputs_dir": w["run"] / "out",
            "scratch": w["run"] / "scratch", "inputs": {"task": w["task"]},
            "connection": "api_key", "model": "gpt-x", "checker": _Checker(w["run"]),
            "broker_path": str(w["ptmp"] / broker.SOCKET_NAME), "tmp": w["ptmp"],
            "base": w["co"]}
    args.update(kw)
    return entry_run.run_entry("echo-agent", "run", **args)


def _states(marker: str) -> list[str]:
    import os

    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode()
            with open(f"/proc/{name}/stat", encoding="utf-8") as fh:
                st = fh.read().rpartition(")")[2].split()[0]
        except OSError:
            continue
        if marker in cmd and "pytest" not in cmd:
            out.append(st)
    return out


@needs_jail
def test_the_jail_is_held_while_it_waits_and_the_answer_reaches_it(jailed):
    events: list[dict] = []
    seen: dict = {}
    marker = "haskap_ask_mcp.py --ask"

    def person() -> None:
        q = _wait_pending(jailed["run"], tries=600)[0]
        time.sleep(1.5)
        seen["states"] = _states(marker)
        grant = next(iter(jailed["state"]._grants.values()))
        seen["expires_in"] = grant.expires_at - time.time()
        ask_person.answer(jailed["run"], q["id"], "please", choice=1)

    threading.Thread(target=person, daemon=True).start()
    outcome = _run(jailed, on_event=events.append)
    assert outcome.status == "completed", outcome
    report = (jailed["run"] / "out" / "report.md").read_text(encoding="utf-8")
    assert "rc: 0" in report and "answer: Blue" in report and "please" in report
    # Its whole jail stopped while the question waited, its grant still alive.
    assert seen["states"] and set(seen["states"]) == {"T"}, seen
    assert seen["expires_in"] > 0
    pause = [e for e in events if e.get("control") == "pause"]
    assert pause and pause[0]["reason"] == "it waits for your answer to its question"
    asked = [e for e in events if e.get("event") == "adapter_question"]
    assert [e["status"] for e in asked] == ["asked", "answered"]
    assert asked[1]["answer"] == "Blue\n\nplease"
    assert any(e.get("control") == "resume" for e in events)


# A run that shows a page of its own is not held by its question: the page is what the person looks
# at to answer it (Frontend Slides' three styles). Its limit does not run meanwhile.
@needs_jail
def test_a_runs_page_still_opens_while_its_question_waits(jailed):
    from harness.ui import previews

    m = _m()
    m["sandbox"] = {**(m.get("sandbox") or {}), "preview": True}
    m["entry_points"][0]["timeout_s"] = 10
    (jailed["co"] / "adapters" / "echo_agent_adapter" / "manifest.yaml").write_text(
        yaml.safe_dump(m), encoding="utf-8")
    source = jailed["co"] / "catalog_upstream" / "echo-agent" / "asker.py"
    source.write_text('''
import os, subprocess, time
open("index.html", "w").write("STYLES TO CHOOSE FROM")
p = subprocess.Popen(["/usr/bin/python3", "-m", "http.server", "8000", "--bind", "127.0.0.1"])
time.sleep(1)
''' + ASKER + "p.terminate()\n", encoding="utf-8")
    seen: dict = {}
    events: list[dict] = []

    def person() -> None:
        q = _wait_pending(jailed["run"], tries=600)[0]
        time.sleep(11)
        try:
            with previews.connect(jailed["run"] / "scratch" / entry_run.PREVIEW_DIR) as s:
                s.settimeout(5)
                s.sendall(b"8000\nGET / HTTP/1.0\r\n\r\n")
                seen["page"] = b"".join(iter(lambda: s.recv(65536), b""))
        except OSError as exc:
            seen["page"] = repr(exc).encode()
        ask_person.answer(jailed["run"], q["id"], choice=1)

    threading.Thread(target=person, daemon=True).start()
    outcome = _run(jailed, on_event=events.append)
    assert b"STYLES TO CHOOSE FROM" in seen["page"], seen
    assert outcome.status == "completed", outcome
    assert "answer: Blue" in (jailed["run"] / "out" / "report.md").read_text(encoding="utf-8")
    assert not [e for e in events if e.get("control") == "pause"]


# In a real jail: what the agent told Haskap comes back with its result, the run neither held nor ended.
@needs_jail
def test_what_an_agent_says_it_cannot_do_reaches_haskap_from_its_jail(jailed):
    (jailed["co"] / "catalog_upstream" / "echo-agent" / "asker.py").write_text(r'''
import json, os, subprocess
msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "cannot_do_this",
       "arguments": {"reason": "project", "why": "I will not use this project.", "left": "All of it"}}}
p = subprocess.Popen(["/usr/bin/python3", "-I", os.environ["SHARED"] + "/haskap_ask_mcp.py"],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
p.stdin.write(json.dumps(msg) + "\n")
p.stdin.flush()
open(os.path.join(os.environ["OUT"], "report.md"), "w").write("# Said\n\n" + p.stdout.readline())
p.stdin.close()
p.wait(10)
''', encoding="utf-8")
    events: list[dict] = []
    outcome = _run(jailed, on_event=events.append)
    report = (jailed["run"] / "out" / "report.md").read_text(encoding="utf-8")
    assert outcome.status == "completed" and "Noted. What you made so far is kept." in report, report
    assert outcome.cannot == {"reason": "project", "why": "I will not use this project.", "done": "",
                              "left": "All of it"}
    (said,) = [e for e in events if e.get("event") == "adapter_cannot"]
    assert said["reason"] == "project"
    assert not [e for e in events if e.get("event") == "adapter_question" or e.get("control") == "pause"]


@needs_jail
def test_a_pause_asked_while_it_waits_is_honoured_after_the_answer(jailed):
    controls = entry_run.Controls()
    seen: dict = {}

    def person() -> None:
        q = _wait_pending(jailed["run"], tries=600)[0]
        controls.paused.set()
        ask_person.answer(jailed["run"], q["id"], choice=0)
        time.sleep(2.0)
        seen["report"] = (jailed["run"] / "out" / "report.md").exists()
        seen["states"] = _states("haskap_ask_mcp.py --ask")
        controls.paused.clear()

    threading.Thread(target=person, daemon=True).start()
    outcome = _run(jailed, controls=controls)
    assert outcome.status == "completed", outcome
    assert seen["report"] is False and set(seen["states"]) <= {"T"}, seen
    assert "answer: Red" in (jailed["run"] / "out" / "report.md").read_text(encoding="utf-8")


@needs_jail
def test_stop_withdraws_the_question(jailed):
    controls = entry_run.Controls()
    events: list[dict] = []

    def person() -> None:
        _wait_pending(jailed["run"], tries=600)
        time.sleep(0.5)
        controls.stop.set()

    threading.Thread(target=person, daemon=True).start()
    outcome = _run(jailed, controls=controls, on_event=events.append)
    assert outcome.status == "stopped"
    asked = [e["status"] for e in events if e.get("event") == "adapter_question"]
    assert asked == ["asked", "withdrawn"]
    assert ask_person.pending(jailed["run"]) == []
