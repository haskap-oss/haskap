# tests/entries/test_real_clients_translated.py
# Purpose: The pinned Codex and Claude Code themselves, each launched as its own adapter launches
#   it (argv, environment, configuration), on every provider whose protocol is not the client's,
#   through Haskap's real model proxy to a strict stand-in of that provider
#   (tests.support.strict_providers): Codex's Responses API on an Anthropic key (sent as
#   Messages) and on every Chat Completions provider; Claude Code's Messages on an OpenAI key and
#   on every Chat Completions provider. The scripted model calls the client's own shell tool;
#   the client asks Haskap's safety check (stood in, allowing), runs the command, which writes
#   proof.txt, sends the result back, and finishes. Every request the provider gets passes its
#   rules, the provider gets its own key and never the grant, and the client exits 0.
#   Outside a jail (the jail is tests/entries/test_routes_by_kind.py's and the sandbox tests'):
#   only the model path is under test. Skipped where the pinned client is not installed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

import pytest

from harness.entries import install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import dispatch_gate, proxy, winsock_unix
from tests.support import strict_providers as sp

OPENROUTER_KEY = "sk-or-v1-fixture-key-never-real-1234"
CELLS = [(client, provider, model)
         for client, providers_ in (
             ("codex", ("anthropic", "kimi", "glm", "gemini", "qwen", "openrouter", "local")),
             ("claude-code", ("openai", "kimi", "glm", "gemini", "qwen", "openrouter", "local")))
         for provider, model in ((p, {
             "anthropic": "anthropic/claude-haiku-4-5", "openai": "openai/gpt-5.5",
             "kimi": "kimi/kimi-k3", "glm": "glm/glm-5.3", "gemini": "gemini/gemini-3-flash",
             "qwen": "qwen/qwen3-coder-plus",
             "openrouter": "openrouter/anthropic/claude-sonnet-5.5",
             "local": "local/qwen3-coder:30b"}[p]) for p in providers_)]


# Returns: Whether the pinned client is installed and runs on this computer: Haskap refuses an
#   entry whose manifest does not name this platform (support.here_refusal), as Claude Code's
#   and Codex's do not name Windows, where their programs are installed for the plans alone.
def _installed(entry_id: str) -> bool:
    e = registry.entries().get(entry_id)
    return (e is not None and install.platform_key() in e.manifest.platforms
            and install.installed(e) is not None)


# Haskap's risk-check service, stood in: allows every command and keeps what it was asked.
@pytest.fixture
def risk():
    folder = tempfile.mkdtemp(prefix="hk-risk-")
    path = os.path.join(folder, "r.sock")
    asked: list[str] = []
    srv = winsock_unix.unix_listen(path, 8)

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            with c:
                row = json.loads(c.makefile().readline() or "{}")
                # (What a hook had checked and the shell asks about again is no second check:
                # harness.entries.risk_service.)
                if not (row.get("again") is True and row.get("command") in asked):
                    asked.append(row.get("command", ""))
                c.sendall(json.dumps({"allowed": True, "reason": ""}).encode() + b"\n")

    threading.Thread(target=serve, daemon=True).start()
    yield SimpleNamespace(path=path, asked=asked)
    srv.close()
    os.unlink(path)
    os.rmdir(folder)


# Returns: The launch ``argv`` and environment ``env`` of a plan as they start outside a jail on
#   this computer. On Linux and macOS as they are. On Windows as Windows' jail starts them
#   (harness.platform.windows.windows_jail): the system Python a Linux jail runs its helpers with
#   (Claude Code's stream keeper) is the trusted interpreter, and Windows' own folders
#   (SystemRoot, without which no program here opens a socket), its program extensions and a
#   home, application data and temporary folders of the run's scratch ``scratch`` are given,
#   so neither client reads the person's own.
def launch_here(argv: list[str], env: dict[str, str], scratch) -> tuple[list[str],
                                                                         dict[str, str]]:
    if sys.platform != "win32":
        return argv, env
    from harness.platform.windows import windows_jail

    if argv and argv[0] == windows_jail.SYSTEM_PYTHON:
        argv = [sys.executable, *argv[1:]]
    root = os.environ.get("SystemRoot", "C:\\Windows")
    places = {"USERPROFILE": scratch, "APPDATA": scratch / "AppData" / "Roaming",
              "LOCALAPPDATA": scratch / "AppData" / "Local", "TEMP": scratch / "tmp",
              "TMP": scratch / "tmp"}
    for p in places.values():
        p.mkdir(parents=True, exist_ok=True)
    return argv, {"SystemRoot": root, "windir": root,
                  "ComSpec": os.path.join(root, "System32", "cmd.exe"),
                  "PATHEXT": os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD"),
                  **{k: str(v) for k, v in places.items()}, **env}


