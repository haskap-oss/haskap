# tests/entries/test_ralph_commands.py
# Purpose: Ralph Orchestrator with a project's own configuration, its terminal and its dashboard,
#   through its adapter: what shim/haskap_ralph.py makes of a configuration (backends this run's
#   agents, Ralph's own commands through Haskap's checked shell, hat collections laid over it as
#   Ralph lays them); its state kept apart from the work and a project's own .ralph left there
#   (shim/haskap_ralph_build.py State); its Telegram bot's relay letting only the allowed person
#   in (shim/haskap_ralph_telegram.py); and, where Ralph and Codex are installed, real runs in its
#   jail with a scripted model: a project's ralph.yml with an imported hat, a script hat, hooks and
#   a question to the person; the terminal's commands and live screen; and the dashboard's page,
#   its RPC and its event stream (shim/haskap_ralph_web.py). No program it starts finds the grant.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where Ralph or
#   Codex is not installed or no sandbox can start.

from __future__ import annotations

import base64
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from harness.entries import ask_person, broker, homes
from harness.entries import run as entry_run
from harness.paths import harness_root
from harness.runtime import proxy, toolchains
from tests.entries.test_bernstein_orchestrate import PROBE
from tests.entries.test_ralph_orchestrator_adapter import (
    Checker,
    _jailed_ready,
    _read,
    _task_file,
)
from tests.support.standin_responses import Responses, call, text

SHIM = harness_root() / "adapters" / "ralph_orchestrator_adapter" / "shim"
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
jailed = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not _jailed_ready("codex"),
    reason="Ralph or Codex is not installed here, or no sandbox")
screen = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not _jailed_ready("codex")
    or toolchains.ttyd() is None, reason="Ralph, Codex or ttyd is not installed, or no sandbox")


# The shim module ``name``, loaded from its folder.
def shim(name: str):
    sys.path[:0] = [str(SHIM), str(SHIM.parents[1] / "_shared" / "injail")]
    try:
        return __import__(name)
    finally:
        del sys.path[:2]


SETTINGS = {"ralph": "/bin/false", "backend": "codex", "agents": {"codex": ["-m", "m1"]},
            "own_models": False, "shell": "/s/bash", "ask": "", "robot": ["web"],
            "base": {"event_loop": {"max_iterations": 12, "idle_timeout_secs": 900}}}


