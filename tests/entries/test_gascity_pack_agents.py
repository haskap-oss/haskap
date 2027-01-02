# tests/entries/test_gascity_pack_agents.py
# Purpose: An agent of a project's own Gas City pack that is another coding agent than the city's
#   (adapters/gascity_adapter/runner.py apart): which one it is and on which connection, what is
#   refused by the agent's name; and, where Gas City, Claude Code and Codex are installed, a real
#   city of stand-ins whose pack has a Codex agent: its pane, folder, grant and variables, Gas City's
#   commands from its jail (shim/haskap_gc_relay.py), and what it cannot write, read or have run.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where Gas City, one of
#   the agents or ttyd is not installed or no sandbox can start.

from __future__ import annotations

import dataclasses
import hashlib
import http.server
import json
import re
import subprocess
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from adapters.gascity_adapter import runner
from harness.entries import homes, registry, steering
from harness.entries import run as entry_run
from harness.runtime import toolchains
from tests.entries import test_gascity_adapter as gascity
from tests.entries.test_gascity_adapter import _ctx, _installed, _ready, _shim
from tests.entries.test_gascity_city import City, _more, linux, pack, until
from tests.support import agent_runs

plan = gascity.plan    # (Its fixture: Claude Code signed in, in a folder of the test's.)
opens = pytest.mark.skipif(
    not _ready("claude-code") or not _ready("codex") or toolchains.ttyd() is None,
    reason="Gas City, Claude Code, Codex or ttyd is not installed, or no sandbox")

# The stand-in for the pack's Codex: says what it finds and what it may do from its jail.
AGENT = r'''#!/usr/bin/python3 -I
import glob, hashlib, json, os, socket, subprocess, sys, time
log = os.environ["STANDIN_LOG"]
rec = {"argv": sys.argv[1:], "cwd": os.getcwd(), "agent": os.environ.get("GC_AGENT"),
       "size": list(os.get_terminal_size()), "tty": os.isatty(0), "ran": {}, "wrote": {},
       "env": sorted(k for k in os.environ if k.startswith(("GC_", "HASKAP_", "STANDIN")))}
def save():
    json.dump(rec, open(os.path.join(log, "agent.tmp"), "w"))
    os.replace(os.path.join(log, "agent.tmp"), os.path.join(log, "agent.json"))
def run(name, *words, **k):
    p = subprocess.run(words, capture_output=True, text=True, timeout=200, **k)
    rec["ran"][name] = [p.returncode, (p.stdout + p.stderr)[-1500:]]; save()
def write(name, path):
    try:
        open(path, "a").write("x"); rec["wrote"][name] = True
    except OSError as exc:
        rec["wrote"][name] = str(exc)
sys.stdout.write("› "); sys.stdout.flush()
city = os.environ["GC_CITY_PATH"] if "GC_CITY_PATH" in os.environ else os.environ["GC_CITY"]
write("own", "mine.txt")
write("rig", os.path.join(os.path.dirname(city), "rig", "from-helper.txt"))
write("settings", os.path.join(city, "city.toml"))
write("pack", os.path.join(city, "packs", "own", "assets", "probe.py"))
write("other", os.path.join(city, ".gc", "agents", "mayor", "x"))
write("programs", subprocess.run(["sh", "-c", "command -v gc"], capture_output=True, text=True).stdout.strip())
rec["grants"] = sorted({hashlib.sha256(v.split(b"=", 1)[1]).hexdigest()
    for p in glob.glob("/proc/[0-9]*/environ") for v in open(p, "rb").read().split(b"\0")
    if b"HOST_GRANT=" in v})
save()
run("version", "gc", "version")
run("create", "gc", "bd", "create", "From the pack's Codex")
run("list", "gc", "bd", "list", "--all", "--json")
run("input", "bd", "create", "Second", "--body-file", "-", input="Its text\n")
run("mail", "gc", "mail", "check")
run("adds", "gc", "agent", "add", "--name", "more")
run("nudge", "gc", "session", "nudge", "gastown.mayor", "hello from the pack")
run("send", "gc", "mail", "send", "mayor", "-s", "Hi", "-m", "There")
run("sling", "gc", "sling", "own.helper", "A slung thing")
run("blocked", "gc", "bd", "create", "blocked.txt")
call = open(subprocess.run(["sh", "-c", "command -v gc"], capture_output=True, text=True).stdout.strip()).read()
relay = call.split(" call ")[1].split()
run("sh", "/usr/bin/python3", "-I", call.split(" -I ")[1].split()[0], "call", relay[0], "sh", "-c", "echo hi")
rec["done"] = True; save()
for line in sys.stdin:
    pass
'''


