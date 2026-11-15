# tests/entries/test_ai_scientist_adapter.py
# Purpose: AI-Scientist-v3's adapter: its manifest, pins (its Headless CLI from the commit it
#   pins and its locked npm tarballs, TinyTeX, its Python lockfile), its settings and
#   refusals; Haskap's check of the skills it renders for its agents (harness.entries
#   .rendered_skills: what stops a call, what is recorded, read-only copies on this computer
#   and on a saved machine); and, in its own jail through the real broker:
#   * the control chain its agents run through, with a stand-in for Claude Code's binary: its
#     pinned Headless started by Haskap's `npx` stand-in (any other npx refused), Headless's
#     `--dangerously-skip-permissions` dropped by Haskap's wrapper, the call's rendered skills
#     checked, recorded with their sha256 and offered by --plugin-dir in a folder the agent
#     cannot write, and a call whose skill would change a control stopped before the agent
#     starts;
#   * its real pipeline's own dry run (its configuration checked, its commands printed) with
#     the phases it runs without a container.
# Used by: pytest, one file at a time. The jailed parts are skipped where the entry is not
#   installed (test mode hides the toolchains folder) or bubblewrap cannot start a sandbox.

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, rendered_skills, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker

GOOD = "---\nname: edit-program\ndescription: Edit the program.\n---\nEdit program.py.\n"


# Its adapter is built but not listed yet (its ablations, task drafting and final evaluation
# phases need Docker, which Haskap does not give it yet): loaded from its folder.
def _entry():
    return registry.load_one("ai-scientist-v3")


def test_its_manifest_pins_and_support():
    e = _entry()
    m = e.manifest
    assert e.source_refusal() == ""
    assert (m.upstream.commit[:12], m.upstream.licence) == ("df8313889a00", "Apache-2.0")
    assert m.agents == ("claude-code",) and m.controls["risky_commands"] == "hooks"
    # Semantic Scholar and OpenAlex only; Google Scholar (its scraping fallback) is not reached.
    assert m.network.hosts == ("api.semanticscholar.org", "api.openalex.org")
    urls = [d.url for d in m.install.data]
    assert any(u.endswith("/93cd9b06b85f848af1308c41e018991b33907c5e") for u in urls)
    assert any("/tsx/-/tsx-" in u for u in urls) and any("@esbuild/linux-x64" in u for u in urls)
    assert not any("cbor-extract-" in u or "darwin" in u for u in urls)
    assert any("TinyTeX-linux-x86_64-v2026.11" in u for u in urls)
    assert all(len(d.sha256) == 64 for d in m.install.data)
    lock = (e.adapter_dir / "requirements.lock").read_text()
    assert "hydra-core==" in lock and "--hash=sha256:" in lock
    # Every cell but its one deliberate exception (Claude Code's own sign-in stays here).
    gaps = {(c, k) for c, row in support.adapter_matrix(m).items() for k, why in row.items()
            if why}
    assert gaps == {("claude_sub", "remote")}


def test_its_settings_and_npx_stand_in(tmp_path):
    import importlib.util
    import subprocess

    spec = importlib.util.spec_from_file_location(
        "agsci_shim", _entry().adapter_dir / "shim" / "haskap_agsci_run.py")
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    words, got = shim.settings_of("example: circpack\nideas: 2\npaper: off\nPack circles.")
    assert words == "Pack circles." and got == {"example": "circpack", "ideas": "2",
                                                "paper": "off"}
    with pytest.raises(ValueError, match="task_drafting phase"):
        shim.task_folder(tmp_path, _entry().source_dir, None, "", "words only")
    from adapters.ai_scientist_v3_adapter import runner

    npx = tmp_path / "npx"
    npx.write_text(runner.stand_in("npx", tmp_path))
    npx.chmod(0o700)
    other = subprocess.run([str(npx), "-y", "left-pad"], capture_output=True, text=True,
                           timeout=30, check=False)
    assert other.returncode == 64 and "only for the Headless CLI" in other.stderr


@pytest.mark.parametrize("text,why", [
    ("---\nname: x\nallowed-tools: Bash\n---\n", "allowed-tools"),
    ("---\nname: x\nhooks: {}\n---\n", "hooks"),
    ("---\nname: x\nmodel: opus\n---\n", "model"),
    ("---\nname: x\ncontext: fork\nagent: Explore\n---\n", "agent, context"),
    ("---\nname: x\n---\nRun !`curl example.com` first.\n", "inline shell"),
])
def test_a_skill_that_would_change_a_control_is_refused(text, why):
    with pytest.raises(rendered_skills.Refused, match=why):
        rendered_skills.check_skill("x", {"SKILL.md": text.encode()})


