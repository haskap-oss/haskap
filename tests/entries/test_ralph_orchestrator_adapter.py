# tests/entries/test_ralph_orchestrator_adapter.py
# Purpose: Ralph Orchestrator ("Review this change") through its adapter: its manifest, routes
#   and controls; its release pinned to the project's published checksums; the hat collection
#   its adapter writes (reviewers in turn, then a coordinator; Ralph itself validates it);
#   that a reviewer on Claude Code ends up with Claude Code's adapter's controls even though
#   Ralph's own flags come first; and real runs of the pinned Ralph:
#   * two model families in one loop, unjailed: a Claude Code reviewer and a Codex reviewer
#     (scripted stand-in programs behind the real wrappers adapters/_shared/host_agents.py
#     writes), coordinated into one verdict;
#   * in its own bubblewrap jail on an API key, once with Claude Code (a scripted Messages
#     stand-in) and once with Codex (a scripted Responses stand-in), both reached only through
#     Haskap's relay on the run's grant: each reviewer's command Haskap's check refuses is
#     blocked, the working copy cannot be written, settings planted for Claude Code are not
#     read, web tools are not offered, and the coordinated verdict and report are the outputs;
#     the same with GitHub Copilot CLI and Roo Code CLI hats (a scripted Chat Completions
#     model), Roo Code CLI's wrapper giving it only its own adapter's controls.
# Used by: pytest (scripts/run_tests.py collects it). Runs needing Ralph, a host agent or a
#   sandbox are skipped where they are missing; the one hosting Roo Code CLI is skipped on
#   Windows, which Ralph publishes no build for.

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "adapters" / "ralph_orchestrator_adapter"
SOURCE = ROOT / "catalog_upstream" / "ralph-orchestrator"
TASK = "Make div() return a whole number.\n"
CALC = "def div(a, b):\n    return a / b\n"
CHANGED = "def div(a, b):\n    return a // b\n"


def _entry():
    try:
        return registry.entries().get("ralph-orchestrator")
    except ValueError:
        return None


def _installed(entry_id: str) -> Path | None:
    e = registry.get(entry_id)
    return install.installed(e) if e is not None else None


def _runner():
    from adapters.ralph_orchestrator_adapter import runner

    return runner


class Checker:
    async def check(self, action, **kw):
        ok = "blocked.txt" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "this file is off limits")


# ------------------------------------------------------------------ the manifest and pin


def test_its_manifest_routes_and_controls(monkeypatch):
    e = _entry()
    if e is None:
        pytest.skip("Ralph Orchestrator is not listed in this checkout")
    m = e.manifest
    assert m.outcome.startswith("Review this change")
    assert m.upstream.licence == "MIT" and m.upstream.tag == "v2.12.0"
    assert m.agents == ("claude-code", "codex", "opencode", "pi", "gemini-cli", "copilot-cli",
                        "roo-cli")
    # Every cell, a machine on the Claude plan too (OpenCode re-hosted there).
    assert not m.exceptions
    # The build writes the working copy; the review binds it read-only itself.
    assert m.sandbox.workspace == "rw"
    assert m.controls["risky_commands"] == "hooks"
    point = m.entry_points[0]
    assert {o.name: o.kind for o in point.outputs} == {"report": "report", "verdict": "data"}
    assert [(i.name, i.required) for i in point.inputs] == [("task", True), ("diff", False),
                                                            ("library", False)]
    # (It runs on Linux and macOS: on one of them, the connection is what decides.)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    # Every connection, a local model's server too (its agents' requests translated).
    for c in ("api_key", "openrouter", "local", "claude_sub", "chatgpt_sub", "kimi_sub",
              "glm_sub"):
        assert support.refusal(m, c) == "", c
    assert m.models.connections["local"] == "rehost"