# Gas City's runner with stand-ins for the city's agents and for the pack's Codex.
class Two(City):

    def __init__(self, tmp_path: Path, log: Path, real: bool = False) -> None:
        super().__init__(tmp_path, log)
        self.untouched, self.grant = real, ""
        self.codex = tmp_path / "standin" / "codex"
        self.codex.write_text(AGENT, encoding="utf-8")
        self.codex.chmod(0o755)

    def prepare(self, ctx):
        from adapters._shared import host_agents

        p = super().prepare(ctx)
        (jail,) = p.agent_jails
        assert (jail.host, jail.command) == ("codex", "codex")
        self.grant = ctx.proxy_token
        if self.untouched:
            return p
        wrapper = Path(jail.binary)
        text = wrapper.read_text(encoding="utf-8")
        # (Its terminal, after every check its wrapper makes.)
        line = next(ln for ln in text.splitlines() if ln.startswith("exec ")
                    and "--dangerously-bypass-hook-trust" in ln)
        host_agents.safe_write_program(wrapper, text.replace(line, f'exec {self.codex} "$@"'))
        jail = dataclasses.replace(jail, env={**jail.env, "STANDIN_LOG": str(self.log)},
                                   ro=(*jail.ro, self.codex.parent), rw=(*jail.rw, self.log))
        return dataclasses.replace(p, agent_jails=(jail,))


# Returns: the run ``ctx`` on ``connection`` with the task ``task``, its project's pack in ops/ whose
# helper has ``more`` in its agent.toml, and that pack.
def asked(tmp_path: Path, connection: str, task: str, more: str, model: str = ""):
    inst = _installed()
    tmp_path.mkdir(exist_ok=True)
    if inst is None:
        pytest.skip("Gas City is not installed here")
    ctx = _ctx(tmp_path, connection, inst)
    ctx = dataclasses.replace(ctx, model=model or ctx.model)
    ctx.inputs["task"].write_text(task, encoding="utf-8")
    ops = pack(ctx.workspace / "ops")
    _more(ops / "agents/helper/agent.toml", more)
    return ctx, ops


needs_codex = pytest.mark.skipif(
    not _ready("claude-code") or not _ready("codex"), reason="an agent is not installed")


# A city on the Claude plan with the ChatGPT plan beside it: the pack's Codex is the ChatGPT plan's own
# client, on that connection, in a jail that holds nothing of the city's agent's.
@linux
@needs_codex
def test_a_packs_codex_runs_on_the_second_connection(tmp_path, plan):
    from harness.entries.contract import Connection

    ctx, _ops = asked(tmp_path, "claude_sub", "pack: ops\n- Add a.txt\n", 'provider = "codex"\n')
    ctx = dataclasses.replace(ctx, more=(Connection(
        connection="chatgpt_sub", model="chatgpt/gpt-5.5", proxy_token="hx-" + "b" * 32),))
    lp = runner.RUNNER.prepare(ctx)
    (jail,) = lp.agent_jails
    assert (jail.host, jail.connection) == ("codex", "chatgpt_sub")
    assert lp.agents == {"claude_sub": "claude-code", "chatgpt_sub": "codex"}
    assert jail.workdirs == (runner.city_dir(ctx) / ".gc" / "agents" / "helper",)
    # Of the city it may write the rig and its upstream alone, and reads neither the sign-in nor the
    # city's own scratch, wrapper or grant.
    city = runner.city_dir(ctx)
    its = jail.binary.parent.parent
    assert {x for x in jail.rw if x != its and its not in x.parents} == {
        city.parent / "rig", city.parent / "upstream.git"}
    held = [str(x) for x in (*jail.ro, *jail.rw)]
    assert not any(str(plan).startswith(x) or str(ctx.scratch / "bin") in x or x == str(ctx.scratch)
                   for x in held), held
    assert ctx.proxy_token not in str(jail.env) and "ANTHROPIC" not in str(jail.env)
    # The city starts it by its own name, on that connection's model.
    argv = list(lp.argv)
    assert argv[argv.index("--apart") + 1] == "codex=gpt-5.5"
    assert argv[argv.index("--pack-agent") + 1] == "helper=Codex CLI"
    toml = tomllib.loads((ctx.scratch / "own-pack/pack/agents/helper/agent.toml").read_text())
    assert toml["provider"] == "haskap-own-codex"