# Returns: The text of the file ``path`` a client's shell wrote: UTF-8, or UTF-16 by its byte
#   order mark, which Windows PowerShell's `>` (Codex's shell there) writes.
def written(path) -> str:
    raw = path.read_bytes()
    return raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") \
        else raw.decode("utf-8-sig")


@pytest.mark.parametrize("entry_id,provider,model", CELLS)
def test_the_real_client_runs_translated(tmp_path, monkeypatch, risk, entry_id, provider, model):
    if not _installed(entry_id):
        pytest.skip(f"the pinned {entry_id} is not installed here, or does not run here")
    from harness import providers

    # Each provider's own output-limit field, as Haskap's provider table documents it (Z.ai,
    # DashScope, OpenRouter and a local server: max_tokens; OpenAI, Kimi, Gemini: the Chat
    # Completions field, max_completion_tokens), the other refused.
    a = providers.adapter(provider)
    field = "" if provider == "anthropic" else (a.output_limit_field or "max_completion_tokens")
    # Gemini refuses $schema and propertyNames in tool parameters ("Unknown name ... Cannot find
    # field"), as reported against its OpenAI-compatible API; the stand-in does too.
    srv, base = sp.serve(field, ("$schema", "propertyNames") if provider == "gemini" else ())
    sp.SEEN.clear()
    monkeypatch.setitem(proxy.UPSTREAM, provider, base + ("" if provider == "anthropic" else "/v1"))
    monkeypatch.setattr(dispatch_gate, "decide", lambda route, **kw: SimpleNamespace(
        ok=True, billing="api", state="on", reason="", code=""))
    keys = {a.env: f"sk-fixture-never-real-{a.id}-0123456789abcdef"
            for a in providers.registry().values() if a.env}
    keys.update(ANTHROPIC_API_KEY="sk-ant-fixture-never-real-0123456789",
                OPENROUTER_API_KEY=OPENROUTER_KEY)
    if provider == "local":
        from harness.providers import local_models

        local_models.save(base + "/v1", [model.split("/", 1)[1]])
    connection = support.connection_of(provider)
    entry = registry.entries()[entry_id]
    try:
        with proxy.Proxy(dict(keys), generations={}) as p:
            token, _ = entry_run._model_grant(entry.manifest, p.state, entry.id, provider,
                                              connection, "call-real")
            for d in ("ws", "outputs", "scratch"):
                (tmp_path / d).mkdir()
            task = tmp_path / "task.md"
            task.write_text("Write the proof file with your shell tool, then say you are done.\n", encoding="utf-8")
            ctx = RunContext(entry=entry, entry_point=entry.manifest.entry_points[0],
                             install_dir=install.installed(entry), workspace=tmp_path / "ws",
                             outputs_dir=tmp_path / "outputs", scratch=tmp_path / "scratch",
                             inputs={"task": task}, connection=connection, model=model,
                             proxy_port=int(p.base_url.rsplit(":", 1)[1]), proxy_token=token,
                             risk_socket=risk.path)
            plan = entry_run.load_runner(entry).prepare(ctx)
            # Its own launch, outside a jail: PATH and HOME so it starts here, and the safety
            # check's socket as the jail names it (harness.entries.broker).
            env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "scratch"), **plan.env}
            env.setdefault("HASKAP_RISK_SOCKET", risk.path)
            argv, env = launch_here(list(plan.argv), env, tmp_path / "scratch")
            r = subprocess.run(argv, env=env, cwd=plan.chdir, capture_output=True,
                               text=True, timeout=180, stdin=subprocess.DEVNULL, check=False)
            calls = list(p.state.calls)
    finally:
        srv.shutdown()
        srv.server_close()
    said = f"{entry_id} on {provider}: exit {r.returncode}\n{r.stdout[-3000:]}\n{r.stderr[-2000:]}"
    assert r.returncode == 0, said
    assert sp.SEEN and not [s["refused"] for s in sp.SEEN if s["refused"]], said
    assert risk.asked == [f"echo {sp.PROOF} > proof.txt"], (risk.asked, said)
    assert written(tmp_path / "ws" / "proof.txt").strip() == sp.PROOF, said
    assert all(c.status == 200 and c.provider == provider for c in calls), calls
    assert token not in json.dumps(sp.SEEN)