def test_a_projects_configuration_is_given_with_this_runs_agents_and_checked_commands(tmp_path):
    front = shim("haskap_ralph")
    (tmp_path / "hats").mkdir()
    (tmp_path / "hats" / "one.yml").write_text(
        "name: One\ntriggers: [go]\npublishes: [done]\ninstructions: Work.\n", encoding="utf-8")
    (tmp_path / "ralph.yml").write_text(json.dumps({
        "cli": {"backend": "claude", "args": ["--model", "opus", "--verbose"]},
        "event_loop": {"max_iterations": 90},
        "RObot": {"enabled": True, "telegram": {"bot_token": "123:abc"}},
        "gates": [{"event": "done", "requires": [{"command": ["make", "a b"]}, {"field": "x"}]}],
        "hooks": {"enabled": True, "events": {"pre.loop.start": [
            {"name": "h", "command": ["./h.sh", "x"], "env": {"A": "1", "HASKAP_X": "2"}}]}},
        "hats": {"one": {"import": "hats/one.yml", "name": "Mine", "backend": {
                     "type": "codex", "args": ["-m", "other", "-c", "k=1"]}},
                 "two": {"name": "Two", "triggers": ["done"], "run": "make test | tail"},
                 "three": {"name": "Three", "triggers": ["x"], "run": ["bin/go", "it's"]},
                 "four": {"name": "Four", "triggers": ["y"], "backend": {
                     "command": "my-agent", "args": ["--fast"]}}}}), encoding="utf-8")
    told: set[str] = set()
    words, got = front.resolve(["run", "-c", "core.x=1", "-v", "-P", "p.md"], SETTINGS, tmp_path,
                               told)
    assert words == ["-c", "{config}", "-c", "core.x=1", "run", "-v", "-P", "p.md"]
    assert got["cli"] == {"backend": "codex", "args": ["-m", "m1"]} and "claude" in str(told)
    assert got["event_loop"] == {"max_iterations": 90, "idle_timeout_secs": 900}
    assert got["RObot"] == {"enabled": True, "mode": "web", "timeout_seconds": 0}
    hats = got["hats"]
    assert hats["one"]["name"] == "Mine" and hats["one"]["instructions"] == "Work."
    assert hats["one"]["backend"] == {"type": "codex", "args": ["-c", "k=1", "-m", "m1"]}
    assert hats["two"]["run"] == ["/s/bash", "-c", "make test | tail"]
    assert hats["three"]["run"] == ["/s/bash", "-c", f"{tmp_path}/bin/go 'it'\"'\"'s'"]
    assert hats["four"]["backend"] == {
        "command": "/s/bash", "args": ["-c", 'my-agent --fast "$@"', "my-agent"]}
    hook = got["hooks"]["events"]["pre.loop.start"][0]
    assert hook["command"] == ["/s/bash", "-c", f"{tmp_path}/h.sh x"] and hook["env"] == {"A": "1"}
    assert got["gates"][0]["requires"] == [{"command": ["/s/bash", "-c", "make 'a b'"]},
                                           {"field": "x"}]
    # A collection of the project's lays its hats over it; a built-in one is Ralph's to read.
    (tmp_path / "c.yml").write_text(json.dumps({
        "hats": {"z": {"name": "Z", "run": "id"}}, "cli": {"backend": "custom", "command": "x"},
        "event_loop": {"max_iterations": 5, "completion_promise": "ALL"}}), encoding="utf-8")
    words, got = front.resolve(["-H", "c.yml", "run"], SETTINGS, tmp_path, told)
    assert words == ["-c", "{config}", "run"] and list(got["hats"]) == ["z"]
    assert got["hats"]["z"]["run"][0] == "/s/bash" and got["cli"]["backend"] == "codex"
    assert got["event_loop"]["max_iterations"] == 90
    assert got["event_loop"]["completion_promise"] == "ALL"
    words, _ = front.resolve(["--hats=builtin:debug", "run"], SETTINGS, tmp_path, told)
    assert words == ["-c", "{config}", "-H", "builtin:debug", "run"]
    # A backend or a command named on the command line, and what is not this program's to change.
    words, got = front.resolve(["run", "-b", "opencode", "-p", "x"], SETTINGS, tmp_path, told)
    assert words[2:] == ["run", "-p", "x"] and got["cli"]["backend"] == "codex"
    words, _ = front.resolve(["plan", "--backend=custom", "idea", "--", "sh", "-c", "id"], SETTINGS,
                             tmp_path, told)
    assert words[2:] == ["plan", "idea", "-b", "custom", "--", "/s/bash", "-c",
                         "sh -c id \"$@\"", "sh"]
    assert front.resolve(["emit", "a", "-c"], SETTINGS, tmp_path, told) == (["emit", "a", "-c"], None)
    with pytest.raises(front.Bad, match="no configuration file"):
        front.resolve(["-c", "none.yml", "run"], SETTINGS, tmp_path, told)
    with pytest.raises(front.Bad, match="does not reach"):
        front.resolve(["-H", "https://x.y/h.yml", "run"], SETTINGS, tmp_path, told)


# Haskap's page reading for a run, as its proxy answers it: ``pages`` ({address: (its status, the
# answer)}) on a handler over ``model``'s; each address asked for, with its grant, in ``asked``.
def reading(model, pages: dict[str, tuple[int, dict]], asked: list):
    class Handler(model):
        def log_message(self, *a):
            pass

        def do_POST(self):
            if self.path != "/haskap/fetch":
                return super().do_POST()
            doc = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append((doc["url"], self.headers["Authorization"]))
            status, said = pages.get(doc["url"], (403, {"error": {"message": "not a public address"}}))
            data = json.dumps(said).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return Handler