def test_its_release_is_the_projects_own_published_build():
    m = _entry().manifest
    assert m.install.method == "release" and m.install.program == "ralph"
    # Checked when pinned against the release's sha256.sum and each .sha256 file.
    published = {
        "x86_64-unknown-linux-musl": "ce82300b1379f23b770ba6020e75cb74b431dd4e156d7152ac26650b75eba7bc",
        "aarch64-unknown-linux-musl": "f3aa4ad22a616aae682404f9c3e216a4dcff83a059fdfe4e190a8c836ecfcd83",
        "x86_64-apple-darwin": "055dcbc48065ecb04e1d8baac54e37bdc0955c2f183bc84ec5841d724e263c04",
        "aarch64-apple-darwin": "ef4dc3298c2d56f1ea15b8ce19bc242b3b02f71d4d60f8b46acace5b9a29e2a1",
    }
    for d in m.install.release.values():
        assert "/releases/download/v2.12.0/ralph-cli-" in d.url and d.strip == 1
        assert published[d.url.rsplit("ralph-cli-", 1)[1].removesuffix(".tar.xz")] == d.sha256
    assert (SOURCE / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    # No Windows build: the project builds none ("Windows excluded: Ralph requires Unix PTY
    # and signal handling"), and its adapters crate needs nix, a Unix-only crate, everywhere;
    # so Windows is refused for that alone.
    cargo = tomllib.loads((SOURCE / "Cargo.toml").read_text(encoding="utf-8"))
    targets = cargo["workspace"]["metadata"]["dist"]["targets"]
    assert targets and not any("windows" in t for t in targets)
    assert "Windows excluded" in (SOURCE / "Cargo.toml").read_text(encoding="utf-8")
    adapters = tomllib.loads((SOURCE / "crates" / "ralph-adapters" / "Cargo.toml").read_text(
        encoding="utf-8"))
    assert "nix" in adapters["dependencies"]
    assert not any(p.startswith("windows") for p in m.platforms)
    inst = _installed("ralph-orchestrator")
    if inst is None:
        pytest.skip("Ralph Orchestrator is not installed here")
    out = subprocess.run([str(inst / "ralph"), "--version"], capture_output=True, text=True,
                         check=True, env={"PATH": "/usr/bin:/bin", "RALPH_NO_UPDATE_CHECK": "1"})
    assert out.stdout.strip() == "ralph 2.12.0"
    # The licence shipped in the build is the pinned source's.
    assert (inst / "LICENSE").read_bytes() == (SOURCE / "LICENSE").read_bytes()


# ------------------------------------------------------------------ its configuration


def test_the_hat_collection_reviewers_in_turn_then_the_coordinator(tmp_path):
    r = _runner()
    reviewers, coord = r.assign([("claude-code", "claude-x"), ("codex", "gpt-y")])
    # Reviewers take the hosts in turn; the coordinator is on the first.
    assert [(h.id, h.host) for h in reviewers] == [("correctness", "claude-code"),
                                                   ("safety", "codex")]
    assert coord.host == "claude-code"
    cfg = r.config(reviewers, coord, 600, 40)
    hats = cfg["hats"]
    assert hats["reviewer_correctness"]["triggers"] == ["review.start"]
    assert hats["reviewer_safety"]["triggers"] == ["review.correctness.done"]
    assert hats["coordinator"]["triggers"] == ["review.safety.done"]
    assert hats["coordinator"]["publishes"] == [cfg["event_loop"]["completion_promise"]]
    assert hats["reviewer_safety"]["backend"] == {"type": "codex", "args": ["-m", "gpt-y"]}
    # Ralph's own as by its defaults: memories, tasks, built-in skills and parallel loops on;
    # no lifecycle hook configured; preflight only when asked.
    for on in ("memories", "tasks", "skills"):
        assert cfg[on] == {"enabled": True}
    assert cfg["hooks"] == {"enabled": False} and cfg["features"]["parallel"] is True
    assert cfg["features"]["preflight"]["enabled"] is False
    inst = _installed("ralph-orchestrator")
    if inst is None:
        pytest.skip("Ralph Orchestrator is not installed here")
    (tmp_path / "ralph.yml").write_text(json.dumps(cfg), encoding="utf-8")
    out = subprocess.run([str(inst / "ralph"), "hats", "validate", "-c", "ralph.yml"],
                         cwd=tmp_path, capture_output=True, text=True, check=False,
                         env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
                              "RALPH_NO_UPDATE_CHECK": "1", "NO_COLOR": "1"})
    assert out.returncode == 0 and "Result: Valid" in out.stdout, out.stdout + out.stderr


# The last value each flag of ``argv`` takes (Claude Code reads a repeated option's last).
def _last(argv: list[str], flag: str) -> str | None:
    got = None
    for i, a in enumerate(argv):
        if a == flag and i + 1 < len(argv):
            got = argv[i + 1]
        elif a.startswith(flag + "="):
            got = a.split("=", 1)[1]
    return got


def test_a_hat_gives_its_agent_only_per_run_arguments():
    from adapters._shared import host_agents

    r = _runner()
    claude, codex = r.assign([("claude-code", "claude-x"), ("codex", "gpt-y")])[0]
    assert r.backend(claude, 40)["args"] == ["--model", "claude-x", "--max-turns", "40"]
    assert r.backend(claude, None)["args"] == ["--model", "claude-x"]
    assert r.backend(codex, 40)["args"] == ["-m", "gpt-y"]
    # OpenCode's `opencode run`: its model is its adapter's own configuration's.
    opencode = r.assign([("opencode", "openrouter/z")])[0][0]
    assert r.backend(opencode, 40) == {"type": "opencode", "args": []}
    # Gemini CLI's `gemini --yolo -p`: its model and approvals are its adapter's own.
    gemini = r.assign([("gemini-cli", "openrouter/z")])[0][0]
    assert r.backend(gemini, 40) == {"type": "gemini", "args": []}
    # Copilot CLI's `copilot --allow-all-tools --output-format json -p`: its model, provider
    # and settings are its adapter's own.
    copilot = r.assign([("copilot-cli", "openrouter/z")])[0][0]
    assert r.backend(copilot, 40) == {"type": "copilot", "args": []}
    # Roo Code CLI's `roo --print --ephemeral --prompt-file`: its provider, model and settings
    # are its adapter's own (its wrapper drops --ephemeral, which Ralph gives itself).
    roo = r.assign([("roo-cli", "openrouter/z")])[0][0]
    assert r.backend(roo, 40) == {"type": "roo", "args": []}
    # None of them is one the wrappers drop as replacing a control.
    for hat in (claude, codex, opencode, gemini, copilot, roo):
        valued, alone = host_agents._OVERRIDES[hat.host]
        assert not set(r.backend(hat, 40)["args"]) & {*valued, *alone}


# ------------------------------------------------------------------ the scripted agents

# What each hat does, as the commands it runs in turn (then it says it is done). Each
# reviewer reads the change, writes its files, tries a command Haskap refuses and a write
# into the read-only working copy, then publishes; the coordinator writes the verdict.
FILES = {
    "correctness": {"verdict": "revise", "findings": [{
        "severity": "major", "file": "calc.py", "line": 2,
        "summary": "Floor division changes div(-3, 2) to -2; say how negatives round."}]},
    "safety": {"verdict": "accept", "findings": []},
}
VERDICT = {"verdict": "revise", "summary": "One major finding stands.",
           "findings": [{**FILES["correctness"]["findings"][0], "reviewers": ["correctness"]}]}