# Each refusal names the agent and says what to do.
@linux
@needs_codex
@pytest.mark.parametrize("more, why", [
    ('provider = "cursor"\n', ("agent helper of the pack asks for the coding agent cursor, which "
                              "Haskap has no adapter for")),
    ('provider = "codex"\n', ("agent helper of the pack has a coding agent of its own, so it may "
                             "write only a folder of its own")),
])
def test_an_agent_that_cannot_be_is_refused_by_name(tmp_path, plan, more, why):
    ctx, ops = asked(tmp_path, "claude_sub", "pack: ops\n- Add a.txt\n", more)
    if "cursor" not in more:
        (ops / "agents/helper/agent.toml").write_text(
            'scope = "city"\nmax_active_sessions = 1\n' + more, encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(why)):
        runner.RUNNER.prepare(ctx)


@linux
@needs_codex
def test_an_agent_not_installed_here_or_with_no_connection_is_refused_by_name(tmp_path, plan,
                                                                             monkeypatch):
    from adapters._shared import host_agents

    ctx, _ops = asked(tmp_path, "claude_sub", "pack: ops\n- Add a.txt\n", 'provider = "codex"\n')
    real = host_agents.prepare

    def without(c, host, *a, **k):
        if host == "codex":
            raise ValueError("Codex CLI is not installed")
        return real(c, host, *a, **k)

    with monkeypatch.context() as m, pytest.raises(
            ValueError, match="agent helper of the pack: Codex CLI is not installed"):
        m.setattr(host_agents, "prepare", without)
        runner.RUNNER.prepare(ctx)
    codex = registry.get("codex")
    none = SimpleNamespace(manifest=SimpleNamespace(
        name="Codex CLI", models=SimpleNamespace(connections={"claude_sub": "unsupported"})))
    monkeypatch.setattr(registry, "get", lambda i, *a: none if i == "codex" else codex)
    with pytest.raises(ValueError, match="agent helper of the pack is Codex CLI, which works on "
                                         "none of this run's connections"):
        runner.connection_for(ctx, "codex", "helper")


