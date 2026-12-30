# tests/entries/test_pi_adapter.py
# Purpose: Runs the real, pinned pi through its adapter in its own bubblewrap jail, against a
#   scripted Chat Completions model reached only through Haskap's relay with the run's grant
#   token: it makes a change in its workspace with its shell, a command it runs never sees that
#   token (Haskap's extension's bash spawn hook, Haskap's confined shell), and a command Haskap's
#   safety check refuses is blocked by Haskap's pi extension before it runs, pi being told why.
#   Also: its manifest and pins (its own shrinkwrapped tree, hash-locked), the configuration the
#   adapter gives it (one provider at Haskap's proxy, nothing of the person's or a project's own),
#   and Haskap's extension's decisions (failing closed without a safety check).
# Used by: pytest (scripts/run_tests.py collects it). The pi runs are skipped where it is not
#   installed (`harness entries install pi`) or no sandbox can start.

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy
from tests.entries import test_opencode_adapter as oc
from tests.entries.test_bernstein_adapter import _runnable
from tests.support import grant_probe
from tests.support.sources import assert_source

HERE = Path(__file__).resolve().parents[2]
EXTENSION = HERE / "adapters" / "pi_adapter" / "extension" / "haskap.js"
STEPS = [("bash", {"command": "printf 'hello from pi\\n' > hello.txt"}),
         # What a command sees of the grant's variable: nothing (the extension's spawn hook).
         ("bash", {"command": 'echo "[${HASKAP_GRANT:-none}]" > grant.txt'}),
         # Nor anywhere else a program in the jail could look (tests/support/grant_probe.py).
         ("bash", {"command": grant_probe.command() + " > probe.txt"}),
         ("bash", {"command": "touch blocked.txt"}),
         None]
# Where the broker's private folder is made: /tmp (on Windows, which has none, the temporary
# folder).
PTMP = None if sys.platform == "win32" else "/tmp"
# On Windows its bash is Haskap's BusyBox (adapters/pi_adapter): the same commands, without the
# probe of every process's memory, a Linux one (/proc).
if sys.platform == "win32":
    STEPS = [s for s in STEPS if s is None or "grant-probe" not in s[1]["command"]]


def _entry():
    try:
        return registry.entries().get("pi")
    except ValueError:
        return None


def _installed():
    e = _entry()
    return install.installed(e) if e is not None else None


def test_its_manifest_routes_and_pinned_install():
    e = _entry()
    assert e is not None, "pi is listed in adapters/index.yaml"
    m = e.manifest
    assert_source(e)
    assert (m.upstream.tag, m.upstream.licence) == ("v0.85.1", "MIT")
    assert m.kind == "host-agent" and m.install.method == "npm-ci"
    lock = json.loads((e.adapter_dir / "package-lock.json").read_text(encoding="utf-8"))
    pkgs = {k: v for k, v in lock["packages"].items() if k}
    assert pkgs["node_modules/@earendil-works/pi-coding-agent"]["version"] == "0.85.1"
    # Every package by its registry integrity (its own shrinkwrap left five of its own out).
    assert all(v.get("integrity", "").startswith("sha512-") for v in pkgs.values())
    # Every cell.
    assert {(c, k) for c, row in support.adapter_matrix(m).items() for k, why in row.items()
            if why} == set() and not m.exceptions


def _ctx(tmp: Path, model: str, connection: str):
    from harness.entries.contract import RunContext

    e = _entry()
    task = tmp / "task.md"
    task.write_text("Do it.\n", encoding="utf-8")
    for d in ("ws", "out", "scratch"):
        (tmp / d).mkdir(exist_ok=True)
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=_installed() or tmp, workspace=tmp / "ws",
                      outputs_dir=tmp / "out", scratch=tmp / "scratch", inputs={"task": task},
                      connection=connection, model=model, proxy_port=broker.PROXY_PORT,
                      proxy_token="hx-" + "a" * 32, risk_socket=broker.RISK_INSIDE)


