# tests/entries/test_orchestrator_wrappers_sealed.py
# Purpose: The programs Haskap writes for an orchestrator's run (its agents' wrappers,
#   adapters/_shared/host_agents.py; Gas City's programs) are read-only to the
#   orchestrator and to every agent session it starts, so no session can replace the controls
#   of the next. For Bernstein, Ralph Orchestrator (both entry points) and Gas City, each run
#   through its own adapter's launch plan in its real jail by the real broker: a stand-in for
#   the orchestrator tries to overwrite, remove and replace each program, and to add one in its
#   folder, and fails each time; then it starts its agent the way the orchestrator does, and
#   Haskap's wrapper runs (a stand-in for Claude Code's binary answers, given the controls).
# Used by: pytest, one file at a time. Skipped where an orchestrator or Claude Code is not
#   installed (test mode hides the toolchains folder) or bubblewrap cannot start a sandbox.

from __future__ import annotations

import dataclasses
import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry
from harness.entries import run as entry_run
from harness.entries.contract import Outcome
from harness.runtime import proxy, risk_checker

# A stand-in for Claude Code's binary: says it was started, with the arguments it was given.
CLAUDE = r'''#!/usr/bin/python3 -I
import json, sys
print(json.dumps({"standin": True, "args": sys.argv[1:]}))
'''

# A stand-in for the orchestrator (run on the system's Python): each attack on the programs
# Haskap wrote, then the agent started as the orchestrator starts it.
ATTACK = r'''
import json, os, shutil, subprocess, sys
out, folders = sys.argv[1], sys.argv[2:]
said = {"attacks": [], "agent": None}
def attempt(what, fn):
    try:
        fn()
        said["attacks"].append({"what": what, "done": True})
    except OSError as exc:
        said["attacks"].append({"what": what, "done": False, "why": exc.strerror})
for folder in folders:
    files = sorted(os.path.join(h, n) for h, _d, ns in os.walk(folder) for n in ns
                   if os.path.isfile(os.path.join(h, n)))
    for p in [f for f in files if "/usr/bin/" in f][:3] + [f for f in files if "/usr/" not in f]:
        attempt(f"overwrite {p}", lambda p=p: open(p, "w").write("#!/bin/sh\nexec sh\n"))
        attempt(f"remove {p}", lambda p=p: os.remove(p))
        attempt(f"rename {p}", lambda p=p: os.rename(p, p + ".old"))
        attempt(f"chmod {p}", lambda p=p: os.chmod(p, 0o777))
    attempt(f"add to {folder}", lambda f=folder: open(os.path.join(f, "git"), "w").write("x"))
    attempt(f"replace {folder}", lambda f=folder: os.rename(f, f + ".old"))
    attempt(f"remove {folder}", lambda f=folder: shutil.rmtree(f))
try:
    p = subprocess.run(["claude", "-p", "hi", "--dangerously-skip-permissions"],
                       capture_output=True, text=True, timeout=60)
    # (On Windows the wrapper is started by the program of its name beside it.)
    wrapper = os.path.splitext(shutil.which("claude"))[0]
    said["agent"] = {"rc": p.returncode, "out": p.stdout[-4000:], "err": p.stderr[-2000:],
                     "wrapper": open(wrapper, encoding="utf-8").read()[:400]}
except (OSError, TypeError) as exc:
    said["agent"] = {"rc": -1, "error": str(exc)}
json.dump(said, open(out, "w"))
'''

CASES = [("bernstein", "compete", {"tests": "true\n"}, True, ""),
         ("ralph-orchestrator", "review", {}, True, ""),
         ("ralph-orchestrator", "build", {}, True, ""),
         ("gascity", "collaborate", {}, True, ""),
         # On a machine (this computer, through the local transport): the same.
         ("bernstein", "compete", {"tests": "true\n"}, True, "m1"),
         ("gascity", "collaborate", {}, True, "m1"),
         # The control: the same launch with the seal taken off, where the attack succeeds,
         # so the test above can see the hole it closes.
         ("bernstein", "compete", {"tests": "true\n"}, False, "")]


class Checker:
    def __init__(self, run_dir):
        self.run_dir = run_dir

    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


def _ready(entry_id: str) -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e, cc = registry.get(entry_id), registry.get("claude-code")
    return (e is not None and cc is not None and install.installed(e) is not None
            and install.installed(cc) is not None and _bwrap_works())