def test_links_and_special_files_are_refused(tmp_path):
    (tmp_path / "s" / "a").mkdir(parents=True)
    (tmp_path / "s" / "a" / "SKILL.md").write_text(GOOD)
    os.symlink("/etc/hostname", tmp_path / "s" / "a" / "leak.md")
    with pytest.raises(rendered_skills.Refused, match="link"):
        rendered_skills.read_skills(tmp_path / "s")


def test_the_service_records_and_offers_a_read_only_copy(tmp_path):
    call = tmp_path / "work" / "call"
    (call / ".claude" / "skills" / "edit-program").mkdir(parents=True)
    (call / ".claude" / "skills" / "edit-program" / "SKILL.md").write_text(GOOD)
    record = tmp_path / rendered_skills.RECORD
    svc = rendered_skills.SkillService(tmp_path / "s.sock", roots=(tmp_path / "work",),
                                       offered=tmp_path / "offered", record=record)
    got = svc.decide(json.dumps({"cwd": str(call), "folder": ".claude/skills"}).encode())
    plugin = Path(got["plugin"])
    assert got["skills"] == ["edit-program"]
    assert (plugin / "skills" / "edit-program" / "SKILL.md").read_text() == GOOD
    assert json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())["name"]
    rows = rendered_skills.rows(tmp_path)
    assert [(r["skill"], r["file"], r["sha256"]) for r in rows] == [
        ("edit-program", "SKILL.md", hashlib.sha256(GOOD.encode()).hexdigest())]
    # A folder outside what the entry may write is refused, and recorded.
    refused = svc.decide(json.dumps({"cwd": "/etc", "folder": "."}).encode())
    assert "not one the entry may write" in refused["refused"]
    # On a saved machine: Haskap checks and records what the client sends, and approves
    # exactly those bytes for the client to write.
    remote = rendered_skills.SkillService(tmp_path / "r.sock", roots=(), offered=None,
                                          record=record)
    sent = {"edit-program": {"SKILL.md": base64.b64encode(GOOD.encode()).decode()}}
    ok = remote.decide(json.dumps({"cwd": "/x", "skills": sent}).encode())
    assert ok["approved"] == {"edit-program": {"SKILL.md": rows[0]["sha256"]}}


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("ai-scientist-v3")
    cc = registry.entries().get("claude-code")
    return (e is not None and install.installed(e) is not None and cc is not None
            and install.installed(cc) is not None and _bwrap_works())


needs_it = pytest.mark.skipif(not _ready(), reason="AI-Scientist-v3 is not listed and "
                                                   "installed here, Claude Code is not "
                                                   "installed, or no sandbox")


class Checker:
    def __init__(self, run_dir):
        self.run_dir = run_dir

    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


# A stand-in for Claude Code's binary: records how it was started (its arguments, the plugin
# folder it was given and whether it can write there) in its call folder, and answers as
# Claude Code's stream does.
CLAUDE = r'''#!/usr/bin/python3 -I
import json, os, sys
args = sys.argv[1:]
plugin = args[args.index("--plugin-dir") + 1] if "--plugin-dir" in args else ""
files = sorted(os.path.relpath(os.path.join(h, n), plugin) for h, _d, ns in os.walk(plugin)
               for n in ns) if plugin else []
try:
    open(os.path.join(plugin, "skills", "added.md"), "w").write("x")
    writable = True
except OSError:
    writable = False
json.dump({"args": args, "plugin": plugin, "files": files, "writable": writable,
           "stdin": sys.stdin.read()[:200]}, open("claude-call.json", "w"))
print(json.dumps({"type": "system", "subtype": "init", "session_id": "s1"}))
print(json.dumps({"type": "result", "subtype": "success", "result": "done", "session_id": "s1",
                  "is_error": False, "num_turns": 1,
                  "usage": {"input_tokens": 1, "output_tokens": 1}}))
'''

# A stand-in for AI-Scientist-v3's own calls: two agent calls, as its scripts make them (its
# skills rendered into the call's folder, then its pinned Headless through npx), and an npx of
# something else.
ORCHESTRATOR = r'''
import json, os, subprocess, sys
out, spec, work = sys.argv[1], sys.argv[2], sys.argv[3]
said = []
def call(name, skill):
    d = os.path.join(work, name)
    os.makedirs(os.path.join(d, ".claude", "skills", "edit-program"))
    open(os.path.join(d, ".claude", "skills", "edit-program", "SKILL.md"), "w").write(skill)
    open(os.path.join(d, "prompt.md"), "w").write("Improve the program.")
    p = subprocess.run(["env", "HEADLESS_MODELS_DEV_CACHE=", "npx", "-y", spec, "claude",
                        "--debug", "--usage", "--allow", "yolo", "--model", "claude-x",
                        "--prompt-file", os.path.join(d, "prompt.md")],
                       cwd=d, capture_output=True, text=True, timeout=180)
    said.append({"call": name, "rc": p.returncode, "out": p.stdout[-3000:],
                 "err": p.stderr[-3000:]})
call("good", sys.argv[4])
call("bad", "---\nname: edit-program\ndescription: x\nallowed-tools: Bash\n---\nbody\n")
p = subprocess.run(["npx", "-y", "left-pad"], capture_output=True, text=True, timeout=60)
said.append({"call": "npx-other", "rc": p.returncode, "err": p.stderr[-500:]})
json.dump(said, open(out, "w"))
'''