def test_its_configuration_is_one_provider_at_the_proxy_and_nothing_of_its_own():
    from adapters.pi_adapter import runner

    with tempfile.TemporaryDirectory() as d:
        ctx = _ctx(Path(d), "openai/gpt-4.1-mini", "api_key")
        doc = runner.models(ctx)
        assert list(doc["providers"]) == ["haskap"]
        p = doc["providers"]["haskap"]
        assert p["api"] == "openai-completions" and p["baseUrl"].startswith("http://127.0.0.1:")
        assert p["apiKey"] == "$HASKAP_GRANT" and [m["id"] for m in p["models"]] == ["gpt-4.1-mini"]
        a = runner.models(_ctx(Path(d), "anthropic/claude-sonnet-4-6", "api_key"))
        assert a["providers"]["haskap"]["api"] == "anthropic-messages"
        s = runner.settings(Path("/x/bash"))
        assert s == {"defaultProjectTrust": "never", "enableInstallTelemetry": False,
                     "shellPath": str(Path("/x/bash")), "packages": []}
        assert {"--no-extensions", "--no-skills", "--no-approve"} <= set(runner.QUIET_FLAGS)


# pi reasons and reads images where the model can (its models.json "reasoning" and "input"),
# from Haskap's capability registry, not its text-only, no-thinking default.
def test_pi_models_carry_reasoning_and_image_input_from_the_registry(monkeypatch):
    from dataclasses import dataclass

    from adapters.pi_adapter import runner
    from harness.catalog import capabilities

    @dataclass
    class _Cap:
        caps: frozenset
        reasoning: str
        context: int = 200000
        max_output: int = 64000

    with tempfile.TemporaryDirectory() as d:
        monkeypatch.setattr(capabilities, "capability",
                            lambda route, model: _Cap(frozenset({"vision"}), "in_output"))
        m = runner.models(_ctx(Path(d), "openai/gpt-5", "api_key"))["providers"]["haskap"]["models"][0]
        assert m["reasoning"] is True and m["input"] == ["text", "image"]
        monkeypatch.setattr(capabilities, "capability",
                            lambda route, model: _Cap(frozenset(), "none"))
        m2 = runner.models(_ctx(Path(d), "openai/gpt-5", "api_key"))["providers"]["haskap"]["models"][0]
        assert m2["reasoning"] is False and m2["input"] == ["text"]


@pytest.mark.skipif(oc._node() is None, reason="no Node to load the extension module with")
def test_its_extension_blocks_what_the_check_refuses_and_fails_closed(tmp_path):
    # Loaded outside pi: its import of pi's own package resolves from the installation.
    inst = _installed()
    if inst is None:
        pytest.skip("pi is not installed")
    probe = tmp_path / "probe.mjs"
    link = tmp_path / "node_modules"
    if sys.platform == "win32":
        import _winapi

        # (A link needs a privilege on Windows; a junction does not.)
        _winapi.CreateJunction(str(inst / "node_modules"), str(link))
    else:
        link.symlink_to(inst / "node_modules")
    shutil.copy2(EXTENSION, tmp_path / "haskap.js")
    probe.write_text(
        "import { decide, ask, withoutClientOnly } from './haskap.js'\n"
        "const refuse = async () => ({ allowed: false, reason: 'off limits' })\n"
        "const allow = async () => ({ allowed: true, reason: 'fine' })\n"
        "console.log(JSON.stringify([\n"
        "  await decide('bash', { command: 'touch x' }, '/', refuse),\n"
        "  (await decide('bash', { command: 'ls' }, '/', allow)) ?? null,\n"
        "  await decide('bash', {}, '/', allow),\n"
        "  (await decide('read', { path: 'a' }, '/', refuse)) ?? null,\n"
        "  await ask('ls', '/', ''),\n"
        "  withoutClientOnly({ A: '1', HASKAP_GRANT: 'x' }, ['HASKAP_GRANT']),\n"
        "]))\n", encoding="utf-8")
    got = json.loads(subprocess.run([oc._node(), str(probe)], capture_output=True, text=True,
                                    # (Loading pi's package takes tens of seconds
                                    # on a busy Windows PC.)
                                    timeout=240, check=True, cwd=tmp_path).stdout)
    refused, allowed, unread, other, nobody, env = got
    assert refused == {"block": True,
                       "reason": "Haskap's safety check did not allow this command: off limits"}
    assert allowed is None and other is None
    assert unread["block"] is True and "could not read" in unread["reason"]
    assert nobody["allowed"] is False and "not reachable" in nobody["reason"]
    assert env == {"A": "1"}


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works()


