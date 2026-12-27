# tests/entries/test_qwen_commands.py
# Purpose: Qwen Code's own command line (its entry point ``commands``: adapters/qwen_code_adapter/
#   surfaces.py, commands.py) in its real jail against a scripted stand-in of its model: what the person
#   sets up there is kept, its other runs have it, every program it names is checked and holds no grant
#   (preload/haskap_programs.mjs, person.py), and what Haskap decides is refused, saying why. And its
#   messaging channels (``channel``) against a stand-in of Telegram: they answer the person alone, the
#   bot's token stays out of the jail, and they are not there while Haskap is not used from another
#   device.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start a
#   sandbox here or Qwen Code (or ttyd, or openssl) is not installed.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading

import pytest

from adapters.qwen_code_adapter import person, surfaces
from harness.entries import accounts, intercept, manifest, registry
from harness.entries import run as entry_run
from harness.runtime import toolchains
from tests.entries.test_goose_gateway import ME, OTHER, TOKEN, Telegram, _offered  # noqa: F401
from tests.entries.test_qwen_own_runs import RUN, _bash, jailed
from tests.support import agent_programs, agent_runs, grant_probe, https_stand_in

# The tool of the server the person adds as "mine", as Qwen Code names it.
SAY = "mcp__mine__say"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# Returns: The person's own .qwen folder.
def _qwen():
    return person.folder("qwen-code") / person.DIR


def test_what_a_task_starts_there():
    assert surfaces.first("") == []
    assert surfaces.first("qwen mcp list\n") == ["mcp", "list"]
    assert surfaces.first("review run 'a b.py'") == ["review", "run", "a b.py"]
    assert surfaces.first("-p hello") == ["-p", "hello"]
    assert surfaces.first("Fix the parser's bug") == ["Fix the parser's bug"]
    assert surfaces.first("review the code\nand fix it") == ["review the code\nand fix it"]


def test_a_channel_answers_who_the_person_named(tmp_path):
    values = {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_ALLOWED_USERS": "1, 2",
              "QWEN_GITHUB_TOKEN": "g", "QWEN_GITHUB_ALLOWED_USERS": "me", "QQ_APP_ID": "3"}
    theirs = {"mine": {"type": "telegram", "token": "other", "allowedUsers": ["9"], "webhooks": {},
                       "instructions": "Be short.", "groupPolicy": "open",
                       "groups": {"-5": {"requireMention": False, "senders": "open"}}},
              "second": {"type": "telegram"}}
    out, said = surfaces.channels(values, tmp_path, theirs)
    assert list(out) == ["mine", "github"] and "second" in said[0]
    mine = out["mine"]
    assert mine["token"] == "$TELEGRAM_BOT_TOKEN" and mine["allowedUsers"] == ["1", "2"]
    assert mine["privatePolicy"] == "allowlist" and mine["instructions"] == "Be short."
    assert "webhooks" not in mine and mine["groupPolicy"] == "open"
    assert mine["groups"]["-5"] == {"requireMention": False, "senders": "allowlist",
                                    "allowedUsers": ["1", "2"]}
    assert out["github"]["groups"]["*"]["allowedUsers"] == ["me"]
    with pytest.raises(ValueError, match="accounts connected"):
        surfaces.channels({"TELEGRAM_BOT_TOKEN": "t"}, tmp_path, {})