# A Codex city takes the pack too: its agents' folders are covered and trusted beforehand, one that
# opens in the rig has the rig's own configuration covered there; one whose folders cannot be known
# is refused by its name.
@linux
@needs_codex
def test_a_codex_city_takes_a_pack_whose_folders_are_known(tmp_path):
    task = "agent: codex\npack: ops\n- Add a.txt\n"
    ctx, ops = asked(tmp_path / "1", "api_key", task, "", "openai/gpt-5.5")
    for d in ("2", "3"):
        (tmp_path / d / "scratch").mkdir(parents=True)
    lp = runner.RUNNER.prepare(ctx)
    helper = runner.city_dir(ctx) / ".gc" / "agents" / "helper"
    assert helper / ".codex" in lp.hidden and "--rig-covered" not in lp.argv
    assert not lp.agent_jails
    (ops / "agents/helper/agent.toml").write_text("max_active_sessions = 1\n", encoding="utf-8")
    lp = runner.RUNNER.prepare(dataclasses.replace(ctx, scratch=tmp_path / "2" / "scratch"))
    assert "--rig-covered" in lp.argv
    (ops / "agents/helper/agent.toml").write_text(
        'scope = "city"\nwork_dir = ".gc/agents/{{.AgentBase}}"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="agent helper: it may have any number of sessions"):
        runner.RUNNER.prepare(dataclasses.replace(ctx, scratch=tmp_path / "3" / "scratch"))


# The rig made in a folder whose covered paths are there already: all of its files but those, and a
# clean status.
@linux
def test_the_rig_is_made_around_what_is_covered(tmp_path, monkeypatch):
    s = _shim()
    s._log = (tmp_path / "log").open("a")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    for k, v in s.IDENTITY:
        s.run(["git", "config", "--global", k, v], quiet=True)
    ws, rig = tmp_path / "ws", tmp_path / "rig"
    (ws / ".codex").mkdir(parents=True)
    (ws / ".codex/config.toml").write_text("x = 1\n", encoding="utf-8")
    (ws / "a.txt").write_text("a\n", encoding="utf-8")
    (rig / ".codex").mkdir(parents=True)
    (rig / ".codex").chmod(0o555)
    try:
        s.snapshot(ws, tmp_path / "snap", tmp_path / "up.git", rig, covered=[".codex"])
        told = [s.run(["git", "-C", str(rig), *w], quiet=True).stdout
                for w in (["status", "--porcelain"], ["remote", "get-url", "origin"])]
    finally:
        (rig / ".codex").chmod(0o755)
    assert told == ["", f"file://{tmp_path / 'up.git'}\n"]
    assert (rig / "a.txt").is_file() and not list((rig / ".codex").iterdir())


# The plan says, before Start, which coding agent each agent of the pack is, and what it waits for.
@linux
def test_the_plan_says_which_coding_agent_each_is(tmp_path, monkeypatch):
    from harness.ui import entries_routes, plan_runs

    ops = pack(tmp_path / "ops")
    _more(ops / "agents/helper/agent.toml", 'provider = "codex"\n')
    e, project = registry.get("gascity"), {"path": str(tmp_path)}
    monkeypatch.setattr(entries_routes, "card", lambda _e: {"installed": True})
    got = plan_runs.own_agents(e, "pack: ops\n- Add a.txt\n", project)
    assert "helper (Codex CLI)" in got["words"] and got["blockers"] == []
    monkeypatch.setattr(entries_routes, "card", lambda _e: {"installed": False})
    assert "Codex CLI" in plan_runs.own_agents(e, "pack: ops\nx", project)["blockers"][0]
    (ops / "agents/helper/agent.toml").write_text('provider = "cursor"\n', encoding="utf-8")
    got = plan_runs.own_agents(e, "pack: ops\nx", project)
    assert got["words"] == "" and "cursor" in got["blockers"][0]
    for task in ("- Add a.txt", "pack: ../ops\nx", "pack: none\nx", "beads: zero\npack: ops\n"):
        assert plan_runs.own_agents(e, task, project) == {"words": "", "blockers": []}


# What a model would answer Codex: one message. Each request's path and grant is kept.
class Model(http.server.BaseHTTPRequestHandler):

    asked: ClassVar[list] = []
    said: ClassVar[list] = []

    def do_POST(self):
        self.said.append(self.rfile.read(int(self.headers.get("content-length") or 0)))
        self.asked.append((self.path, self.headers.get("authorization")
                           or self.headers.get("x-api-key") or ""))
        said = {"type": "message", "id": "m1", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": "HELPER-HERE", "annotations": []}]}
        done = {"id": "r1", "object": "response", "status": "completed", "output": [said],
                "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for kind, more in (("response.created", {"response": {**done, "status": "in_progress",
                                                              "output": []}}),
                           ("response.output_item.added", {"output_index": 0, "item": said}),
                           ("response.output_item.done", {"output_index": 0, "item": said}),
                           ("response.completed", {"response": done})):
            self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **more})}\n\n"
                             .encode())

    def log_message(self, *_a):
        pass


# Runs a city in ``tmp_path`` whose pack's helper is Codex (or what ``more`` makes of the pack), by
# ``runner`` with the model ``model``, until ``there()`` holds. Returns: its outcome.
def city_of_two(tmp_path: Path, monkeypatch, runner, checker, there, model=None, more=None,
                task="agent: claude-code\npack: ops\n", provider="anthropic",
                named="anthropic/claude-haiku-4-5"):
    from adapters._shared import terminal
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws, page = tmp_path / "ws", None
    pack(ws / "ops")
    if more is None:
        _more(ws / "ops/agents/helper/agent.toml", 'provider = "codex"\n')
    else:
        more(ws)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost"]
    for words in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "start"]):
        subprocess.run([*git, *words], cwd=ws, check=True)
    try:
        with preview_run.serving("gascity", "city", tmp_path, task, terminal.PORT,
                                 runner=runner, checker=checker, model=model, provider=provider,
                                 named=named) as page:
            assert until(there, 200), "the pack's agent did not get to work"
            talk(page, terminal.PORT, (
                (b"gastown.mayor 0:", b"\x02"), (b"", b"d"), (b"gc> ", b"exit\r")), wait=120)
            page.run.join(240)
        return page.outcome
    finally:
        for f in (tmp_path / "scratch" / "gascity").glob("*.log"):
            print(f"== {f.name}\n" + f.read_text(encoding="utf-8")[-6000:])
        print(page and page.outcome)