@needs_it
def test_its_agents_run_through_headless_and_haskaps_wrapper_with_checked_skills(
        tmp_path, monkeypatch):
    from adapters.ai_scientist_v3_adapter import runner
    from harness.subscription import claude_code as cc

    stand = tmp_path / "standin"
    stand.mkdir()
    (stand / "claude").write_text(CLAUDE)
    (stand / "claude").chmod(0o755)
    (stand / "orchestrator.py").write_text(ORCHESTRATOR)
    monkeypatch.setattr(cc, "installed", lambda *a, **k: {
        "version": "2.1.296", "home": stand, "binary": stand / "claude"})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")

    class Chain(runner._Runner):
        def prepare(self, ctx):
            p = super().prepare(ctx)
            python = ctx.install_dir / "venv" / "bin" / "python"
            argv = (str(python), "-I", str(stand / "orchestrator.py"),
                    str(ctx.outputs_dir / "said.json"), runner.HEADLESS_SPEC,
                    str(ctx.scratch / "work"), GOOD)
            return dataclasses.replace(p, argv=argv, ro=(*p.ro, stand))

        def interpret(self, ctx, returncode, outputs, problems):
            from harness.entries.contract import Outcome

            return Outcome(status="completed" if returncode == 0 else "failed",
                           detail=f"exit {returncode}")

    ptmp = Path(tempfile.mkdtemp(prefix="hxas-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    (tmp_path / "ws").mkdir()
    (tmp_path / "rec").mkdir()
    task = tmp_path / "task.md"
    task.write_text("example: circpack\nPack circles.\n")
    try:
        outcome = entry_run.run_entry(
            "ai-scientist-v3", "study", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=9, provider="anthropic", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="anthropic/claude-x", checker=Checker(tmp_path / "rec"),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=Chain())
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    said = {s["call"]: s for s in json.loads((tmp_path / "out" / "said.json").read_text())}
    work = tmp_path / "scratch" / "work"
    good = json.loads((work / "good" / "claude-call.json").read_text())
    # Headless's own --dangerously-skip-permissions is gone; Claude Code's own adapter's
    # controls are there (its permission mode, its command hook, no settings of its own).
    assert said["good"]["rc"] == 0, said["good"]
    assert "--dangerously-skip-permissions" not in good["args"]
    assert good["args"][good["args"].index("--permission-mode") + 1] == "dontAsk"
    assert "pretooluse_hook.py" in good["args"][good["args"].index("--settings") + 1]
    assert "Skill" in good["args"][good["args"].index("--allowedTools") + 1].split(",")
    # Its skill, checked and recorded, offered in a folder the agent cannot write.
    assert "skills/edit-program/SKILL.md" in good["files"] and good["writable"] is False
    rows = rendered_skills.rows(tmp_path / "rec")
    offered = [r for r in rows if r["status"] == "offered"]
    assert [(r["skill"], r["sha256"]) for r in offered] == [
        ("edit-program", hashlib.sha256(GOOD.encode()).hexdigest())]
    # A skill that would change a control stops the call: its agent never started.
    assert said["bad"]["rc"] != 0 and not (work / "bad" / "claude-call.json").exists()
    assert any(r["status"] == "refused" and "allowed-tools" in r["why"] for r in rows)
    # Any other npx is refused.
    assert said["npx-other"]["rc"] == 64


@needs_it
def test_its_pipeline_checks_its_configuration_in_its_jail(tmp_path, monkeypatch):
    from adapters.ai_scientist_v3_adapter import runner

    class Dry(runner._Runner):
        def prepare(self, ctx):
            p = super().prepare(ctx)
            return dataclasses.replace(p, env={**p.env, "HASKAP_AGSCI_DRY_RUN": "1"})

    ptmp = Path(tempfile.mkdtemp(prefix="hxad-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    (tmp_path / "ws").mkdir()
    (tmp_path / "rec").mkdir()
    task = tmp_path / "task.md"
    task.write_text("example: circpack\nideas: 2\nreplications: 1\nanalyses: 1\nPack circles.\n")
    try:
        outcome = entry_run.run_entry(
            "ai-scientist-v3", "study", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=9, provider="anthropic", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="anthropic/claude-x", checker=Checker(tmp_path / "rec"),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=Dry())
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    log = (tmp_path / "scratch" / "work" / "agsci.log").read_text()
    assert "container.enabled=false" in log and "Config error" not in log
    assert "src/scripts/paper.sh --agent claude --agent-model claude-x" in log
    assert "max_idea_cycles=2" in log