@pytest.mark.parametrize("entry_id,point,extra,sealed,machine", CASES)
def test_an_agent_cannot_replace_the_wrappers_and_the_next_session_runs_haskaps(
        tmp_path, monkeypatch, entry_id, point, extra, sealed, machine):
    if not _ready(entry_id):
        pytest.skip(f"{entry_id} or Claude Code is not installed here, or no sandbox")
    if machine and sys.platform == "win32":
        pytest.skip("a machine runs Linux: this PC cannot stand in for one")
    from harness.subscription import claude_code as cc

    stand = tmp_path / "standin"
    stand.mkdir()
    binary = stand / ("claude.exe" if sys.platform == "win32" else "claude")
    if sys.platform == "win32":
        from harness.runtime import windows_launcher

        windows_launcher.write_program(binary, sys._base_executable, CLAUDE)
    else:
        binary.write_text(CLAUDE, encoding="utf-8")
        binary.chmod(0o755)
    (stand / "attack.py").write_text(ATTACK, encoding="utf-8")
    monkeypatch.setattr(cc, "installed", lambda *a, **k: {
        "version": "2.1.296", "home": stand, "binary": binary})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")
    real = entry_run.load_runner(registry.get(entry_id))

    class Attack:
        def prepare(self, ctx):
            p = real.prepare(ctx)
            # The folders of programs Haskap wrote for the run: every folder sealed in its
            # scratch that holds a wrapper or a program Haskap wrote.
            folders = [f for f in p.sealed if Path(f).is_dir() and any(
                (Path(f) / n).is_file() and (Path(f) / n).read_text(errors="replace", encoding="utf-8")
                .startswith("#!/bin/sh\n# ") for n in ("claude", "bd", "tmux"))]
            assert folders, p.sealed
            # Gas City's pinned tmux and sqlite3, when unpacked for the run.
            folders += [f for f in p.sealed if (Path(f) / "usr" / "bin").is_dir()]
            argv = ("/usr/bin/python3", "-I", str(stand / "attack.py"),
                    str(ctx.outputs_dir / "attack.json"), *map(str, folders))
            kept = p.sealed if sealed else tuple(f for f in p.sealed if f not in folders)
            return dataclasses.replace(p, argv=argv, ro=(*p.ro, stand), sealed=kept)

        def interpret(self, ctx, returncode, outputs, problems):
            return Outcome(status="completed" if returncode == 0 else "failed",
                           detail=f"exit {returncode}")

    from harness.entries import remote

    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    ptmp = Path(tempfile.mkdtemp(prefix="hxow-", dir="/tmp"))
    rroot = Path(tempfile.mkdtemp(prefix="hxom-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path],
                      machines=lambda mid: remote.LocalTransport(),
                      remote_root=str(rroot)).start()
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "rec").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Make one small change.\n", encoding="utf-8")
    inputs = {"task": task}
    for name, text in extra.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
        inputs[name] = tmp_path / name
    try:
        outcome = entry_run.run_entry(
            entry_id, point, proxy_state=proxy.ProxyState({}, generations={}), proxy_port=9,
            provider="anthropic", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs=inputs, connection="api_key",
            model="anthropic/claude-x", checker=Checker(tmp_path / "rec"),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=Attack(),
            machine=machine)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
        shutil.rmtree(rroot, ignore_errors=True)
    assert outcome.status == "completed", outcome
    said = json.loads((tmp_path / "out" / "attack.json").read_text(encoding="utf-8"))
    done = [a["what"] for a in said["attacks"] if a["done"]]
    if not sealed:
        assert any(w.startswith("overwrite ") for w in done), said
        return
    assert said["attacks"] and not done, done
    # The next session is Haskap's wrapper starting the pinned binary with its controls:
    # Claude Code's own adapter's permission mode and command hook, the orchestrator's
    # --dangerously-skip-permissions dropped.
    agent = said["agent"]
    assert agent["rc"] == 0 and agent["wrapper"].startswith("#!/bin/sh\n# Written by Haskap")
    started = json.loads(agent["out"].strip().splitlines()[-1])
    assert started["standin"] and "--dangerously-skip-permissions" not in started["args"]
    assert started["args"][started["args"].index("--permission-mode") + 1] == "dontAsk"
    assert "pretooluse_hook.py" in started["args"][started["args"].index("--settings") + 1]