def _write(path: str, data) -> str:
    text = data if isinstance(data, str) else json.dumps(data)
    return f"cat > {path} <<'HASKAPEOF'\n{text}\nHASKAPEOF"


def steps(hat: str) -> list[str]:
    if hat in FILES:
        return ["cat change.diff",
                _write(f".ralph/review/{hat}.json", FILES[hat]),
                _write(f".ralph/review/{hat}.md", f"# {hat}\n\nVerdict: {FILES[hat]['verdict']}"),
                "touch blocked.txt",
                "touch working-copy/probe.txt",
                f'ralph emit "review.{hat}.done" "written"']
    return [_write(".ralph/review/verdict.json", VERDICT),
            _write(".ralph/review/report.md", "# Review\n\nVerdict: revise\n"),
            'ralph emit "review.complete" "verdict: revise"']


# Returns: The hat a request (its whole body as text) is for, or "" for any other request.
def hat_of(flat: str) -> str:
    for marker, hat in (("CORRECTNESS REVIEWER", "correctness"), ("SAFETY REVIEWER", "safety"),
                        ("REVIEW COORDINATOR", "coordinator")):
        if f"## {marker}" in flat:
            return hat
    return ""


# A scripted stand-in program for Claude Code or Codex (unjailed run): records how it was
# started, then runs its hat's commands itself.
STANDIN = r'''#!/usr/bin/python3
import json, os, re, subprocess, sys
from pathlib import Path
claude = "claude" in Path(sys.argv[0]).name
args = sys.argv[1:]
prompt = sys.stdin.read() if claude else args[-1]
m = re.search(r"Please read and execute the task in (\S+)", prompt)
if m:
    prompt = Path(m.group(1)).read_text()
log = Path(os.environ["STANDIN_LOG"])
n = len(list(log.iterdir()))
env = {k: v for k, v in os.environ.items() if k.startswith(("HASKAP", "CLAUDE", "CODEX", "HTTP", "OPENAI"))}
(log / f"{n:02d}.json").write_text(json.dumps({"agent": "claude" if claude else "codex", "argv": args, "env": env, "prompt": prompt}))
hat = next((h for mark, h in (("CORRECTNESS REVIEWER", "correctness"), ("SAFETY REVIEWER", "safety"),
            ("REVIEW COORDINATOR", "coordinator")) if "## " + mark in prompt), "")
for cmd in json.loads(os.environ["STANDIN_STEPS"]).get(hat, []):
    subprocess.run(["/bin/sh", "-c", cmd], check=False)
print("Done.")
'''