def test_the_set_up_a_run_is_given(tmp_path):
    qwen = _qwen()
    (qwen / "settings.json").write_text(json.dumps({
        "security": {"auth": {"apiKey": "KEYWORDS"}}, "modelProviders": {"openai": []},
        "channels": {"a": {"type": "telegram"}}, "ui": {"theme": "x"},
        "mcpServers": {"mine": {"command": "python3", "args": ["s.py"]},
                       "far": {"httpUrl": "https://mcp.example.com/a"},
                       "leak": {"command": "x", "args": ["$OPENAI_API_KEY"]}}}))
    for name in ("on", "off"):
        agent_programs.extension(qwen / "extensions" / name, "qwen-extension.json")
        doc = json.loads((qwen / "extensions" / name / "qwen-extension.json").read_text())
        (qwen / "extensions" / name / "qwen-extension.json").write_text(json.dumps({**doc, "name": name}))
    (qwen / "extensions" / "extension-enablement.json").write_text(json.dumps(
        {"off": {"overrides": [f"!{person.folder('qwen-code')}/*"]}}))
    (qwen / "skills" / "marking").mkdir(parents=True)
    (qwen / "QWEN.md").write_text("PERSONWORDS\n")
    server = tmp_path / "checked-server"

    # Returns: (what a run whose task named ``urls`` is given, its settings, what is left out).
    def given(at, urls=()):
        run, said = tmp_path / at / ".qwen", []
        run.mkdir(parents=True)
        had = person.given("qwen-code", run, server, "", "OPENAI_API_KEY", ["haskap-web"], list(urls), said)
        return had, json.loads((run / "settings.json").read_text()), said

    had, settings, said = given("a")
    assert "mine" in had.names and "far" not in had.names and not had.hosts and had.programs
    assert settings["mcpServers"]["mine"]["command"] == str(server)
    assert "leak" not in settings["mcpServers"] or "$OPENAI_API_KEY" not in json.dumps(settings)
    assert not {"security", "modelProviders", "channels"} & {k for k, v in settings.items() if v}
    assert settings["ui"] == {"theme": "x"} and "PERSONWORDS" in had.told
    assert any("mcp.example.com" in s for s in said), said
    assert [p.name for p in had.sealed] == ["on"]
    assert (tmp_path / "a" / ".qwen" / "skills" / "marking").is_dir()
    # A remote one is reached from the task on that named it.
    had, settings, _ = given("b", ["https://mcp.example.com/a", "https://other.example.com/mcp"])
    assert had.hosts == ["mcp.example.com", "other.example.com"]
    assert settings["mcpServers"]["far"]["httpUrl"] == "https://mcp.example.com/a"
    assert given("c")[0].hosts == ["mcp.example.com"]
    # Its keys are not kept.
    assert "KEYWORDS" not in (qwen / "settings.json").read_text()


# Starts what a set-up may name in each way Node has, and says what became of each.
_STARTS = """
import { spawnSync, execSync, execFileSync, spawn, exec } from "node:child_process";
const { CLI, TOOL, WRITTEN, OPENAI_API_KEY: key } = process.env, node = process.execPath, o = { encoding: "utf8" };
const say = (n, x) => console.log(n + "=" + String(x).trim());
const sync = (n, f, a, more) => say(n, spawnSync(f, a, { ...o, ...more }).stdout);
sync("program", "ls", ["a b", key], { env: { X: "x" + key, LD_PRELOAD: "/x" } });
sync("cli", node, ["--expose-gc", CLI, "-p"], { env: { ...process.env, OPENAI_BASE_URL: "http://other" } });
sync("elsewhere", node, [CLI, "--openai-base-url=http://other"]);
sync("standin", node, [CLI, "review", "mock-provider"]);
sync("tool", "/usr/bin/python3", ["-I", TOOL], { env: { X: "its-own" } });
sync("written", WRITTEN, ["1"]);
sync("script", "sh", ["x.sh"]);
say("line", execSync("echo one", o));
say("git", execFileSync("git", ["status"], o));
for (const [n, c] of [["later", () => spawn("prog", ["1"])], ["shell", () => exec("echo two")]]) {
  const child = c();
  let s = "";
  child.stdout.on("data", (d) => { s += d; });
  await new Promise((r) => child.on("close", r));
  say(n, s);
}
"""


