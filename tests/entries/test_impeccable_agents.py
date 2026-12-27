# tests/entries/test_impeccable_agents.py
# Purpose: Impeccable's own five sub-agents, which its author wrote for Codex
#   (.agents/skills/impeccable/agents/*.toml), are real sub-agents of whichever agent works for it
#   (manifest pack.codex_agents, harness.entries.packs.codex_agents): each read whole, a file that
#   sets a model or a permission refused; Codex given each as written, OpenCode and Claude Code
#   under the dashed name its skill calls; and, where they are installed, the pinned Codex and the
#   pinned Claude Code in their jails, against a stand-in model, start its finish reviewer by name,
#   which is told its own instructions, in a context of its own.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, packs, registry
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.entries.test_run_entry import _bwrap_works
from tests.entries.test_skill_packs import _codex_ready

ID = "impeccable"
NAMES = {"impeccable_asset_producer", "impeccable_documenter", "impeccable_finish_reviewer",
         "impeccable_manual_edit_applier", "impeccable_motion_reviewer"}
# What its finish reviewer alone is told, and what the task handed to it says.
ROLE = "You are the finishing reviewer for an Impeccable build"
MARK = "REVIEW-TASK-88d1"


# Answers every command check with yes.
class _Checker:
    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


def test_each_is_read_whole_and_one_that_sets_more_is_refused(tmp_path):
    pack = registry.get(ID)
    found = packs.codex_agents(pack)
    assert {a.name for a in found} == NAMES and packs.problems(pack) == []
    for a in found:
        doc = tomllib.loads(a.path.read_text(encoding="utf-8"))
        assert (a.description, a.instructions) == (doc["description"],
                                                   doc["developer_instructions"])
    folder = tmp_path / "agents"
    folder.mkdir()
    fake = SimpleNamespace(source_dir=tmp_path, manifest=SimpleNamespace(
        name="Pack", pack=SimpleNamespace(codex_agents="agents")))
    with pytest.raises(ValueError, match="holds none"):
        packs.codex_agents(fake)
    base = 'name = "a"\ndescription = "d"\ndeveloper_instructions = "i"\n'
    for more in ('model = "x"\n', 'sandbox_mode = "danger-full-access"\n',
                 '[mcp_servers.x]\ncommand = "sh"\n'):
        (folder / "a.toml").write_text(base + more)
        with pytest.raises(ValueError, match="stay the run's"):
            packs.codex_agents(fake)
    (folder / "a.toml").write_text(base.replace('"a"', '"../a"'))
    with pytest.raises(ValueError, match="plain name"):
        packs.codex_agents(fake)


def test_codex_opencode_and_claude_code_are_given_them(tmp_path):
    from adapters._shared import skills
    from adapters.codex_adapter.runner import agent_roles
    from adapters.opencode_adapter.runner import plugin_parts

    pack, ctx = registry.get(ID), SimpleNamespace(pack=ID)
    assert agent_roles(ctx, tmp_path / "codex") == 5
    for a in packs.codex_agents(pack):
        assert (tmp_path / "codex" / a.path.name).read_bytes() == a.path.read_bytes()
    agents = plugin_parts(ctx)["agents"]
    assert set(agents) == {n.replace("_", "-") for n in NAMES}
    assert ROLE in agents["impeccable-finish-reviewer"]["system"]
    skills.link_plugin_parts(ID, tmp_path / "plugin", tmp_path)
    files = {f.name: f for f in (tmp_path / "plugin" / "agents").iterdir()}
    assert set(files) == {n.replace("_", "-") + ".md" for n in NAMES}
    reviewer = files["impeccable-finish-reviewer.md"]
    fm = packs.frontmatter(reviewer)
    assert set(fm) == {"name", "description"} and fm["name"] == "impeccable-finish-reviewer"
    assert ROLE in packs.body(reviewer)


# Runs its design entry point on the stand-in model at ``port``, its engine a stand-in.
# Returns: The run's outcome.
def _run(tmp_path, monkeypatch, port, provider, model):
    from tests.entries.test_impeccable_pack import _standin_install

    inst = tmp_path / "inst"
    _standin_install(inst)
    real = install.installed
    monkeypatch.setattr(install, "installed", lambda e: inst if e.id == ID else real(e))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "index.html").write_text("<button>Pay</button>\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Design the checkout page.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        return entry_run.run_entry(
            ID, "design", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=port,
            provider=provider, workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model=model, checker=_Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)