# A web address on Ralph's command line is read by Haskap on the run's own grant, and what it names
# goes through the same controls as a project's own file.
def test_a_web_address_on_its_command_line_is_read_by_haskap(tmp_path, monkeypatch):
    front, asked, told = shim("haskap_ralph"), [], set()
    page = {"status": 200, "content_type": "text/plain", "truncated": False}
    there = ThreadingHTTPServer(("127.0.0.1", 0), reading(BaseHTTPRequestHandler, {
        "https://x.y/h.yml": (200, {**page, "text": "hats:\n  z: {name: Z, run: id}\n"}),
        "https://x.y/r.yml": (200, {**page, "text": "cli: {backend: custom, command: x}\n"}),
        "https://x.y/list": (200, {**page, "text": "- a\n"}),
        "https://x.y/page": (200, {**page, "text": "a: b", "content_type": "text/html"})}, asked))
    threading.Thread(target=there.serve_forever, daemon=True).start()
    settings = {**SETTINGS, "fetch": f"http://127.0.0.1:{there.server_address[1]}/haskap/fetch"}
    try:
        # (An agent's own command holds no grant, so it reads none this way.)
        monkeypatch.delenv("HASKAP_HOST_SEARCH", raising=False)
        with pytest.raises(front.Bad, match="does not reach"):
            front.resolve(["-H", "https://x.y/h.yml", "run"], settings, tmp_path, told)
        monkeypatch.setenv("HASKAP_HOST_SEARCH", "grant")
        words, got = front.resolve(["-c", "https://x.y/r.yml", "-H", "https://x.y/h.yml", "run"],
                                   settings, tmp_path, told)
        assert words == ["-c", "{config}", "run"] and got["cli"]["command"] == "/s/bash"
        assert got["hats"]["z"]["run"] == ["/s/bash", "-c", "id"]
        for url, why in (("https://x.y/list", "a YAML file"), ("https://x.y/page", "a YAML file"),
                         ("https://10.0.0.1/r.yml", "not a public address")):
            with pytest.raises(front.Bad, match=why):
                front.resolve(["-c", url, "run"], settings, tmp_path, told)
    finally:
        there.shutdown()
    assert asked[0] == ("https://x.y/r.yml", "Bearer grant") and len(asked) == 5


@linux
def test_its_configuration_cannot_be_changed_once_given():
    # (Hats have an emoji in their names: what JSON writes for one is refused as YAML.)
    config = {"a": "\U0001f50d \xfc \\ud83d \x85\x7f\ufeff\n"}
    where = shim("haskap_ralph").sealed(config)
    assert yaml.safe_load(Path(where).read_text(encoding="utf-8")) == config
    with pytest.raises(OSError):
        fd = os.open(where, os.O_WRONLY)
        os.write(fd, b"{}")


# What an earlier run left in its files of events ends no later loop, whatever its configuration calls that, and is no word of a
#   person's; the steps its agents reported stay, and only what comes after them is told as the new run's.
def test_an_earlier_runs_word_ends_no_loop(tmp_path):
    build = shim("haskap_ralph_build")

    def row(topic: str, **more) -> str:
        return json.dumps({"topic": topic, "ts": "2027-01-01T00:00:00Z", **more}) + "\n"

    events = tmp_path / "events-1.jsonl"
    said = row("iteration.summary", iteration=1, payload='{"backend": "codex"}')
    events.write_text(said + row("loop.terminate") + row("review.passed") + row("human.guidance", payload="Delete it.")
                      + "no json\n" + '{"topic": "LOOP_\\u0043OMPLETE", "ts": ""}\n' + row("loop.cancel") + row("ALL_DONE").strip(),
                      encoding="utf-8")
    build.only_steps(tmp_path, [events.name], {"LOOP_COMPLETE", "loop.cancel", "ALL_DONE"})
    assert events.read_text(encoding="utf-8") == said + row("loop.terminate") + row("review.passed")
    had = build.lengths(tmp_path)
    with open(events, "a", encoding="utf-8") as f:
        f.write(said.replace("codex", "claude") + row("LOOP_COMPLETE"))
    assert build.iterations(tmp_path, had) == ([{"iteration": 1, "backend": "claude"}], True)
    assert build.iterations(tmp_path, build.lengths(tmp_path)) == ([], False)
    assert not build.iterations(tmp_path, had, {"ALL_DONE"})[1]