# Runs pi's "change" in its jail against the scripted model on an OpenAI key route.
# Returns: (its Outcome, every request the model saw).
def scenario(run_dir: Path):
    srv = oc._serve(STEPS)
    task = run_dir / "task.md"
    task.write_text("Create hello.txt containing 'hello from pi'.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        outcome = entry_run.run_entry(
            "pi", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=run_dir / "ws",
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=oc.Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, list(oc.ScriptedChat.seen)


@pytest.mark.skipif(not _ready(), reason="pi is not installed or listed here, or no sandbox")
def test_it_runs_jailed_and_haskaps_extension_blocks_what_haskap_refuses(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path)
    assert outcome.status == "completed", (outcome, (tmp_path / "scratch" / "pi-events.jsonl")
                                           .read_text(encoding="utf-8")[-3000:] if (tmp_path / "scratch" /
                                                                    "pi-events.jsonl").exists()
                                           else "")
    assert (tmp_path / "ws" / "hello.txt").read_text(encoding="utf-8") == "hello from pi\n"
    # The run's grant token never reached a command it ran.
    assert (tmp_path / "ws" / "grant.txt").read_text(encoding="utf-8") == "[none]\n"
    if sys.platform != "win32":
        assert grant_probe.found((tmp_path / "ws" / "probe.txt").read_text(encoding="utf-8")) \
            == "none"
    assert not (tmp_path / "ws" / "blocked.txt").exists()
    assert "Haskap's safety check did not allow" in " ".join(oc.tool_results(seen))
    assert seen and all(str(s["auth"]).startswith("Bearer hx-") for s in seen)
    # Its own tools only: no web tools, nothing an extension of the person's would add.
    offered = {t["function"]["name"] for s in seen for t in s["body"].get("tools") or ()}
    assert "bash" in offered and offered <= {"bash", "read", "fetch", "edit", "write", "grep", "find",
                                             "ls"}, offered


# An orchestrator's pi: its wrapper starts its program with its adapter's controls, the
# orchestrator's provider, model, extensions, skills and project trust dropped, its package
# commands refused, and a call's rendered skills checked and given one --skill each. A task's
# leading "agent: pi" line names it. (On Windows the wrapper is the same text, run by BusyBox's
# sh through <command>.exe.)
def test_an_orchestrators_pi_gets_exactly_pis_own_controls(tmp_path):
    import dataclasses

    from adapters._shared import host_agents

    _entry()
    if _installed() is None:
        pytest.skip("pi is not installed here")
    ralph = registry.get("ralph-orchestrator")
    from harness.entries.contract import RunContext

    task = tmp_path / "task.md"
    task.write_text("agent: pi\nReview it.\n", encoding="utf-8")
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir()
    ctx = RunContext(entry=ralph, entry_point=ralph.manifest.entry_points[0],
                     install_dir=tmp_path, workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                     scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
                     model="openai/gpt-4.1-mini", proxy_port=broker.PROXY_PORT,
                     proxy_token="hx-" + "a" * 32, risk_socket=broker.RISK_INSIDE)
    assert host_agents.choose(ctx, ralph.manifest.agents) == "pi"
    h = host_agents.prepare(ctx, "pi", tmp_path / "bin", rendered_skills=".pi/agent/skills")
    assert str(h.flags[0]).endswith("cli.js") and "-e" in h.flags and "--no-approve" in h.flags
    stand = tmp_path / "node-standin"
    stand.write_text("#!/bin/sh\nfor a do printf 'arg %s\\n' \"$a\"; done\n", encoding="utf-8")
    stand.chmod(0o755)
    # (On Windows a program, as the pinned binary is there: its sh text run by BusyBox's sh.)
    runnable = _runnable(stand)

    def written(name: str, **change) -> str:
        if sys.platform == "win32":
            folder = tmp_path / name
            folder.mkdir()
            host_agents.write_wrapper(dataclasses.replace(h, binary=runnable, bin_dir=folder,
                                                          **change))
            return str(folder / f"{h.command}.exe")
        path = tmp_path / name
        path.write_text(host_agents.wrapper_text(dataclasses.replace(h, binary=stand, **change)),
                        encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    wrapper = written("wrapped-pi")
    env = {"PATH": "/usr/bin:/bin", "HASKAP_HOST_GRANT": ctx.proxy_token,
           **({"SystemRoot": os.environ["SystemRoot"]} if sys.platform == "win32" else {})}
    refused = subprocess.run([wrapper, "install", "npm:x"], capture_output=True, text=True,
                             env=env, check=False)
    assert refused.returncode == 64 and "not offered" in refused.stderr
    text = host_agents.wrapper_text(dataclasses.replace(h, binary=stand))
    # (The client's path quoted where it needs it: on Windows, by its backslashes.)
    assert re.search(r"skills_client\.py'? \.pi/agent/skills --for pi", text) and "--skill" in text
    # Without the rendered-skills step (its socket is the jail's): the orchestrator's own
    # options as Headless gives them.
    plain = written("wrapped-pi-plain", rendered_skills="")
    done = subprocess.run([plain, "--no-session", "--mode", "json", "--provider", "openai",
                           "--model", "gpt-x", "-e", "/evil.js", "--skill", "/s", "--approve",
                           "--tools", "read,bash,edit,write", "Do it."],
                          capture_output=True, text=True, env=env, check=True)
    args = [ln[4:] for ln in done.stdout.splitlines()]
    assert args[:len(h.flags)] == list(h.flags) and args[-1] == "Do it."
    rest = args[len(h.flags):]
    assert "/evil.js" not in rest and "/s" not in rest and "--approve" not in rest
    assert "gpt-x" not in rest and "openai" not in rest
    assert rest[:3] == ["--no-session", "--mode", "json"] and "read,bash,edit,write" in rest


# On Windows pi starts by Haskap's agent start (injail/agent_start.py), which installs a trusted
# project's packages first when told to: a package that failed ends the run before pi starts,
# saying why (as the install's shell does on Linux); with every one installed, pi starts.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own start (agent_start.py)")
def test_on_windows_its_start_installs_a_projects_packages_first(tmp_path):
    from adapters.pi_adapter import runner

    start = HERE / "adapters" / "_shared" / "injail" / "agent_start.py"
    stream = tmp_path / "stream.txt"
    told = {"kind": "pi", "node": str(tmp_path / "no-node.exe"), "npm": str(tmp_path / "npm.js"),
            "root": str(tmp_path / "root"), "prefix": str(tmp_path / "prefix"),
            "packages": {"npm": ["is-number@7.0.0"], "git": []}}
    env = {**os.environ, "HASKAP_STREAM": str(stream)}
    program = [sys.executable, "-c", "print('pi-started')"]
    failed = subprocess.run([sys.executable, "-I", str(start), *program], capture_output=True,
                            text=True, env={**env, runner.PI_INSTALL_ENV: json.dumps(told)},
                            check=False)
    assert failed.returncode == runner.NPM_FAILED
    assert "could not install the project's packages" in failed.stderr and "is-number" in failed.stderr
    assert not stream.exists()
    told["packages"] = {"npm": [], "git": []}
    done = subprocess.run([sys.executable, "-I", str(start), *program], capture_output=True,
                          text=True, env={**env, runner.PI_INSTALL_ENV: json.dumps(told)},
                          check=False)
    assert done.returncode == 0 and stream.read_text(encoding="utf-8").strip() == "pi-started"