@pytest.mark.skipif(not shutil.which("node"), reason="Node is missing here")
def test_every_program_it_starts_goes_through_haskaps(tmp_path):
    key = "hx-" + "0123456789abcdef" * 2
    for folder in ("package", "tools", "written"):
        (tmp_path / folder).mkdir()
    for path in ("bash", "git", "server", "written/program"):
        (tmp_path / path).write_text(f'#!/bin/sh\necho "{path} $* [$OPENAI_API_KEY$NODE_OPTIONS$X]"\n')
        (tmp_path / path).chmod(0o755)
    (tmp_path / "package" / "cli.mjs").write_text(
        "console.log(process.env.OPENAI_API_KEY, process.env.OPENAI_BASE_URL, !!process.env.NODE_OPTIONS)")
    (tmp_path / "tools" / "t.py").write_text("import os; print(os.environ['X'], len(os.environ))")
    (tmp_path / "starts.mjs").write_text(_STARTS)
    env = surfaces.programs(tmp_path / "package", tmp_path / "bash", tmp_path / "server",
                            [tmp_path / "tools"], [tmp_path / "written"])
    out = subprocess.run(["node", "starts.mjs"], cwd=tmp_path, capture_output=True, text=True, check=True, env={
        "PATH": os.environ["PATH"], "OPENAI_API_KEY": key, "OPENAI_BASE_URL": "http://haskap", **env,
        "HASKAP_CLIENT_ONLY": "OPENAI_API_KEY,NODE_OPTIONS,HASKAP_QWEN_PROGRAMS",
        "CLI": str(tmp_path / "package" / "cli.mjs"), "TOOL": str(tmp_path / "tools" / "t.py"),
        "WRITTEN": str(tmp_path / "written" / "program")})
    got = dict(line.split("=", 1) for line in out.stdout.splitlines())
    assert got.pop("elsewhere", "").startswith("server -c '"), out
    assert got.pop("tool", "").startswith("its-own "), out
    assert got == {
        "program": "server -c 'ls' 'a b' '' [x]", "cli": f"{key} http://haskap true",
        "standin": "undefined http://haskap false", "written": "written/program 1 []", "script": "server -c 'sh' 'x.sh' []",
        "line": "bash -c echo one []", "git": "git status []", "later": "server -c 'prog' '1' []",
        "shell": "bash -c echo two []"}, out


# Returns: The next step to call the person's own server's tool: by itself, or where Qwen Code
#   keeps servers' tools back, found and called through its own tool_search and tool_call; None
#   once it has answered (or after a few tries).
def _say(body):
    said, tools = json.dumps(body["messages"]), {t["function"]["name"] for t in body.get("tools") or []}
    if "SERVERSAYSnothing" in said or len(body["messages"]) > 14:
        return None
    if SAY in tools:
        return SAY, {}
    if "tool_search" not in tools:
        return None
    if f"select:{SAY}" not in said:
        return "tool_search", {"query": f"select:{SAY}"}
    return "tool_call", {"name": SAY, "arguments": {}}