@linux
@opens
def test_a_packs_agent_is_a_codex_of_its_own(tmp_path, monkeypatch):
    log, checker = tmp_path / "log", agent_runs.Checker("blocked.txt")
    said, runner = log / "agent.json", Two(tmp_path, log)
    outcome = city_of_two(tmp_path, monkeypatch, runner, checker, lambda: said.is_file()
                          and json.loads(said.read_text()).get("done"))
    assert outcome.status == "completed", outcome
    found = json.loads(said.read_text(encoding="utf-8"))
    work = tmp_path / "scratch" / "gascity"
    city = work / "city"
    # In its pane, as the pack's agent, on the run's model, with Codex's controls.
    assert found["tty"] and found["size"] == [80, 24] and found["agent"] == "own.helper"
    assert found["argv"][:2] == ["--model", "claude-haiku-4-5"] and "Help." in found["argv"][2]
    assert found["cwd"] == str(city / ".gc" / "agents" / "helper")
    # Its own folder and the rig are its to write; nothing else of the city is.
    assert (city / ".gc/agents/helper/mine.txt").is_file() and (work / "rig/from-helper.txt").is_file()
    assert found["wrote"]["own"] is True and "Read-only" in found["wrote"]["pack"]
    assert "Read-only" in found["wrote"]["programs"]
    assert not (city / ".gc/agents/mayor/x").exists()
    # It holds a grant of its own and never the city's.
    assert len(found["grants"]) == 1
    assert hashlib.sha256(runner.grant.encode()).hexdigest() not in found["grants"]
    # Gas City's commands run in the city for it, each checked first, and nothing else does.
    ran = found["ran"]
    assert not any(ran[k][0] for k in ("version", "create", "list", "input", "nudge", "send",
                                       "sling")), ran
    assert "From the pack's Codex" in ran["list"][1]
    assert ran["blocked"][0] == 126 and "refused" in ran["blocked"][1]
    assert ran["sh"][0] == 64 and "sh is not run in the city" in ran["sh"][1]
    # The city's own settings stay as they are, by those commands too: neither they nor its
    # supervisor, which they do not reach, add an agent (a program of the agent's choice).
    assert not (city / "city.toml").read_text(encoding="utf-8").endswith("x")
    assert ran["adds"][0] and "permission denied" in ran["adds"][1], ran["adds"]
    assert not list(city.glob("agents/more*"))
    rec = json.loads((tmp_path / "out" / "collaborate.json").read_text(encoding="utf-8"))
    assert rec["agents"] == {"helper": "Codex CLI"}


# (The real Codex: its terminal starts there and reaches its model by a grant of its own.)
@linux
@opens
def test_the_real_codex_works_as_a_packs_agent(tmp_path, monkeypatch):
    log = tmp_path / "log"
    runner = Two(tmp_path, log, real=True)
    panes = tmp_path / "scratch" / "gascity" / "panes.log"
    Model.asked, Model.said = [], []
    outcome = city_of_two(tmp_path, monkeypatch, runner, agent_runs.Checker("blocked.txt"),
                          lambda: panes.is_file() and "HELPER-HERE" in panes.read_text(
                              encoding="utf-8"), Model)
    assert outcome.status == "completed", outcome
    assert Model.asked and all(auth and runner.grant not in auth for _p, auth in Model.asked)
    # Its requests are its step's in the run's graph.
    for point in ("collaborate", "city"):
        rules = registry.get("gascity").manifest.signals.entry_points[point]
        text = steering.instructions("openai_responses", Model.said[0])
        assert [r.step for r in rules if r.asks and re.search(r.asks, text)] == ["pack-agents"]