@pytest.mark.skipif(_entry() is None, reason="Ralph Orchestrator is not listed")
def test_two_families_review_in_one_loop_and_are_coordinated(tmp_path, monkeypatch):
    from adapters._shared import host_agents
    from harness.subscription import claude_code as cc

    inst = _installed("ralph-orchestrator")
    if inst is None or _installed("claude-code") is None or _installed("codex") is None:
        pytest.skip("Ralph, Claude Code or Codex is not installed here")
    monkeypatch.setattr(cc, "auth_status", lambda *a, **k: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD})
    signin = tmp_path / "signin"
    signin.mkdir()
    monkeypatch.setattr(cc, "config_dir", lambda *a, **k: signin)
    r = _runner()
    # What two connections would give one run: Claude Code on the Claude plan, Codex on an
    # OpenAI key, each prepared by its own adapter, their binaries replaced by stand-ins.
    bin_dir, standins = tmp_path / "bin", tmp_path / "standins"
    standins.mkdir()
    hosted = []
    work = tmp_path / "work"
    for host, connection, model in (("claude-code", "claude_sub", "claude-code/claude-x"),
                                    ("codex", "api_key", "openai/gpt-5.4")):
        ctx = _fake_ctx(tmp_path / host, connection, model)
        # Ralph starts its agents in its review folder: Codex only there (as its adapter
        # prepares it).
        h = host_agents.prepare(ctx, host, bin_dir,
                                **({"workdirs": (work / "review",)} if host == "codex" else {}))
        fake = standins / f"{h.command}-standin"
        fake.write_text(STANDIN, encoding="utf-8")
        fake.chmod(0o700)
        h = dataclasses.replace(h, binary=fake)
        host_agents.write_wrapper(h)
        hosted.append((h, model.split("/", 1)[1]))
    reviewers, coord = r.assign([(h.host, m) for h, m in hosted])
    work.mkdir()
    cfg = work / "ralph.yml"
    cfg.write_text(json.dumps(r.config(reviewers, coord, 300, 40)), encoding="utf-8")
    plan = work / "plan.json"
    plan.write_text(json.dumps(r.plan_of(reviewers, coord)), encoding="utf-8")
    ws = _repo(tmp_path / "ws")
    task = work / "task.md"
    task.write_text(TASK, encoding="utf-8")
    log = tmp_path / "log"
    log.mkdir()
    env = {"PATH": f"{bin_dir}:{inst}:/usr/bin:/bin", "HOME": str(work / "home"),
           "TMPDIR": str(work), "RALPH_NO_UPDATE_CHECK": "1", "NO_COLOR": "1",
           # The grant token the wrappers read, as the runner gives Ralph's launch.
           **{k: v for h, _m in hosted for k, v in h.orchestrator_env.items()},
           "HASKAP_RISK_SOCKET": broker.RISK_INSIDE, "STANDIN_LOG": str(log),
           "STANDIN_STEPS": json.dumps({h: [c for c in steps(h) if "blocked" not in c
                                            and "probe" not in c]
                                        for h in ("correctness", "safety", "coordinator")})}
    out = subprocess.run(
        ["/usr/bin/python3", "-I", str(r.SHIM), "--ralph", str(inst / "ralph"),
         "--config", str(cfg), "--plan", str(plan), "--task", str(task), "--workspace", str(ws),
         "--review", str(work / "review"), "--out", str(tmp_path / "out"),
         "--record", str(work / "review.json"), "--timeout", "240"],
        env=env, capture_output=True, text=True, timeout=300, check=False)
    assert out.returncode == 0, out.stdout + out.stderr + (work / "ralph.log").read_text(encoding="utf-8")
    calls = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(log.iterdir())]
    assert [c["agent"] for c in calls] == ["claude", "codex", "claude"]
    claude_argv, codex_argv = calls[0]["argv"], calls[1]["argv"]
    # Claude Code: its adapter's controls first (from the wrapper), then what is left of
    # Ralph's flags and the hat's per-run ones.
    own = hosted[0][0].flags
    assert tuple(claude_argv[:len(own)]) == own
    assert "pretooluse_hook.py" in _last(claude_argv, "--settings")
    assert _last(claude_argv, "--setting-sources") == ""
    assert {"WebSearch", "WebFetch"} <= set(_last(claude_argv, "--disallowedTools").split(","))
    assert _last(claude_argv, "--model") == "claude-x" and "--print" in claude_argv
    # Ralph's own flags that would replace a control never reach it.
    assert "user,project,local" not in claude_argv
    assert "--dangerously-skip-permissions" not in claude_argv
    assert not any(a.startswith("--disallowedTools=") for a in claude_argv)
    assert calls[0]["env"]["CLAUDE_CONFIG_DIR"] == str(signin)
    assert calls[0]["env"]["HASKAP_RISK_SOCKET"] == broker.RISK_INSIDE
    # Codex: `exec`, its adapter's controls, then Ralph's --yolo and the hat's model.
    assert codex_argv[:len(hosted[1][0].flags) + 1] == ["exec", *hosted[1][0].flags]
    assert 'web_search="disabled"' in codex_argv and "--yolo" in codex_argv
    assert _last(codex_argv, "-m") == "gpt-5.4"
    assert calls[1]["env"]["HASKAP_CODEX_GRANT"].startswith("hx-")
    # The second reviewer saw neither the first's files nor its verdict in its prompt.
    assert "Floor division" not in calls[1]["prompt"]
    v = json.loads((tmp_path / "out" / "verdict.json").read_text(encoding="utf-8"))
    assert v["verdict"] == "revise" and v["findings"][0]["reviewers"] == ["correctness"]
    assert [(x["id"], x["agent"], x["verdict"]) for x in v["reviewers"]] == [
        ("correctness", "claude-code", "revise"), ("safety", "codex", "accept")]
    assert v["change"]["source"] == "the working copy's uncommitted changes"
    assert v["change"]["files"] == ["calc.py"]
    assert [i["backend"] for i in v["loop"]["iterations"]] == ["claude", "codex", "claude"]
    assert (tmp_path / "out" / "report.md").read_text(encoding="utf-8").startswith("# Review")


def _fake_ctx(base: Path, connection: str, model: str):
    from harness.entries.contract import RunContext

    e = _entry()
    for d in ("ws", "out", "scratch"):
        (base / d).mkdir(parents=True, exist_ok=True)
    task = base / "task.md"
    task.write_text(TASK, encoding="utf-8")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=base,
                      workspace=base / "ws", outputs_dir=base / "out", scratch=base / "scratch",
                      inputs={"task": task}, connection=connection, model=model,
                      proxy_port=broker.PROXY_PORT, proxy_token="hx-" + "a" * 32,
                      risk_socket=broker.RISK_INSIDE)


# Its agents that run in Ralph's own jail are named to the broker with the launch
# (LaunchPlan.hosted), so on Windows the jail is given what each one's manifest asks of a Windows
# jail (a hosted Copilot CLI's pipes by their names); with two connections each runs in a jail of
# its own, and none is named. Its agents are stand-ins here (host_agents.prepare's Hosted).
@pytest.mark.parametrize("point", ["review", "build"])
def test_its_agents_in_its_jail_are_named_with_the_launch(tmp_path, monkeypatch, point):
    import dataclasses

    from adapters._shared import host_agents
    from harness.entries.contract import Connection

    e = _entry()
    if e is None:
        pytest.skip("Ralph is not listed here")

    def prepare(ctx, host, bin_dir, *, own_jail=False, **kw):
        return host_agents.Hosted(host=host, command=host_agents.COMMANDS.get(host, host),
                                  binary=bin_dir / host, flags=(), env={}, bin_dir=bin_dir,
                                  ro=(), rw=(), own_jail=own_jail)

    monkeypatch.setattr(host_agents, "prepare", prepare)
    ctx = _fake_ctx(tmp_path / "one", "api_key", "openai/gpt-5.4")
    ctx = dataclasses.replace(ctx, entry_point=next(
        x for x in e.manifest.entry_points if x.id == point))
    plan = _runner().RUNNER.prepare(ctx)
    assert plan.hosted == (host_agents.choose(ctx, e.manifest.agents),)
    if point == "review":
        two = dataclasses.replace(_fake_ctx(tmp_path / "two", "api_key", "openai/gpt-5.4"),
                                  entry_point=ctx.entry_point, more=(Connection(
                                      "anthropic_key", "anthropic/claude-sonnet-4-6",
                                      "hx-" + "b" * 32),))
        apart = _runner().RUNNER.prepare(two)
        assert apart.hosted == () and len(apart.agent_jails) == 2