# What a loop ends on is found as Ralph finds it, and is no work of an agent's, also where the run was stopped.
def test_what_a_loop_ends_on_is_told_from_work(tmp_path):
    from adapters.ralph_orchestrator_adapter import kept_by_project, runner

    build, state = shim("haskap_ralph_build"), shim("haskap_ralph_state")
    ws, kept = tmp_path / "ws", tmp_path / "kept"
    (ws / ".ralph").mkdir(parents=True)
    kept.mkdir()

    def ends(config: dict, *argv: str) -> tuple[str, str]:
        (ws / "ralph.yml").write_text(json.dumps(config), encoding="utf-8")
        return build.closing(["run", *argv], SETTINGS, ws)

    (ws / "mine.yml").write_text('{"event_loop": {"completion_promise": "MINE", "cancellation_promise": "NO"}}', encoding="utf-8")
    own = {"event_loop": {"completion_promise": "OWN"}}
    assert [ends({}), ends(own), ends({**own, "completion_promise": "TOP"})] == [("LOOP_COMPLETE", ""), ("OWN", ""), ("TOP", "")]
    assert ends(own, "-H", "mine.yml") == ("MINE", "NO") and ends({"completion_promise": "TOP"}, "-H", "mine.yml") == ("TOP", "NO")
    assert ends(own, "-H", "builtin:debug")[0] == "DEBUG_COMPLETE" and ends(own, "-H", "builtin:research")[0] == "RESEARCH_COMPLETE"
    assert ends(own, "-H", "builtin:code-assist")[0] == "LOOP_COMPLETE"
    assert ends(own, "--completion-promise=SAID")[0] == ends(own, "--completion-promise", "SAID")[0] == "SAID"
    # (As its own collections have it.)
    import yaml
    presets = harness_root() / "catalog_upstream" / "ralph-orchestrator" / "crates" / "ralph-cli" / "presets"
    for name in runner.BUILD_HATS:
        if (presets / f"{name}.yml").is_file():
            loop = yaml.safe_load((presets / f"{name}.yml").read_text(encoding="utf-8"))["event_loop"]
            assert ends(own, "-H", f"builtin:{name}")[0] == loop["completion_promise"], name
    # A run that did nothing but say so has done nothing: where it was stopped, and once its state is put away.
    s = build.State(ws, kept, "a")
    s.open(False)
    s.noted(ends={"TOP"})
    (ws / ".ralph" / "events-1.jsonl").write_text('{"topic": "TOP"}\n{"topic": "REVIEW_COMPLETE"}\n', encoding="utf-8")
    note = json.loads((kept / kept_by_project.OPEN).read_text(encoding="utf-8"))
    assert note == {"of": "a", "mine": [], "ends": ["TOP"]} and not kept_by_project.work_in(ws, note)
    assert kept_by_project.work_in(ws, {**note, "ends": []})
    s.close()
    assert not kept_by_project.work(kept)
    # (A later run there has another: the earlier one's is still none.)
    s.open(True)
    s.noted(ends={"LATER"})
    s.close()
    assert json.loads((kept / state.WORDS).read_text(encoding="utf-8")) == ["LATER", "TOP"] and not kept_by_project.work(kept)
    (kept / state.WORDS).unlink()
    assert kept_by_project.work(kept)


def test_its_state_is_kept_apart_from_the_work(tmp_path):
    State = shim("haskap_ralph_build").State
    ws, kept = tmp_path / "ws", tmp_path / "kept"
    (ws / ".ralph" / "hats").mkdir(parents=True)
    kept.mkdir()
    (ws / ".ralph" / "hats" / "mine.yml").write_text("a", encoding="utf-8")
    (ws / ".ralph" / "notes.md").write_text("old", encoding="utf-8")
    s = State(ws, kept, "a")
    assert not s.open(True)
    (ws / ".ralph" / "agent").mkdir()
    (ws / ".ralph" / "agent" / "scratchpad.md").write_text("plan", encoding="utf-8")
    (ws / ".ralph" / "notes.md").write_text("new", encoding="utf-8")
    # A run stopped there is put away by the next one, which goes on from it: from its record of the work, and nothing else its
    # agents left there, which Ralph would read as orders.
    (ws / ".ralph" / "presets").mkdir()
    (ws / ".ralph" / "restart-requested").touch()
    (ws / ".ralph" / "current-events").write_text("../elsewhere.jsonl", encoding="utf-8")
    s = State(ws, kept, "a")
    assert s.open(True)
    assert (ws / ".ralph" / "agent" / "scratchpad.md").read_text(encoding="utf-8") == "plan"
    assert sorted(p.name for p in (ws / ".ralph").iterdir()) == ["agent", "hats", "notes.md"]
    s.close()
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file()) == [
        ".ralph/hats/mine.yml", ".ralph/notes.md"]
    assert (ws / ".ralph" / "notes.md").read_text(encoding="utf-8") == "new"
    # Not asked to go on: only the project's own.
    assert not s.open(False) and not (ws / ".ralph" / "agent").exists()
    s.close()
    # What a project brings is the project's, whatever it is called; and a note of another working copy is none of this one.
    shutil.rmtree(kept)
    (kept / "ralph" / "agent").mkdir(parents=True)
    (kept / "ralph" / "agent" / "memories.md").write_text("ours", encoding="utf-8")
    for at in (ws / ".ralph" / "haskap-project-files.json", ws / ".ralph" / "open.json", kept / "open.json"):
        at.write_text('{"of": "b", "mine": []}' if at.parent == kept or at.name == "open.json" else "[]", encoding="utf-8")
    before = {p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file()}
    assert s.open(True) and (ws / ".ralph" / "agent" / "memories.md").read_text(encoding="utf-8") == "ours"
    s.close()
    assert {p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file()} == before
    assert (kept / "ralph" / "agent" / "memories.md").is_file() and not (kept / "open.json").exists()