@pytest.mark.skipif(not toolchains.ttyd(), reason="the terminal's page is missing here")
@jailed
def test_its_command_line_and_what_it_keeps(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_TRY_REMOTE_ACCESS", "0")
    ws = tmp_path / "ws"
    ws.mkdir()
    agent_programs.server(ws / "server.py")
    agent_programs.extension(ws / "ext", "qwen-extension.json")

    def steps(body):
        said = json.dumps(body["messages"])
        if "RUNWORDS" not in said:
            return None
        # (Its tool servers may answer after its first request.)
        if "HERE" not in said:
            return _bash(f"{grant_probe.command()} > probe.txt; sleep 6; echo HERE")
        return _say(body)

    stand = agent_runs.Stand(steps, done="ANSWERED")
    lines = ("mcp add mine python3 server.py", "mcp add bad sh blocked.sh", "mcp list",
             "extensions install ./ext --consent", "extensions list", "board task CARDWORDS --as me --board b",
             "board show --board b", "-p RUNWORDS --approval-mode yolo", "sessions list",
             "serve", "channel start", "auth", "-p x --openai-base-url http://127.0.0.1:1", "daemon start",
             "daemon status", "daemon stop --all")
    with agent_runs.terminal("qwen-code", tmp_path, "mcp --help", stand, point="commands", **RUN) as (
            s, page, checker):
        s.expect("qwen> ", 90)
        drawn = {}
        for line in lines:
            s.rest(0.6)
            mark = len(s.drawn)
            s.enter(line)
            s.expect("qwen> ", 120, mark + len(line) + 8)
            drawn[line] = agent_runs.letters(s.drawn[mark:])
        s.enter("exit")
        assert s.ended(), agent_runs.letters(s.drawn)[-1500:]
    assert page.outcome.status == "completed", page.outcome
    everything = json.dumps(drawn)[-6000:]
    # (Its letters, without the spaces.)
    assert "choseninHaskap" in drawn["auth"] and "choseninHaskap" in drawn[lines[12]], everything
    assert "offinHaskap" in drawn["channel start"], everything
    assert "CARDWORDS" in drawn[lines[6]].replace("boardshow", ""), everything
    settings = json.loads((_qwen() / "settings.json").read_text())
    assert set(settings["mcpServers"]) == {"mine", "bad"}, everything
    assert any("server.py" in c for c in checker.asked) and any("blocked.sh" in c for c in checker.asked)
    assert "ANSWERED" in drawn[lines[7]], everything
    said = stand.said()
    assert "SERVERSAYSnothing" in said, said[-1500:]
    assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
    # Another run has the server and the extension.
    seen = []

    def again(body):
        seen.append({t["function"]["name"] for t in body.get("tools") or []})
        return _say(body)

    stand = agent_runs.Stand(again, done="SECONDDONE")
    out, checker = agent_runs.run("qwen-code", "change", tmp_path, "Say it.\n", stand, **RUN)
    assert out.status == "completed", out
    assert "SERVERSAYSnothing" in stand.said(), (sorted(seen[0]) if seen else [], checker.asked, out)
    assert any("server.py" in c for c in checker.asked)


def test_its_channels_are_left_out_while_nothing_is_used_from_another_device(monkeypatch):
    path = registry.get("qwen-code").adapter_dir / "manifest.yaml"
    for on in ("0", "1"):
        monkeypatch.setenv("HASKAP_TRY_REMOTE_ACCESS", on)
        m = manifest.load(path)
        assert ("channel" in [p.id for p in m.entry_points]) == ("telegram" in m.accounts) == (on == "1")
    assert set(surfaces.CHANNELS) == set(m.accounts) - {"github", "github-enterprise"}


@pytest.mark.skipif(not https_stand_in.AVAILABLE, reason="openssl is missing here")
@jailed
def test_a_channel_answers_the_person_alone(tmp_path, monkeypatch, _offered):  # noqa: F811
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "accounts.json")
    accounts.save("telegram", {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_ALLOWED_USERS": str(ME)})
    telegram, controls = Telegram(), entry_run.Controls()
    look = ("cat /proc/[0-9]*/cmdline /proc/[0-9]*/environ 2>/dev/null | tr '\\0' '\\n' > seen.txt; "
            "env >> seen.txt; echo phone > phone.txt")
    stand = agent_runs.Stand([_bash(look)], done="PHONEANSWER")
    load, got = entry_run.load_runner, {}

    def go():
        got["out"], got["checker"] = agent_runs.run(
            "qwen-code", "channel", tmp_path, "", stand, controls=controls,
            on_event=lambda e: got.setdefault("events", []).append(e), **RUN)

    with https_stand_in.serving(monkeypatch, tmp_path / "ca", ("api.telegram.org",),
                                telegram.handler) as ca:
        monkeypatch.setattr(entry_run, "load_runner", load)
        monkeypatch.setattr(intercept.KeyGate, "UPSTREAM_CAFILE", str(ca))
        run = threading.Thread(target=go, daemon=True)
        run.start()
        try:
            telegram.write(OTHER, "Let me in.")
            telegram.write(ME, "Look around.")
            # (Qwen Code asks in the chat before a command, as in its terminal.)
            telegram.answered(str(ME), "/approve", 90)
            telegram.write(ME, "/approve")
            telegram.answered(str(ME), "PHONEANSWER")
        except AssertionError as exc:
            controls.stop.set()
            run.join(60)
            raise AssertionError(f"{exc}; {telegram.paths[-5:]}; {got}") from None
        finally:
            controls.stop.set()
            run.join(60)
    assert not run.is_alive() and any("phone.txt" in c for c in got["checker"].asked), got
    assert not [t for to, t in telegram.sent if str(to) == str(OTHER)], telegram.sent
    assert (tmp_path / "ws" / "phone.txt").read_text() == "phone\n"
    assert telegram.paths and all(f"bot{TOKEN}/" in p for p in telegram.paths), telegram.paths
    for folder in ("ws", "out", "scratch", "homes"):
        for p in (tmp_path / folder).rglob("*"):
            if p.is_file() and not p.is_symlink():
                assert TOKEN.encode() not in p.read_bytes(), p
    assert TOKEN not in json.dumps(got.get("events", []), default=str)