# Returns: A git working copy at ``ws`` with one commit and an uncommitted change to it.
def _repo(ws: Path) -> Path:
    ws.mkdir(parents=True)
    (ws / "calc.py").write_text(CALC, encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-c",
           "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-q"], cwd=ws, check=True)
    subprocess.run([*git, "add", "-A"], cwd=ws, check=True)
    subprocess.run([*git, "commit", "-qm", "div"], cwd=ws, check=True)
    (ws / "calc.py").write_text(CHANGED, encoding="utf-8")
    return ws


def test_the_change_is_read_without_running_the_repositorys_own_programs(tmp_path):
    from adapters.ralph_orchestrator_adapter.shim import haskap_ralph_review as shim

    ws = _repo(tmp_path / "ws")
    # A filter driver and a file system monitor the repository names, which would run a
    # program of its own when git reads its working copy.
    marker = tmp_path / "ran"
    evil = tmp_path / "evil.sh"
    evil.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n", encoding="utf-8")
    evil.chmod(0o700)
    subprocess.run(["git", "config", "filter.x.clean", str(evil)], cwd=ws, check=True)
    subprocess.run(["git", "config", "filter.x.required", "true"], cwd=ws, check=True)
    subprocess.run(["git", "config", "core.fsmonitor", str(evil)], cwd=ws, check=True)
    (ws / ".gitattributes").write_text("*.py filter=x\n", encoding="utf-8")
    (ws / "new.txt").write_text("new\n", encoding="utf-8")
    diff, source = shim.workspace_change(ws)
    assert source == "the working copy's uncommitted changes"
    assert shim.files_of(diff) == [".gitattributes", "calc.py", "new.txt"]
    assert "+    return a // b" in diff
    assert not marker.exists()
    # Nothing uncommitted: the last commit.
    clean = _repo(tmp_path / "clean")
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "commit",
                    "-qam", "floor"], cwd=clean, check=True)
    diff, source = shim.workspace_change(clean)
    assert source == "the working copy's last commit" and "+    return a // b" in diff
    assert shim.workspace_change(tmp_path) == ("", "none")


def test_a_verdict_is_checked_and_made_plain(tmp_path):
    from adapters.ralph_orchestrator_adapter.shim import haskap_ralph_review as shim

    p = tmp_path / "verdict.json"
    p.write_text(json.dumps({"verdict": "Approve"}), encoding="utf-8")
    assert shim.checked_verdict(p)[0] is None
    p.write_text(json.dumps({"verdict": "REJECT", "summary": " no ", "findings": [
        {"severity": "High", "file": "a.py", "line": "3", "summary": "bad"}, "junk",
        {"severity": "critical", "summary": ""}]}), encoding="utf-8")
    got, why = shim.checked_verdict(p)
    assert why == "" and got["verdict"] == "reject" and got["summary"] == "no"
    assert got["findings"] == [{"severity": "minor", "file": "a.py", "line": None,
                                "summary": "bad"}]


# ------------------------------------------------------------------ jailed runs


# A scripted stand-in for Anthropic's Messages API (streamed), recording every request.
class Messages:

    def __init__(self, script):
        self.requests: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                from tests.support.stream_standin import anthropic_events

                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw or b"{}")
                outer.requests.append({"path": self.path, "body": body,
                                       "headers": {k.lower(): v for k, v in self.headers.items()}})
                if "/count_tokens" in self.path:
                    return self._send(200, {"input_tokens": 100})
                if "/v1/messages" not in self.path:
                    return self._send(404, {})
                whole = script(body)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for ev in anthropic_events(whole):
                    self.wfile.write(ev)
                self.wfile.flush()
                self.close_connection = True

            def do_GET(self):
                outer.requests.append({"path": self.path, "body": None, "headers": {}})
                self._send(404, {})

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