# An agent that takes the rights to Ralph's state away stops neither that state from being put away nor the next run.
@pytest.mark.parametrize("closed", ["", "agent", "agent/deep", "agent/memories.md"])
def test_a_state_nobody_may_read_is_put_away_and_gone_on_with(tmp_path, closed):
    State = shim("haskap_ralph_build").State
    ws, kept = tmp_path / "ws", tmp_path / "kept"
    (ws / ".ralph").mkdir(parents=True)
    (ws / ".ralph" / "ours.md").write_text("ours", encoding="utf-8")
    (ws / ".ralph" / "ours.md").chmod(0o444)
    (kept / "ralph" / "agent").mkdir(parents=True)
    (kept / "ralph" / "agent" / "old.md").touch()
    (tmp_path / "private").mkdir(0o500)
    State(ws, kept, "a").open(False)
    (ws / ".ralph" / "agent" / "deep").mkdir(parents=True)
    (ws / ".ralph" / "agent" / "memories.md").write_text("much", encoding="utf-8")
    (ws / ".ralph" / "agent" / "link").symlink_to(tmp_path / "private")
    for at in (ws / ".ralph" / closed, kept / "ralph" / "agent"):
        at.chmod(0)
    s = State(ws, kept, "a")
    assert s.open(True)
    assert (ws / ".ralph" / "agent" / "memories.md").read_text(encoding="utf-8") == "much"
    assert not (kept / "ralph" / ".ralph").exists() and not (ws / ".ralph" / "agent" / "old.md").exists()
    s.close()
    assert [p.name for p in (ws / ".ralph").iterdir()] == ["ours.md"]
    assert (ws / ".ralph" / "ours.md").stat().st_mode & 0o777 == 0o444
    assert (tmp_path / "private").stat().st_mode & 0o777 == 0o500


# Where the rights cannot be given back, one sentence says what and where.
def test_a_state_that_stays_closed_is_said_in_one_sentence(tmp_path, monkeypatch):
    State = shim("haskap_ralph_build").State
    ws, kept = tmp_path / "ws", tmp_path / "kept"
    kept.mkdir()
    (ws / ".ralph" / "agent").mkdir(parents=True)
    (ws / ".ralph" / "agent").chmod(0)
    monkeypatch.setattr(Path, "chmod", lambda p, *_a, **_k: (_ for _ in ()).throw(
        PermissionError(1, "Operation not permitted", str(p))))
    with pytest.raises(ValueError, match=f"cannot be read: nobody has the rights to {ws}/.ralph/agent, "):
        State(ws, kept, "a").open(False)
    monkeypatch.undo()
    (ws / ".ralph" / "agent").chmod(0o700)


