# tests/support/pack_run.py
# Purpose: Runs a skill pack for real (its run path, broker and jail) on Codex or OpenCode against a
#   stand-in model that has the host run command lines in its shell, for the tests of what a
#   pack's own programs do in a run: nothing reaches a model, and what each command printed comes
#   back as its host read it.
# Used by: the tests of skill packs' own programs (tests/entries/test_*_pack.py,
#   tests/entries/test_plugin_hooks.py).

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

# A model of each host's that is offered its plain edit and command tools.
MODELS = {"codex": "openai/gpt-5.4", "opencode": "openai/gpt-4.1-mini",
          "claude-code": "claude-sonnet-5"}


# Haskap's check of commands, standing in: every command allowed and noted in ``asked``.
class Checker:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        self.asked.append(action.command)
        return risk_checker.Decision(True, "fine")


# Returns: Whether pack ``pack``, host ``host`` and the sandbox are here, for a test's skipif.
def ready(pack: str, host: str = "codex") -> bool:
    from harness.entries import install, registry
    from tests.entries.test_run_entry import _bwrap_works

    return sys.platform == "linux" and all(
        (e := registry.get(i)) is not None and not e.source_refusal()
        and install.installed(e) is not None for i in (pack, host)) and _bwrap_works()


# Runs ``pack``'s ``point`` on ``host`` against the model on ``port``, with ``files`` ({path: text
#   or bytes}) in its working copy; ``kw`` goes to run_entry.
# Returns: (its working copy, its outcome, its Checker).
def run(tmp_path: Path, monkeypatch, pack: str, point: str, host: str, port: int, *,
        task: str = "Do it.\n", files: dict | None = None, checker: Checker | None = None, **kw):
    from harness.entries import broker, packs, registry
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    monkeypatch.setattr(packs, "choose_host", lambda *a, **k: registry.get(host))
    checker = checker or Checker()
    ws, out = tmp_path / "ws", tmp_path / "out"
    ws.mkdir(parents=True, exist_ok=True)
    for name, said in (files or {}).items():
        f = ws / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(said if isinstance(said, bytes) else said.encode())
    asked = tmp_path / "task.md"
    asked.write_text(task, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxh-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(pack, point, **{
            "proxy_state": proxy.ProxyState({}, generations={}), "proxy_port": port,
            "provider": "openai", "workspace": ws, "outputs_dir": out,
            "scratch": tmp_path / "scratch", "inputs": {"task": asked}, "connection": "api_key",
            "model": MODELS[host], "checker": checker,
            "broker_path": str(ptmp / broker.SOCKET_NAME), "tmp": ptmp, **kw})
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return ws, outcome, checker


# Runs ``lines`` one after another in ``pack``'s run on Codex (its shell tool, ``wait_ms`` each; one
#   that is a step of its own, standin_responses.call's, is taken as it is: an MCP tool's call).
#   ``other`` answers the pack's programs' own model calls ((path, body) -> (status, answer)).
# Returns: (what each printed, its working copy, its outcome, its Checker).
def commands(tmp_path: Path, monkeypatch, pack: str, point: str, lines: list, *,
             wait_ms: int = 120_000, other=None, **kw):
    from tests.support.standin_responses import Responses, call, text

    steps = [c if isinstance(c, dict) else
             call("exec_command", {"cmd": c, "yield_time_ms": wait_ms, "max_output_tokens": 20_000})
             for c in lines]
    stand = Responses(lambda body, n: [*steps, text("Done.")][min(_done(body), len(steps))])
    stand.other = other
    try:
        ws, outcome, checker = run(tmp_path, monkeypatch, pack, point, "codex", stand.port, **kw)
    finally:
        stand.close()
    asked = [r["body"] for r in stand.responses()]
    last = max(asked, key=_done, default={})
    said = [str(i.get("output")) for i in last.get("input") or [] if _output(i)]
    return said, ws, outcome, checker


# Returns: Whether item ``i`` of a request is a tool's result.
def _output(i) -> bool:
    return isinstance(i, dict) and str(i.get("type")).endswith("_output")


# Returns: How many of the host's tool results request ``body`` holds.
def _done(body: dict) -> int:
    return sum(1 for i in body.get("input") or [] if _output(i))
