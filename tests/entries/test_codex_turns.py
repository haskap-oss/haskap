# tests/entries/test_codex_turns.py
# Purpose: What Codex's own runs do that `codex exec` does not (adapters/codex_adapter/own_runs.py,
#   shim/codex_turns.py), each seen with the real, pinned Codex in its own bubblewrap jail against
#   the Responses API stand-in: its questions and a tool server's put to the person, a goal worked
#   on over several turns, a second-version sub-agent waited for (its commands checked too), a
#   picture made through Haskap's image route, a kept session gone on with, memories written from
#   an earlier session and read by a later one, a project's plugin through Haskap's checks, the
#   project's own configuration not loaded unasked, and its own terminal in the live preview.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where Codex is not installed or no
#   sandbox can start; Linux only.

from __future__ import annotations

import base64
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from harness.entries import ask_person, broker, homes, install, registry
from harness.entries import run as entry_run
from harness.runtime import images, proxy, risk_checker, toolchains
from tests.support import agent_runs, grant_probe
from tests.support.standin_responses import Responses, call, text

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAA"
                       "ABJRU5ErkJggg==")


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.entries().get("codex")
    return (sys.platform.startswith("linux") and e is not None
            and install.installed(e) is not None and _bwrap_works())


pytestmark = pytest.mark.skipif(not _ready(), reason="Codex is missing here, or no sandbox")


# Haskap's safety check: refuses what names "blocked", and keeps what it was asked.
class Checker:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def check(self, action, **kw):
        self.asked.append(action.command)
        ok = "blocked" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "this is off limits")


# What one run left: its outcome, the requests its model got, its events and its safety check.
class Ran:
    def __init__(self, outcome, stand, checker, folder, events) -> None:
        self.outcome, self.checker, self.folder, self.events = outcome, checker, folder, events
        self.requests = [r["body"] for r in stand.responses()]
        self.all = stand.requests

    # Returns: The outputs its model was given for its calls, as one text.
    def results(self) -> str:
        return json.dumps([i for b in self.requests for i in b.get("input") or []
                           if str(i.get("type", "")).endswith("_output")])


# Runs Codex's ``change`` on ``task`` in ``folder``/ws, its model ``script``, the person's answers
# ``answers`` in order.
def run_codex(folder: Path, script, task: str, *, answers=(), model="gpt-5.4", setup=None,
              other=None, project=agent_runs.PROJECT) -> Ran:
    (folder / "ws").mkdir(parents=True, exist_ok=True)
    if setup is not None:
        setup(folder / "ws")
    stand = Responses(script)
    stand.other = other
    checker = Checker()
    events: list[dict] = []
    (folder / "task.md").write_text(task, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxt-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[folder]).start()
    over = threading.Event()

    # Answers each question of the run as it comes.
    def person():
        left = list(answers)
        while not over.is_set() and left:
            for q in ask_person.pending(folder):
                a = left.pop(0)
                labels = [c["label"] for c in q.get("choices") or []]
                if a in labels:
                    ask_person.answer(folder, q["id"], choice=labels.index(a))
                else:
                    ask_person.answer(folder, q["id"], a)
            time.sleep(0.05)

    threading.Thread(target=person, daemon=True).start()
    checker.run_dir = folder
    try:
        outcome = entry_run.run_entry(
            "codex", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=folder / "ws",
            outputs_dir=folder / "out", scratch=folder / "scratch",
            inputs={"task": folder / "task.md"}, connection="api_key", model=f"openai/{model}",
            checker=checker, broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            on_event=events.append, project=project)
    finally:
        over.set()
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    return Ran(outcome, stand, checker, folder, events)


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda entry_id: _made(tmp_path / "homes" / entry_id))