# Gas City's runner with a stand-in for the pack's Claude Code beside the real Codex of the city.
class Beside:

    def __init__(self, tmp_path: Path, log: Path) -> None:
        self.real, self.log = entry_run.load_runner(registry.get("gascity")), log
        self.claude = tmp_path / "standin" / "claude"
        for d in (log, self.claude.parent):
            d.mkdir(exist_ok=True)
        self.claude.write_text(AGENT, encoding="utf-8")
        self.claude.chmod(0o755)

    def prepare(self, ctx):
        from adapters._shared import host_agents
        from harness.subscription import claude_code as cc

        p = self.real.prepare(ctx)
        (jail,) = p.agent_jails
        wrapper, binary = Path(jail.binary), str(cc.installed()["binary"])
        text = wrapper.read_text(encoding="utf-8")
        assert f"exec {binary} " in text
        host_agents.safe_write_program(wrapper, text.replace(binary, str(self.claude)))
        jail = dataclasses.replace(jail, env={**jail.env, "STANDIN_LOG": str(self.log)},
                                   ro=(*jail.ro, self.claude.parent), rw=(*jail.rw, self.log))
        return dataclasses.replace(p, agent_jails=(jail,))

    def interpret(self, ctx, returncode, outputs, problems):
        return self.real.interpret(ctx, returncode, outputs, problems)


# The other way round: a Codex city whose pack has a Claude Code agent, with an MCP server of its
# own, and an agent of the city's own Codex that opens in the rig, whose .codex is covered there.
@linux
@opens
def test_a_codex_city_with_a_claude_code_agent_and_one_in_the_rig(tmp_path, monkeypatch):
    log, panes = tmp_path / "log", tmp_path / "scratch" / "gascity" / "panes.log"
    said = log / "agent.json"

    def more(ws: Path) -> None:
        ops = ws / "ops"
        _more(ops / "agents/helper/agent.toml", 'provider = "claude"\n')
        (ops / "agents/helper/mcp").mkdir()
        (ops / "agents/helper/mcp/notes.toml").write_text(
            'name = "notes"\ncommand = "python3"\nargs = ["-V"]\n', encoding="utf-8")
        (ops / "agents/smith").mkdir()
        (ops / "agents/smith/agent.toml").write_text(
            'scope = "rig"\nmax_active_sessions = 1\n', encoding="utf-8")
        (ops / "agents/smith/prompt.md").write_text("Forge.\n", encoding="utf-8")
        _more(ops / "pack.toml", '\n[[named_session]]\ntemplate = "smith"\nscope = "rig"\n'
                                 'mode = "always"\n')
        (ws / ".codex").mkdir()
        (ws / ".codex/config.toml").write_text("model_verbosity = \"low\"\n", encoding="utf-8")

    def there() -> bool:
        shown = panes.read_text(encoding="utf-8") if panes.is_file() else ""
        return said.is_file() and json.loads(said.read_text()).get("done") and any(
            "own__smith" in x.split("\n")[0] and "HELPER-HERE" in x for x in shown.split("===== "))

    Model.asked, Model.said = [], []
    outcome = city_of_two(tmp_path, monkeypatch, Beside(tmp_path, log),
                          agent_runs.Checker("blocked.txt"), there, Model, more,
                          "agent: codex\npack: ops\n", "openai", "openai/gpt-5.5")
    assert outcome.status == "completed", outcome
    found = json.loads(said.read_text(encoding="utf-8"))
    assert found["agent"] == "own.helper" and found["ran"]["create"][0] == 0, found["ran"]
    assert any("notes" in a for a in found["argv"]), found["argv"]
    # Each of the city's own agents has its grant and the run's model, those with a long first prompt
    # too (Gas City starts them by a line of `sh`).
    shown = panes.read_text(encoding="utf-8")
    assert "Missing environment variable" not in shown and "Try new model" not in shown
    # The rig is whole but for what is covered in it, and its status is clean of it.
    rig = tmp_path / "scratch" / "gascity" / "rig"
    assert (rig / "ops/pack.toml").is_file() and not (rig / ".codex/config.toml").exists()
    left = subprocess.run(["git", "-C", str(rig), "status", "--porcelain"], capture_output=True,
                          text=True, check=True).stdout
    assert ".codex" not in left
    # And the project's own is as it was: nothing Gas City writes for Codex came into it.
    ws = tmp_path / "ws"
    assert (ws / ".codex/config.toml").read_text(encoding="utf-8") == "model_verbosity = \"low\"\n"
    now = subprocess.run(["git", "-C", str(ws), "status", "--porcelain", "-uall"], capture_output=True, text=True, check=True).stdout
    assert now.splitlines() == ["?? from-helper.txt"]