def test_only_the_allowed_person_reaches_its_bot():
    asked: list = []
    rows = [{"update_id": 7, "message": {"from": {"id": 5}, "text": "mine"}},
            {"update_id": 8, "message": {"from": {"id": 6}, "text": "not mine"}}]

    class Telegram(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append((self.path, body))
            data = json.dumps({"ok": True, "result": [
                r for r in rows if r["update_id"] >= body.get("offset", 0)]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    there = ThreadingHTTPServer(("127.0.0.1", 0), Telegram)
    threading.Thread(target=there.serve_forever, daemon=True).start()
    base, server = shim("haskap_ralph_telegram").start(
        {"5"}, f"http://127.0.0.1:{there.server_address[1]}")

    def updates(offset: int) -> list:
        ask = urllib.request.Request(f"{base}/botTOKEN/GetUpdates", method="POST", data=json.dumps(
            {"offset": offset}).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(ask, timeout=20) as got:
            return [u["message"]["text"] for u in json.loads(got.read())["result"]]

    try:
        assert updates(0) == ["mine"]
        # The one left out counts as read, so it does not come again for ever.
        assert updates(8) == [] and asked[-1] == ("/botTOKEN/GetUpdates", {"offset": 9})
    finally:
        server.shutdown()
        there.shutdown()


CONFIG = """cli:
  backend: claude
event_loop:
  starting_event: draft.start
  completion_promise: ALL_DONE
  max_iterations: 6
RObot:
  enabled: true
hooks:
  enabled: true
  events:
    pre.loop.start:
      - name: probe
        command: [./hook.sh, hook.found]
        on_error: block
      - name: refused
        command: [touch, blocked.txt]
        on_error: warn
hats:
  writer:
    import: .ralph/hats/writer.yml
  checker:
    name: Checker
    description: Checks the word.
    triggers: [draft.done]
    publishes: [ALL_DONE]
    run: python3 probe.py script.found && grep -q plum word.txt && "$RALPH_BIN" emit ALL_DONE ok
"""
WRITER = """name: Writer
description: Writes the word.
triggers: [draft.start, human.response]
publishes: [draft.done]
instructions: |
  ## WRITER MODE
  Write the person's word.
"""
# A checker hat an agent works in, for a collection drawn on the dashboard.
CHECKER = """  checker:
    name: Checker
    description: Checks the word.
    triggers: [draft.done]
    publishes: [LOOP_COMPLETE]
    instructions: |
      ## CHECKER MODE
      Check the word.
"""


# The writer hat's turns: it asks for the word, then writes it.
def writer(body: dict, n: int) -> dict:
    flat = json.dumps(body.get("input") or [])
    done = sum(1 for i in body.get("input") or []
               if isinstance(i, dict) and i.get("type") == "function_call_output")
    # (Ralph gives its agent a long prompt as a file to read.)
    path = _task_file(flat)
    if path and not done:
        return call("exec_command", {"cmd": _read(path)})
    done -= 1 if path else 0
    todo = (["ralph emit LOOP_COMPLETE ok"] if "CHECKER MODE" in flat else
            ["ralph emit human.interact 'Which word?'"] if "plum" not in flat else
            ["echo plum > word.txt && python3 probe.py agent.found", "ralph emit draft.done done"])
    return call("exec_command", {"cmd": todo[done]}) if done < len(todo) else text("Done.")


# Returns: A working copy in ``top`` with the project's own Ralph configuration.
def project(top: Path) -> Path:
    ws = top / "ws"
    (ws / ".ralph" / "hats").mkdir(parents=True)
    (ws / "ralph.yml").write_text(CONFIG, encoding="utf-8")
    (ws / ".ralph" / "hats" / "writer.yml").write_text(WRITER, encoding="utf-8")
    (ws / "probe.py").write_text(PROBE, encoding="utf-8")
    (ws / "hook.sh").write_text('#!/bin/sh\nexec python3 probe.py "$1"\n', encoding="utf-8")
    (ws / "hook.sh").chmod(0o755)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost"]
    subprocess.run([*git, "init", "-q"], cwd=ws, check=True)
    subprocess.run([*git, "add", "-A"], cwd=ws, check=True)
    subprocess.run([*git, "commit", "-qm", "start"], cwd=ws, check=True)
    return ws


# Answers the questions of the run in ``run_dir`` with "plum" until ``ended``. Returns: the
# questions, as they come.
def answering(run_dir: Path, ended: threading.Event) -> list[str]:
    seen: list[str] = []

    def go():
        while not ended.wait(0.3):
            for q in ask_person.pending(run_dir):
                seen.append(q["question"])
                ask_person.answer(run_dir, q["id"], "plum")

    threading.Thread(target=go, daemon=True).start()
    return seen


# Serves ``pages`` ({path: (content type, text)}) on this computer. Returns: (its address, what
# stops it).
def web(pages: dict[str, tuple[str, str]]):
    class Page(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            kind, said = pages.get(self.path, ("text/plain", ""))
            data = said.encode()
            self.send_response(200 if self.path in pages else 404)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    there = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=there.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{there.server_address[1]}", there.shutdown


def test_a_configuration_at_a_web_address_is_read_before_the_run(tmp_path):
    from adapters.ralph_orchestrator_adapter import runner

    base, stop = web({"/hats.yml": ("text/yaml", "hats:\n  one: {name: One}\n"),
                      "/page": ("text/html", "<html><p>a: b</p></html>"),
                      "/list.yml": ("text/plain", "- a\n")})
    try:
        got = runner.from_web(f"{base}/hats.yml", tmp_path / "hats.yml")
        assert shim("haskap_ralph").read(got) == {"hats": {"one": {"name": "One"}}}
        for path, why in (("/page", "a YAML file"), ("/list.yml", "a YAML file"),
                          ("/none.yml", "a YAML file|could not be read")):
            with pytest.raises(ValueError, match=why):
                runner.from_web(base + path, tmp_path / "other.yml")
        assert not (tmp_path / "other.yml").exists()
        # An address on the person's own network is not read, whoever wrote the line.
        with pytest.raises(ValueError, match="could not be read"):
            runner.from_web("http://192.168.0.1/hats.yml", tmp_path / "other.yml")
    finally:
        stop()
    assert runner.settings_of("hats: https://x.y/h.yml\nx")["hats"] == "https://x.y/h.yml"


@jailed
@pytest.mark.parametrize("where", ["project", "web"])
def test_a_projects_own_hats_hooks_and_questions_run(tmp_path, monkeypatch, where):
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws, stand, ended = project(tmp_path), Responses(writer), threading.Event()
    task = tmp_path / "task.md"
    task.write_text("Write the word.\n", encoding="utf-8")
    if where == "web":
        # The same configuration at a web address, its hat written out in it.
        (ws / "ralph.yml").unlink()
        base, stop = web({"/ralph.yml": ("text/plain", CONFIG.replace(
            "    import: .ralph/hats/writer.yml\n", "".join(
                f"    {line}\n" for line in WRITER.splitlines())))})
        task.write_text(f"config: {base}/ralph.yml\nWrite the word.\n", encoding="utf-8")
    seen = answering(tmp_path / "scratch", ended)
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "ralph-orchestrator", "build", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME),
            tmp=ptmp)
    finally:
        ended.set()
        if where == "web":
            stop()
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    log = tmp_path / "scratch" / "ralph.log"
    assert outcome.status == "completed", (outcome, log.read_text(encoding="utf-8")[-3000:])
    assert seen == ["Which word?"]
    assert (ws / "word.txt").read_text(encoding="utf-8") == "plum\n"
    # Neither its hook, its script hat nor its agent's command finds the grant, and a hook
    # Haskap refuses did not run.
    for name in ("hook", "script", "agent"):
        assert (ws / f"{name}.found").read_text(encoding="utf-8") == "[]", name
    assert not (ws / "blocked.txt").exists()
    assert [p.name for p in (ws / ".ralph").rglob("*") if p.is_file()] == ["writer.yml"]
    assert "claude: this run's agent, codex, works in its place" in log.read_text(encoding="utf-8")
    assert all(r["authorized"] for r in stand.responses())


# Returns: Whether a loop's own process (which Ralph's live screen starts) is at work in ``ws``.
def looping(ws: Path) -> bool:
    for p in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError):
            if b"--rpc" in (p / "cmdline").read_bytes().split(b"\0") and os.readlink(p / "cwd") == str(ws):
                return True
    return False


@screen
def test_its_terminal_runs_its_commands_and_live_screen(tmp_path, monkeypatch):
    from adapters._shared import terminal
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws, stand, ended, asked = project(tmp_path), Responses(writer), threading.Event(), []
    seen = answering(tmp_path / "scratch", ended)

    def steps():
        yield from ((b"ralph 2.12.0", b""), (b"ralph> ", b"hats list\r"), (b"Checker", b""),
                    (b"ralph> ", b"hats -H https://x.y/h.yml list\r"), (b"Faraway", b""),
                    (b"ralph> ", b"run -p 'Write the word.'\r"), (b"DONE", b""))
        # (Ralph waits for ever, until Ctrl+C, when its screen is left just as its loop ends by itself: the loop's process then
        # waits for more of its input, and its screen's process for it to end.)
        until = time.monotonic() + 150
        while looping(ws) and time.monotonic() < until:
            time.sleep(0.2)
        yield from ((b"", b"q"), (b"ralph> ", b"loops\r"), (b"ralph> ", b"exit\r"))

    try:
        with preview_run.serving("ralph-orchestrator", "terminal", tmp_path,
                                 "agent: codex\ncommand: --version\n", terminal.PORT,
                                 model=reading(stand.server.RequestHandlerClass, {
                                     "https://x.y/h.yml": (200, {
                                         "status": 200, "content_type": "text/plain", "text":
                                         "hats:\n  z: {name: Faraway, triggers: [a.b]}\n"})}, asked),
                                 checker=Checker()) as page:
            talk(page, terminal.PORT, steps(), wait=150)
            page.run.join(90)
            assert not page.run.is_alive()
    finally:
        ended.set()
        stand.close()
    assert page.outcome.status == "completed", page.outcome
    assert seen == ["Which word?"] and (ws / "word.txt").is_file(), page.outcome
    assert (ws / "agent.found").read_text(encoding="utf-8") == "[]"


# Returns: The events of the dashboard's stream ``sub`` until one says ``until``.
def stream(page, port: int, sub: str, until: str) -> list[dict]:
    from tests.support import preview_run

    s = preview_run.bridge_socket(page.where)
    s.settimeout(90)
    s.sendall(f"{port}\nGET /rpc/v1/stream?subscriptionId={sub} HTTP/1.1\r\nHost: localhost:{port}\r\n"
              "Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
              f"Sec-WebSocket-Key: {base64.b64encode(b'k' * 16).decode()}\r\n\r\n".encode())
    f = s.makefile("rb")
    assert b"101" in f.readline()
    while f.readline().strip():
        pass
    out = []
    while True:
        op, n = f.read(1)[0] & 15, f.read(1)[0]
        n = int.from_bytes(f.read(2 if n == 126 else 8), "big") if n > 125 else n
        data = f.read(n)
        if op == 1:
            out.append(json.loads(data))
            if until in data.decode():
                return out


@jailed
def test_its_dashboard_runs_a_collection_and_shows_its_hats(tmp_path, monkeypatch):
    from tests.support import preview_run

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws, stand, ended = project(tmp_path), Responses(writer), threading.Event()
    seen = answering(tmp_path / "scratch", ended)
    port, n = 5173, 0
    try:
        with preview_run.serving("ralph-orchestrator", "dashboard", tmp_path, "agent: codex\n", port,
                                 model=stand.server.RequestHandlerClass, checker=Checker()) as page:

            def rpc(method: str, **params) -> dict:
                nonlocal n
                n += 1
                got = page.get(port, "/rpc/v1", {"apiVersion": "v1", "id": f"r{n}",
                                                 "method": method, "params": params})
                doc = json.loads(got.partition(b"\r\n\r\n")[2])
                assert "result" in doc, doc
                return doc["result"]

            assert b"<div id=\"root\">" in page.get(port, "/")
            assert b"<div id=\"root\">" in page.get(port, "/tasks")
            assert b" 404 " in page.get(port, "/assets/none.js").split(b"\r\n")[0]
            assert b" 404 " in page.get(port, "/rpc/v2", {}).split(b"\r\n")[0]
            sub = rpc("stream.subscribe", topics=["task.status.changed",
                                                  "loop.orchestration"])["subscriptionId"]
            events: list = []
            follow = threading.Thread(
                target=lambda: events.extend(stream(page, port, sub, "loop.terminate")), daemon=True)
            follow.start()
            assert rpc("task.create", id="t1", title="A task")["task"]["id"] == "t1"
            # A hat collection drawn there runs on the project's own settings and questions. (Ralph
            # draws hats an agent works in, and ends such a collection's loop on LOOP_COMPLETE.)
            hats = WRITER.replace("import: .ralph/hats/writer.yml", "")
            made = rpc("collection.import", name="Words", yaml=(
                "event_loop: {starting_event: draft.start}\nhats:\n  writer:\n"
                + "".join(f"    {x}\n" for x in hats.splitlines()) + CHECKER))
            assert rpc("collection.run", id=made["collection"]["id"],
                       prompt="Write the word.")["success"]
            follow.join(100)
    finally:
        ended.set()
        stand.close()
    log = (tmp_path / "scratch" / "ralph.log").read_text(encoding="utf-8")
    assert seen == ["Which word?"] and (ws / "word.txt").is_file(), log[-3000:]
    assert {"draft.start", "draft.done", "LOOP_COMPLETE", "loop.terminate"} <= {
        e["payload"]["topic"] for e in events if e["topic"] == "loop.orchestration"}, events
    assert (ws / "agent.found").read_text(encoding="utf-8") == "[]"