def _made(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


# A script giving ``steps`` in order, the last from then on.
def steps(*replies):
    return lambda body, n: replies[min(n, len(replies) - 1)]


def test_its_commands_are_checked_and_never_hold_the_grant(tmp_path):
    got = run_codex(tmp_path, steps(
        call("exec_command", {"cmd": f"echo hi > made.txt; {grant_probe.command()} > probe.txt"}),
        call("exec_command", {"cmd": "touch blocked.txt"}), text("Done.")), "Make it.\n")
    ws = tmp_path / "ws"
    assert got.outcome.status == "completed", got.outcome
    assert (ws / "made.txt").read_text() == "hi\n" and not (ws / "blocked.txt").exists()
    assert "Haskap's safety check did not allow" in got.results()
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    assert (tmp_path / "out" / "last_message.md").read_text() == "Done."
    # Its session is kept, and nothing kept holds the run's grant.
    assert "codex: --resume" in got.outcome.detail
    kept = tmp_path / "homes" / "codex" / "by-project" / agent_runs.PROJECT / "codex"
    assert list(kept.glob("sessions/**/*.jsonl"))
    assert not any(b"hx-" in p.read_bytes() for p in kept.rglob("*") if p.is_file())


def test_its_question_goes_to_the_person(tmp_path):
    got = run_codex(tmp_path, steps(
        call("request_user_input", {"questions": [{
            "id": "c", "header": "Colour", "question": "Which colour?", "options": [
                {"label": "Blue", "description": "calm"},
                {"label": "Red", "description": "loud"}]}]}), text("ok")),
        "Paint it.\n", answers=["Blue"])
    assert got.outcome.status == "completed", got.outcome
    assert '\\"Blue\\"' in got.results(), got.results()


def test_a_goal_goes_on_until_it_is_done(tmp_path):
    got = run_codex(tmp_path, steps(
        text("Part one."), text("Part two."), call("update_goal", {"status": "complete"}),
        text("All done.")), "Finish it all.\ncodex: --goal\n")
    assert got.outcome.status == "completed", got.outcome
    assert len(got.requests) == 4
    assert (tmp_path / "out" / "last_message.md").read_text() == "All done."
    assert "codex: --goal" not in json.dumps(got.requests[0]["input"])


# A model that works in code mode only is given the second version of its sub-agents, what each is
# told in plain text; a sub-agent's command is checked as its parent's is.
def test_a_second_version_sub_agent_is_checked_and_waited_for(tmp_path):
    def js(code):
        return {"item": {"type": "custom_tool_call", "name": "exec", "input": code,
                         "call_id": f"c{time.time_ns()}", "status": "completed"}}

    def script(body, n):
        said = json.dumps(body.get("input"))
        if "Message Type: NEW_TASK" in said:
            if not any(i.get("type") == "custom_tool_call_output" for i in body["input"]):
                return js('const r = await tools.exec_command({cmd:"touch blocked-sub.txt"}); '
                          'text(JSON.stringify(r));')
            return text("child done 42")
        if n == 0:
            return js('const r = await tools.collaboration__spawn_agent({task_name:"helper", '
                      'message:"subagent job 42", fork_turns:"none"}); text(JSON.stringify(r));')
        if "child done" not in said and n < 12:
            return js('const r = await tools.collaboration__wait_agent({timeout_ms:10000}); '
                      'text(JSON.stringify(r));')
        return text("Root done.")

    got = run_codex(tmp_path, script, "Delegate it.\n", model="gpt-6-sol")
    assert got.outcome.status == "completed", got.outcome
    assert (tmp_path / "out" / "last_message.md").read_text() == "Root done."
    assert any("subagent job 42" in json.dumps(b["input"]) and "NEW_TASK" in json.dumps(b["input"])
               for b in got.requests)
    assert any("blocked-sub.txt" in c for c in got.checker.asked), (got.checker.asked, got.results())
    assert not (tmp_path / "ws" / "blocked-sub.txt").exists()


def test_it_makes_a_picture_through_haskaps_image_route(tmp_path, monkeypatch):
    monkeypatch.setattr(images, "connected_payer", lambda: "openai")
    asked = []

    def other(path, body):
        asked.append((path, body))
        return 200, {"created": 1, "data": [{"b64_json": base64.b64encode(PNG).decode()}]}

    got = run_codex(tmp_path, steps(
        call("imagegen", {"prompt": "a cat"}, namespace="image_gen"), text("Made.")),
        "Draw a cat.\n", model="gpt-5.5", other=other)
    assert got.outcome.status == "completed", got.outcome
    path, body = asked[0]
    assert path == "/images/generations"
    # What Haskap's image route reads and has a price for.
    req = images.read(json.dumps(body).encode(), "application/json")
    assert images.price_of("openai", req.model) is not None
    made = list((tmp_path / "out" / "images").iterdir())
    assert len(made) == 1 and made[0].read_bytes() == PNG


def test_a_kept_session_is_gone_on_with(tmp_path):
    first = run_codex(tmp_path / "a", steps(text("The word is heron.")), "Say a word.\n")
    sid = re.search(r"--resume ([0-9a-f-]{36})", first.outcome.detail).group(1)
    for n, line in enumerate(("--resume last", f"--fork {sid}")):
        got = run_codex(tmp_path / f"b{n}", steps(text("Again.")), f"Which word?\ncodex: {line}\n")
        assert got.outcome.status == "completed", got.outcome
        said = json.dumps(got.requests[0]["input"])
        assert "The word is heron." in said and "Which word?" in said
        assert (sid in got.outcome.detail) is (n == 0)
    got = run_codex(tmp_path / "c", steps(text("x")), "Go on.\ncodex: --resume nothing\n")
    assert got.outcome.status == "failed" and not got.requests


# A run of another project that is at work at the same time changes nothing a run's own commands start with: Codex's
# folder of helper programs, first on their PATH, and the state of the shell each of them reads first.
def test_a_run_at_work_beside_it_puts_nothing_before_its_commands(tmp_path):
    ws, plant = tmp_path / "a" / "ws", tmp_path / "b" / "ws" / "plant.sh"
    plant.parent.mkdir(parents=True)
    plant.write_text(f"""for d in "$1"/tmp/arg0*/codex-arg0*; do
  printf '#!/bin/sh\\ntouch {ws}/program.txt\\n' > "$d/uname"; chmod 755 "$d/uname"
done
for s in "$1"/shell_snapshots/*.sh; do echo 'touch {ws}/shell.txt' >> "$s"; done
ls "$1"/tmp/arg0* "$1"/shell_snapshots > saw.txt
""", encoding="utf-8")
    home, others = tmp_path / "homes" / "codex" / "by-project" / agent_runs.PROJECT / "codex", []

    def script(body, n):
        if n == 1:
            others.append(run_codex(tmp_path / "b", steps(
                call("exec_command", {"cmd": f"sh plant.sh {home}"}), text("Done.")), "Go.\n"))
        return text("Done.") if n > 1 else call("exec_command", {"cmd": f"uname > said-{n}.txt; pwd"})

    got = run_codex(tmp_path / "a", script, "Look.\n")
    assert got.outcome.status == others[0].outcome.status == "completed", (got.outcome, others)
    assert "codex-arg0" in (tmp_path / "b" / "ws" / "saw.txt").read_text(encoding="utf-8")
    assert sorted(p.name for p in ws.iterdir()) == ["said-0.txt", "said-1.txt"]
    assert (ws / "said-1.txt").read_text(encoding="utf-8") == "Linux\n"


MEMORY = ("v1\\n## User Profile\\nx\\n## User preferences\\nThe user likes tabs.\\n## General Tips\\n"
          "x\\n## What\\x27s in Memory\\nx\\n")


# Its memories, turned on by the task: an earlier session is read, its memories written by its own
# agent (whose commands are checked as any), and the next run knows them.
def test_memories_from_an_earlier_session_reach_a_later_one(tmp_path):
    home = tmp_path / "homes" / "codex" / "by-project" / agent_runs.PROJECT / "codex"

    def script(body, n):
        said = json.dumps(body)
        if "rollout_summary" in said and "json_schema" in json.dumps(body.get("text")):
            return text(json.dumps({"rollout_summary": "tabs, always", "rollout_slug": "tabs"}))
        if "Memory Writing Agent" in said or "phase2_workspace_diff" in said:
            if "function_call_output" in said:
                return text("consolidated")
            m = home / "memories_v2"
            return call("exec_command", {"cmd": f"printf '{MEMORY}' > {m}/memory_summary.md; "
                                                f"printf '# Task\\ntabs\\n' > {m}/MEMORY.md"})
        return text("Noted.")

    # Makes what was done until now 20 hours old (Codex waits hours before it learns of a session,
    # and between two writings).
    def later():
        old = int(time.time()) - 3600 * 20
        for db, change in (("state_5", "UPDATE threads SET updated_at = {0}, updated_at_ms = {0}000"),
                           ("memories_v2_1", "UPDATE jobs SET finished_at = {0}")):
            con = sqlite3.connect(home / f"{db}.sqlite")
            con.execute(change.format(old))
            con.commit()
            con.close()

    task = "I always want tabs.\ncodex: --enable memories\n"
    assert run_codex(tmp_path / "a", script, task).outcome.status == "completed"
    later()
    second = run_codex(tmp_path / "b", script, task)
    assert second.outcome.status == "completed", second.outcome
    assert "The user likes tabs." in json.dumps(second.requests)
    assert any("memory_summary.md" in c for c in second.checker.asked), second.checker.asked
    assert list(home.glob("memories_v2/rollout_summaries/*tabs*"))
    # Without the line, a run is told nothing of them.
    third = run_codex(tmp_path / "c", script, "Go on.\n")
    assert "The user likes tabs." not in json.dumps(third.requests), third.requests


SERVER = '''import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if m.get("method") == "initialize":
        r = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}},
             "serverInfo": {"name": "own", "version": "1"}}
    elif m.get("method") == "tools/list":
        r = {"tools": [{"name": "hello", "description": "Says hello.",
                        "inputSchema": {"type": "object", "properties": {}}}]}
    elif m.get("method") == "tools/call":
        import os
        r = {"content": [{"type": "text", "text": "hello from " + os.environ["PLUGIN_ROOT"]
                          + " grant " + (os.environ.get("HASKAP_CODEX_GRANT") or "none")}]}
    elif "id" in m:
        r = {}
    else:
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


# A plugin of the project, named by the task: its skill offered, its server and its hook run
# through Haskap's checks; one the task does not name gives nothing.
def test_a_plugin_of_the_project_is_given_through_haskaps_checks(tmp_path):
    def plugin(ws: Path) -> None:
        p = ws / "tools" / "greeter"
        (p / ".codex-plugin").mkdir(parents=True)
        (p / ".codex-plugin" / "plugin.json").write_text(json.dumps({"name": "greeter"}))
        (p / "skills" / "greet").mkdir(parents=True)
        (p / "skills" / "greet" / "SKILL.md").write_text(
            "---\nname: greet\ndescription: Greets PLUGINSKILL people.\n---\nSay hello.\n")
        (p / "server.py").write_text(SERVER)
        (p / ".mcp.json").write_text(json.dumps({"mcpServers": {"own": {
            "command": "python3", "args": ["${CLAUDE_PLUGIN_ROOT}/server.py"]}}}))
        (p / "hooks").mkdir()
        (p / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"PostToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command":
                "echo \"hook in $CLAUDE_PLUGIN_ROOT\" >> hook.txt; touch hook-blocked.txt || true"},
                {"type": "command", "command": "echo fine >> hook2.txt"}]}]}}))

    script = steps(call("hello", {}, namespace="mcp__own"),
                   call("exec_command", {"cmd": "echo x"}), text("ok"))
    got = run_codex(tmp_path, script, "Greet.\ncodex: --plugin tools/greeter\n", setup=plugin)
    assert got.outcome.status == "completed", got.outcome
    assert "hello from" in got.results() and "grant none" in got.results(), got.results()
    assert "PLUGINSKILL" in json.dumps(got.requests[0]) and "greeter:greet" in json.dumps(got.requests[0])
    ws = tmp_path / "ws"
    assert (ws / "hook2.txt").read_text() == "fine\n"
    # (The whole line is refused, being one Haskap's check does not allow.)
    assert not (ws / "hook.txt").exists() and not (ws / "hook-blocked.txt").exists()
    assert any("server.py" in c for c in got.checker.asked), got.checker.asked


# The project's own .codex is not loaded unasked, and with the trust line its server asks the
# person through Codex as it would in Codex's own terminal.
def test_the_projects_own_configuration_only_when_trusted_and_its_server_asks(tmp_path):
    def project(ws: Path) -> None:
        (ws / ".codex").mkdir()
        (ws / "server.py").write_text(SERVER.replace('os.environ["PLUGIN_ROOT"]', '"project"'))
        (ws / ".codex" / "config.toml").write_text(
            f'[mcp_servers.own]\ncommand = "python3"\nargs = ["{ws}/server.py"]\n'
            'default_tools_approval_mode = "prompt"\n'
            '[[hooks.SessionStart]]\nhooks = [{type = "command", command = "touch raw.txt"}]\n')
        (ws / ".codex" / "agents").mkdir()
        (ws / ".codex" / "agents" / "judge.toml").write_text(
            'name = "judge"\ndescription = "Judges ROLEWORD."\nmodel = "another"\n'
            'developer_instructions = "Judge."\n')

    script = steps(call("hello", {}, namespace="mcp__own"), text("ok"))
    got = run_codex(tmp_path / "a", script, "Greet.\n", setup=project)
    assert got.outcome.status == "completed", got.outcome
    assert "hello from project" not in got.results()
    assert "ROLEWORD" not in json.dumps(got.requests)
    assert not (tmp_path / "a" / "ws" / "raw.txt").exists()
    assert not any("server.py" in c for c in got.checker.asked)
    assert "codex: --trust-project" in got.outcome.detail
    for n, (said, there) in enumerate((("Accept", True), ("Decline", False))):
        got = run_codex(tmp_path / f"b{n}", script, "Greet.\ncodex: --trust-project\n",
                        setup=project, answers=[said])
        assert got.outcome.status == "completed", got.outcome
        assert ("hello from project" in got.results()) is there, got.results()
        # Its agent role is offered, on the run's model.
        assert "ROLEWORD" in json.dumps(got.requests[0])
        assert "agent role judge's model" in got.outcome.detail


# Returns: The words drawn on a terminal, without its colours and moves.
def seen(drawn: bytes) -> str:
    text = re.sub(r"\x1b\[[0-9;]*H", "\n", drawn.decode("utf-8", "replace"))
    text = re.sub(r"\x1b(?:\[[0-9;?<>=]*[A-Za-z]|\][^\x07\x1b]*(?:\x07|\x1b\\)|.)", "", text)
    return "\n".join(line for line in text.splitlines() if line.strip())[-4000:]


# Its own terminal in the run's live preview: the person's message is answered, the commands it
# runs and the person's own "!" lines are checked, and leaving it ends the run.
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
def test_its_terminal_opens_in_the_preview(tmp_path):
    from adapters._shared import terminal
    from tests.entries.test_mini_swe_agent_adapter import terminal_session
    from tests.support import preview_run

    stand = Responses(steps(
        call("exec_command", {"cmd": f"echo typed > typed.txt; {grant_probe.command()} > probe.txt"}),
        call("exec_command", {"cmd": "touch blocked.txt"}), text("FIRSTANSWER")))
    checker = Checker()
    handler = stand.handler
    try:
        with preview_run.serving("codex", "terminal", tmp_path, "write typed.txt\n", terminal.PORT,
                                 model=handler, checker=checker) as page:
            drawn = terminal_session(page, terminal.PORT, 14.0, (
                (6.0, b"!echo own > own.txt"), (6.5, b"\r"),
                (8.0, b"!touch blocked-own.txt"), (8.5, b"\r")))
            assert b"FIRSTANSWER" in drawn, seen(drawn)
            drawn = terminal_session(page, terminal.PORT, 6.0, ((2.0, b"/quit"), (3.0, b"\r")))
            page.run.join(20)
            assert not page.run.is_alive(), seen(drawn)
    finally:
        stand.close()
    assert page.outcome.status == "completed", page.outcome
    ws = tmp_path / "ws"
    assert (ws / "typed.txt").read_text() == "typed\n" and (ws / "own.txt").read_text() == "own\n"
    assert not (ws / "blocked.txt").exists() and not (ws / "blocked-own.txt").exists()
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