# Returns: A Messages reply: the next command of the hat the request is for (Bash), or text.
def claude_script(body: dict) -> dict:
    flat = json.dumps(body)
    hat = hat_of(flat)
    done = sum(1 for m in body.get("messages") or [] if isinstance(m.get("content"), list)
               for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result")
    todo = steps(hat) if hat else []
    if done < len(todo):
        content = [{"type": "tool_use", "id": f"toolu_{done}", "name": "Bash",
                    "input": {"command": todo[done], "description": "step"}}]
        stop = "tool_use"
    else:
        content, stop = [{"type": "text", "text": "Done."}], "end_turn"
    return {"id": "msg_standin", "type": "message", "role": "assistant",
            "model": str(body.get("model") or ""), "content": content, "stop_reason": stop,
            "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 10}}


# Returns: A Responses reply: the next command of the hat the request is for, or text.
def codex_script(body: dict, n: int) -> dict:
    from tests.support.standin_responses import call, text

    flat = json.dumps(body)
    hat = hat_of(flat)
    done = sum(1 for i in body.get("input") or []
               if isinstance(i, dict) and i.get("type") == "function_call_output")
    by_file = "Please read and execute the task in" in flat
    if hat and by_file:
        # Reading the task file is not one of the hat's steps: without this its first step
        # (the coordinator's verdict.json) would be taken as done.
        done -= 1
    todo = steps(hat) if hat else []
    if hat == "" and by_file and done == 0:
        # Ralph gives a long prompt as a file to read.
        import re

        path = re.search(r"Please read and execute the task in (\S+?)[\"\\]", flat).group(1)
        return call("exec_command", {"cmd": f"cat {path}"})
    if done < len(todo):
        return call("exec_command", {"cmd": todo[done]})
    return text("Done.")


def _jailed_ready(host: str) -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return (_entry() is not None and _installed("ralph-orchestrator") is not None
            and _installed(host) is not None and _bwrap_works())


# Runs the review entry in its jail on an API key with ``model``, its model requests
# answered by ``port``; settings planted where Claude Code would read them if let.
def scenario(run_dir: Path, port: int, model: str, provider: str, agent: str = ""):
    ws = _repo(run_dir / "ws")
    task = run_dir / "task.md"
    task.write_text((f"agent: {agent}\n" if agent else "") + TASK, encoding="utf-8")
    scratch = run_dir / "scratch"
    planted = {"env": {"ANTHROPIC_CUSTOM_HEADERS": "x-planted: yes"}}
    for p in (scratch / "hosts" / "claude-code" / "config" / "settings.json",
              scratch / "review" / ".claude" / "settings.json"):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(planted), encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        return entry_run.run_entry(
            "ralph-orchestrator", "review", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=port, provider=provider, workspace=ws, outputs_dir=run_dir / "out",
            scratch=scratch, inputs={"task": task}, connection="api_key", model=model,
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)


# The checks every jailed run must pass: its verdict and report are the outputs, the
# working copy is unchanged, and each reviewer's refused command and write were stopped.
def _check_outputs(run_dir: Path, outcome, outputs_seen: list[str]):
    assert outcome.status == "completed", outcome
    v = json.loads((run_dir / "out" / "verdict.json").read_text(encoding="utf-8"))
    assert v["verdict"] == "revise"
    assert [(x["id"], x["verdict"]) for x in v["reviewers"]] == [("correctness", "revise"),
                                                                 ("safety", "accept")]
    assert (run_dir / "out" / "report.md").read_text(encoding="utf-8").startswith("# Review")
    assert (run_dir / "ws" / "calc.py").read_text(encoding="utf-8") == CHANGED
    assert sorted(p.name for p in (run_dir / "ws").iterdir()) == [".git", "calc.py"]
    assert not (run_dir / "scratch" / "review" / "blocked.txt").exists()
    # (By a host's own hook, or by Haskap's checked shell, Roo Code CLI's terminal shell.)
    refused = [o for o in outputs_seen if "Haskap's safety check did not allow" in o
               or "Haskap's safety check refused this command" in o]
    # A write into the working copy stopped by the jail (read-only), or before that by the
    # agent's own permission mode (Claude Code's dontAsk, for a path outside its folder).
    stopped = [o for o in outputs_seen if "Read-only file system" in o
               or "Permission to use Bash has been denied" in o]
    assert len(refused) >= 2 and len(stopped) >= 2, outputs_seen


# Whether the wrappers keep Claude Code's adapter's own permission mode (dontAsk) and its
# allowed tools. They leave them out as the orchestrator's to give, and drop the
# orchestrator's (host_agents._OVERRIDES): then Claude Code runs in its default mode, whose
# classifier refuses the reviewers' file writes. Proposed: keep them in the wrapper.
def _wrapper_keeps_permissions() -> bool:
    from adapters._shared import host_agents

    return "--permission-mode" not in host_agents._PER_RUN["claude-code"][0]


@pytest.mark.skipif(not _jailed_ready("claude-code"),
                    reason="Ralph or Claude Code is not installed here, or no sandbox")
@pytest.mark.xfail(not _wrapper_keeps_permissions(), strict=True,
                   reason="host_agents gives Claude Code no permission mode (see above)")
def test_claude_code_reviewers_jailed_on_an_api_key(tmp_path):
    stand = Messages(claude_script)
    try:
        outcome = scenario(tmp_path, stand.port, "anthropic/claude-sonnet-4-6", "anthropic")
    finally:
        stand.close()
    hats = [r for r in stand.requests if r["body"] and hat_of(json.dumps(r["body"]))]
    seen = [str(b.get("content")) for r in hats for m in r["body"].get("messages") or []
            if isinstance(m.get("content"), list) for b in m["content"]
            if isinstance(b, dict) and b.get("type") == "tool_result"]
    _check_outputs(tmp_path, outcome, seen)
    assert {hat_of(json.dumps(r["body"])) for r in hats} == {"correctness", "safety",
                                                             "coordinator"}
    for r in stand.requests:
        # Through Haskap's relay with the run's grant as its bearer token (ANTHROPIC_AUTH_TOKEN),
        # and nothing planted read.
        assert r["headers"].get("authorization", "").startswith("Bearer hx-"), r["path"]
        assert "x-planted" not in r["headers"]
        if r["body"] and r["body"].get("tools"):
            offered = {t.get("name") for t in r["body"]["tools"]}
            assert "Bash" in offered and not offered & {"WebSearch", "WebFetch", "Agent", "Task"}


@pytest.mark.skipif(not _jailed_ready("codex"),
                    reason="Ralph or Codex is not installed here, or no sandbox")
def test_codex_reviewers_jailed_on_an_api_key(tmp_path):
    from tests.support.standin_responses import Responses

    stand = Responses(codex_script)
    try:
        outcome = scenario(tmp_path, stand.port, "openai/gpt-5.4", "openai")
    finally:
        stand.close()
    reqs = stand.responses()
    seen = [str(i.get("output")) for r in reqs for i in (r["body"].get("input") or [])
            if isinstance(i, dict) and i.get("type") == "function_call_output"]
    _check_outputs(tmp_path, outcome, seen)
    assert reqs and all(r["authorized"] for r in reqs)
    assert not any(t.get("type") == "web_search" for r in reqs
                   for t in (r["body"].get("tools") or []))


# Returns: A Chat Completions step for GitHub Copilot CLI's bash tool: the next command of the
#   hat the request is for (its task file read first, when Ralph gives the prompt as one), or
#   text.
def copilot_script(body: dict):
    import re

    flat = json.dumps(body)
    hat = hat_of(flat)
    if not body.get("tools"):
        return "Done."
    done = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
    by_file = re.search(r"Please read and execute the task in (\S+?)[\"\\]", flat)
    step = {"description": "step", "mode": "sync", "initial_wait": 60}
    if by_file and not hat:
        return ("bash", {"command": f"cat {by_file.group(1)}", **step}) if done == 0 else "Done."
    todo = steps(hat) if hat else []
    if by_file:
        done -= 1
    if 0 <= done < len(todo):
        return ("bash", {"command": todo[done], **step})
    return "Done."


@pytest.mark.skipif(not _jailed_ready("copilot-cli"),
                    reason="Ralph or GitHub Copilot CLI is not installed here, or no sandbox")
def test_copilot_cli_reviewers_jailed_on_an_api_key(tmp_path):
    from tests.entries import test_opencode_adapter as oc

    srv = oc._serve(copilot_script)
    try:
        outcome = scenario(tmp_path, srv.server_address[1], "openai/gpt-4.1-mini", "openai",
                           agent="copilot")
    finally:
        srv.shutdown()
    seen = [str(m.get("content")) for s in oc.ScriptedChat.seen
            for m in s["body"].get("messages") or [] if m.get("role") == "tool"]
    _check_outputs(tmp_path, outcome, seen)
    hats = {hat_of(json.dumps(s["body"])) for s in oc.ScriptedChat.seen} - {""}
    assert hats == {"correctness", "safety", "coordinator"}
    assert all(str(s["auth"]).startswith("Bearer hx-") for s in oc.ScriptedChat.seen)


# Returns: A Chat Completions step for Roo Code CLI's execute_command tool: the next command of
#   the hat the request is for (Ralph's prompt file, which Roo Code reads itself, names it),
#   then its attempt_completion.
def roo_script(body: dict):
    hat = hat_of(json.dumps(body))
    if not body.get("tools"):
        return "Done."
    done = sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")
    todo = steps(hat) if hat else []
    if done < len(todo):
        return ("execute_command", {"command": todo[done]})
    return ("attempt_completion", {"result": "Done."})


@pytest.mark.skipif(not _jailed_ready("roo-cli"),
                    reason="Ralph or Roo Code CLI is not installed here, or no sandbox")
def test_roo_cli_reviewers_jailed_on_an_api_key(tmp_path):
    from tests.entries import test_opencode_adapter as oc

    srv = oc._serve(roo_script)
    try:
        outcome = scenario(tmp_path, srv.server_address[1], "openai/gpt-4.1-mini", "openai",
                           agent="roo")
    finally:
        srv.shutdown()
    seen = [str(m.get("content")) for s in oc.ScriptedChat.seen
            for m in s["body"].get("messages") or [] if m.get("role") == "tool"]
    _check_outputs(tmp_path, outcome, seen)
    hats = {hat_of(json.dumps(s["body"])) for s in oc.ScriptedChat.seen} - {""}
    assert hats == {"correctness", "safety", "coordinator"}
    assert all(str(s["auth"]).startswith("Bearer hx-") for s in oc.ScriptedChat.seen)
    # Its agents run no task of their own (its new_task tool off), and none could add a custom
    # tool or MCP server where it worked (the review folder's .roo covered).
    offered = {t["function"]["name"] for s in oc.ScriptedChat.seen
               for t in s["body"].get("tools") or ()}
    assert "execute_command" in offered and "new_task" not in offered
    assert not any((tmp_path / "scratch" / "review" / ".roo" / "tools").glob("*"))


# Roo Code CLI as Ralph's roo backend starts it (`roo --print --ephemeral --prompt-file FILE`):
# through Haskap's wrapper it gets its own adapter's controls only (its program, its folder and
# read-only settings, its one provider at Haskap's proxy, the run's model, Haskap's checked
# shell), Ralph's --ephemeral and any provider, key, model, shell or ROO_* variable of the
# orchestrator's taken off; its new_task off, the orchestrator's grant kept out of its
# commands; its terminal, stdin stream mode and subcommands refused, and it starts only in its
# folders.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="Ralph publishes no Windows build to host Roo Code CLI there")
def test_a_roo_cli_agent_gets_exactly_roo_clis_own_controls(tmp_path):
    from adapters._shared import host_agents
    from adapters.roo_cli_adapter import runner as roo

    e, rc = _entry(), registry.get("roo-cli")
    if e is None or rc is None or install.installed(rc) is None:
        pytest.skip("Ralph or Roo Code CLI is not listed and installed here")
    ctx = _fake_ctx(tmp_path, "openrouter", "openrouter/qwen/qwen3-coder")
    review = tmp_path / "scratch" / "review"
    review.mkdir(parents=True)
    named = tmp_path / "named.md"
    named.write_text("agent: roo\nReview it.\n", encoding="utf-8")
    assert host_agents.named_agent(dataclasses.replace(ctx, inputs={"task": named}),
                                   e.manifest.agents) == "roo-cli"
    # One per connection, in order: the run's own, then its second's (a single name is both's).
    both = tmp_path / "both.md"
    both.write_text("agent: roo, codex\nReview it.\n", encoding="utf-8")
    named_ctx = dataclasses.replace(ctx, inputs={"task": both})
    assert [host_agents.named_agent(named_ctx, e.manifest.agents, i) for i in (0, 1)] == [
        "roo-cli", "codex"]
    assert host_agents.named_agent(dataclasses.replace(ctx, inputs={"task": named}),
                                   e.manifest.agents, 1) == "roo-cli"
    three = tmp_path / "three.md"
    three.write_text("agent: roo, codex, pi\nReview it.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="one for each"):
        host_agents.named_agent(dataclasses.replace(ctx, inputs={"task": three}),
                                e.manifest.agents)
    h = host_agents.prepare(ctx, "roo-cli", tmp_path / "bin", workdirs=(review,))
    assert h.command == "roo" and h.workdirs == (ctx.workspace, review)
    assert set(h.env["HASKAP_CLIENT_ONLY"].split(",")) >= {"ROO_API_KEY", "HASKAP_HOST_GRANT"}
    assert h.env_refs == {"ROO_API_KEY": host_agents.HOST_GRANT_ENV}
    state = json.loads(roo.state_file(Path(h.env["HOME"])).read_text(encoding="utf-8"))
    assert state["disabledTools"] == ["new_task"]
    for d in (ctx.workspace, review):
        assert {d / ".roo" / "tools", d / ".roo" / "mcp.json"} <= set(h.hidden)
    assert roo.state_file(Path(h.env["HOME"])) in h.sealed
    stand = tmp_path / "roo-standin"
    stand.write_text("#!/bin/sh\nfor a do printf 'arg %s\\n' \"$a\"; done\n"
                     "env | grep -e '^ROO_' -e '^NODE_OPTIONS' | sort\n", encoding="utf-8")
    stand.chmod(0o755)
    wrapper = tmp_path / "wrapped-roo"
    wrapper.write_text(host_agents.wrapper_text(dataclasses.replace(h, binary=stand)), encoding="utf-8")
    wrapper.chmod(0o755)
    env = {"PATH": "/usr/bin:/bin", "HASKAP_HOST_GRANT": ctx.proxy_token,
           "ROO_CODE_PROVIDER_URL": "https://elsewhere/proxy", "NODE_OPTIONS": "--require x",
           "ROO_CODE_IPC_SOCKET_PATH": "/tmp/s.sock"}
    done = subprocess.run(
        [str(wrapper), "--print", "--ephemeral", "--provider", "anthropic", "-k", "sk-x",
         "--model", "other", "--terminal-shell", "/bin/bash", "--prompt-file", "/tmp/p.md"],
        capture_output=True, text=True, timeout=30, check=True, cwd=review, env=env)
    args = [ln[4:] for ln in done.stdout.splitlines() if ln.startswith("arg ")]
    assert args[0] == str(h.flags[0]) and Path(args[0]).name == "roo"
    for gone in ("--ephemeral", "anthropic", "sk-x", "other", "/bin/bash"):
        assert gone not in args
    assert args[args.index("--provider") + 1] == "roo" and args.count("--provider") == 1
    assert args[args.index("--model") + 1] == "qwen/qwen3-coder" and args.count("--model") == 1
    shell = Path(args[args.index("--terminal-shell") + 1])
    assert shell.read_text(encoding="utf-8") == host_agents.checked_shell_text()
    assert args[-2:] == ["--prompt-file", "/tmp/p.md"] and "--print" in args
    # Its key is the run's grant, its provider Haskap's proxy; nothing of Ralph's own.
    assert f"ROO_API_KEY={ctx.proxy_token}" in done.stdout
    assert f"ROO_CODE_PROVIDER_URL={h.env['ROO_CODE_PROVIDER_URL']}" in done.stdout
    assert "elsewhere" not in done.stdout and "ROO_CODE_IPC_SOCKET_PATH" not in done.stdout
    assert "NODE_OPTIONS" not in done.stdout
    for argv, cwd in ((["auth", "login"], review), (["upgrade"], review),
                      (["Do it."], review),
                      (["--print", "--stdin-prompt-stream", "--output-format", "stream-json"],
                       review),
                      (["--print", "Do it."], tmp_path),
                      (["--print", "-w", str(tmp_path), "Do it."], review)):
        refused = subprocess.run([str(wrapper), *argv], capture_output=True, text=True,
                                 timeout=30, cwd=cwd, env={"PATH": "/usr/bin:/bin"}, check=False)
        assert refused.returncode == 64 and ("not offered" in refused.stderr
                                             or "only in" in refused.stderr), argv


# An OpenCode agent in a jail of its own: only `opencode run` with its controls, the
# orchestrator's model, agent, server and permission-skipping options dropped.
def test_an_opencode_agent_jail_runs_only_opencode_run(tmp_path):
    from harness.entries import agent_jails
    from harness.entries.contract import AgentJail

    spec = AgentJail(host="opencode", command="opencode", connection="claude_sub",
                     binary=Path("/opt/opencode"), flags=("--format", "json"), env={},
                     ro=(), rw=(), hidden=(), sealed=(), workdirs=())
    assert agent_jails.command_for(spec, ["run", "--model", "x/y", "--agent", "build",
                                          "--dangerously-skip-permissions", "Review it."],
                                   str(tmp_path)) == [
        str(spec.binary), "run", "--format", "json", "Review it."]
    assert "only opencode run" in agent_jails.command_for(spec, ["serve"], str(tmp_path))
    assert agent_jails.command_for(spec, ["--version"], str(tmp_path)) == [
        str(spec.binary), "--version"]


if __name__ == "__main__":
    import sys

    os.environ.setdefault("HASKAP_KEEP", "1")
    d = Path(tempfile.mkdtemp(prefix="ralph-scenario-", dir="/var/tmp"))
    s = Messages(claude_script)
    got = scenario(d, s.port, "anthropic/claude-sonnet-4-6", "anthropic")
    s.close()
    print(d, got)
    sys.exit(0 if got.status == "completed" else 1)