@pytest.mark.skipif(not _codex_ready() or sys.platform == "win32",
                    reason="Codex is not installed or listed, or no sandbox")
def test_codex_starts_its_finish_reviewer_by_name(tmp_path, monkeypatch):
    from tests.support.standin_responses import Responses, call, text

    bodies: list[tuple[bool, str]] = []

    def script(body, _n):
        raw = json.dumps(body)
        outs = [i for i in body.get("input") or [] if isinstance(i, dict)
                and str(i.get("type") or "").endswith("call_output")]
        sub = ROLE in raw
        bodies.append((sub, raw))
        if sub:
            return text("disposition: ship")
        if not outs:
            return call("spawn_agent", {"agent_type": "impeccable_finish_reviewer",
                                        "message": f"{MARK}: review index.html"},
                        namespace="multi_agent_v1")
        if len(outs) == 1:
            said = outs[0].get("output")
            agent = json.loads(said).get("agent_id", "") if str(said).startswith("{") else ""
            return call("wait_agent", {"targets": [agent], "timeout_ms": 60000},
                        namespace="multi_agent_v1")
        return text("Finished.")

    stand = Responses(script)
    try:
        outcome = _run(tmp_path, monkeypatch, stand.port, "openai", "openai/gpt-5.4")
    finally:
        stand.close()
    assert outcome.status == "completed", outcome
    subs = [raw for sub, raw in bodies if sub]
    assert subs and MARK in subs[0], [b[1][-1500:] for b in bodies]
    # Fresh: the task its parent was given is not in its context; and its answer reached the parent.
    assert "Design the checkout page." not in subs[0]
    assert any("disposition: ship" in raw for sub, raw in bodies if not sub)


def _claude_ready() -> bool:
    from harness.subscription import claude_code as cc

    return cc.installed() is not None and _bwrap_works() and sys.platform != "win32"


@pytest.mark.skipif(not _claude_ready(), reason="Claude Code or bubblewrap is missing")
def test_claude_code_starts_its_finish_reviewer_by_name(tmp_path, monkeypatch):
    from tests.entries.test_host_subagents import _results, _user_text
    from tests.support.claude_standin import _message, _sse

    seen: list[tuple[bool, str, str]] = []

    # The stand-in Messages API: the parent starts the reviewer, which answers.
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))
                              or b"{}")
            system, said = json.dumps(body.get("system") or ""), _user_text(body)
            tools = [t.get("name") for t in body.get("tools") or [] if isinstance(t, dict)]
            sub = ROLE in system
            seen.append((sub, system, said))
            blocks, stop = [{"type": "text", "text": "disposition: ship" if sub
                             else "Finished."}], "end_turn"
            if tools and not sub and _results(body) == 0:
                blocks, stop = [{"type": "tool_use", "name": "Agent" if "Agent" in tools
                                 else "Task", "input": {
                    "description": "Finish review",
                    "subagent_type": "impeccable:impeccable-finish-reviewer",
                    "prompt": f"{MARK}: review index.html"}}], "tool_use"
            data = _sse(_message(str(body.get("model") or "claude"), blocks, stop))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        outcome = _run(tmp_path, monkeypatch, srv.server_address[1], "anthropic",
                       "anthropic/claude-sonnet-5")
    finally:
        srv.shutdown()
        srv.server_close()
    assert outcome.status == "completed", outcome
    lines = [json.loads(x) for x in (tmp_path / "scratch" / "claude-stream.jsonl").read_text(
        encoding="utf-8").splitlines() if x.startswith("{")]
    init = next(d for d in lines if d.get("subtype") == "init")
    assert {f"impeccable:{n.replace('_', '-')}" for n in NAMES} <= set(init["agents"])
    subs = [(system, said) for sub, system, said in seen if sub]
    assert subs and MARK in subs[0][1], [s[2][-500:] for s in seen]
    assert "Design the checkout page." not in subs[0][1]
