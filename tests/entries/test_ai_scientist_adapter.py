# tests/entries/test_ai_scientist_adapter.py
# Purpose: AI-Scientist-v3's adapter: its manifest, pins (its Headless CLI from the commit it
#   pins and its locked npm tarballs, TinyTeX, its Python lockfile), its settings and
#   refusals; Haskap's check of the skills it renders for its agents (harness.entries
#   .rendered_skills: what stops a call, what is recorded, read-only copies on this computer
#   and on a machine); and, in its own jail through the real broker:
#   * the control chain its agents run through, with a stand-in for Claude Code's binary: its
#     pinned Headless started by Haskap's `npx` stand-in (any other npx refused), Headless's
#     `--dangerously-skip-permissions` dropped by Haskap's wrapper, the call's rendered skills
#     checked, recorded with their sha256 and offered by --plugin-dir in a folder the agent
#     cannot write, and a call whose skill would change a control stopped before the agent
#     starts;
#   * its real pipeline's own dry run (its configuration checked, its commands printed) in its
#     own container mode, on Haskap's container daemon with Haskap's agent image, its default
#     phases (task drafting and the sealed final evaluation among them).
# Used by: pytest, one file at a time. The jailed parts are skipped where the entry is not
#   installed (test mode hides the toolchains folder) or bubblewrap cannot start a sandbox.

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, rendered_skills, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.support.sources import assert_source

linux_only = pytest.mark.skipif(sys.platform == "win32", reason=(
    "AI-Scientist-v3 runs only on Linux, its agents through Haskap's POSIX wrappers and "
    "its skills through a Linux jail's socket"))

GOOD = "---\nname: edit-program\ndescription: Edit the program.\n---\nEdit program.py.\n"


# Loaded from its folder.
def _entry():
    return registry.load_one("ai-scientist-v3")


def test_its_manifest_pins_and_support():
    e = _entry()
    m = e.manifest
    assert_source(e)
    assert (m.upstream.commit[:12], m.upstream.licence) == ("df8313889a00", "Apache-2.0")
    # Its agents as upstream offers them that Haskap hosts: Claude Code, Codex and OpenCode.
    assert m.agents == ("claude-code", "codex", "opencode", "pi", "gemini-cli")
    assert m.controls["risky_commands"] == "hooks"
    # Its literature search (Google Scholar's fallback too), its agents' fetches and its image's
    # build through the public-web way out; its container mode on Haskap's container daemon.
    assert m.network.web == "public"
    assert "container-daemon" in m.sandbox.needs
    urls = [d.url for d in m.install.data]
    assert any(u.endswith("/93cd9b06b85f848af1308c41e018991b33907c5e") for u in urls)
    assert any("/tsx/-/tsx-" in u for u in urls)
    # Its platform's builds are its install.extra, not its data.
    assert not any("cbor-extract-" in u or "darwin" in u or "@esbuild/linux" in u
                   or "TinyTeX" in u or "nodejs.org" in u for u in urls)
    x64 = [d.url for d in m.install.extra["linux-x64"]]
    assert any("@esbuild/linux-x64" in u for u in x64)
    assert any("TinyTeX-linux-x86_64-v2026.11" in u for u in x64)
    assert all(len(d.sha256) == 64 for d in (*m.install.data,
                                             *m.install.extra["linux-x64"]))
    lock = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    assert "hydra-core==" in lock and "--hash=sha256:" in lock
    # Every cell: on a machine on the Claude plan its agent is OpenCode, re-hosted.
    gaps = {(c, k) for c, row in support.adapter_matrix(m).items() for k, why in row.items()
            if why}
    assert gaps == set() and not m.exceptions


# Its builds for each platform it runs on, checked against their publishers when pinned: Node
# by nodejs.org's SHASUMS256.txt, esbuild's by the sha512 Headless's lockfile gives, TinyTeX by
# the digest GitHub records for the release asset.
PLATFORM_PINS = {
    "linux-x64": {
        "node-v24.21.0-linux-x64.tar.xz":
            "fd8e59d5a511510f6a298afb548f18c7d2b1be404d8b4a27d94fbe49f56cb2d6",
        "linux-x64-0.28.1.tgz": "9ed00ab5330c94386f3273eda99a1fb0e8f37cfd6cb5270e4ad2fe3527da3546",
        "TinyTeX-linux-x86_64-v2026.11.tar.xz":
            "50e68059058db770a28bcca44d5a323cb57fc10d470017c858404aafeaac9dd7"},
    "linux-arm64": {
        "node-v24.21.0-linux-arm64.tar.xz":
            "6ad1325edbdb5649c379b75a237147a666c95d4f9ae8d340fef2d1575d289ad2",
        "linux-arm64-0.28.1.tgz":
            "2145e9e686c95ee47c1181f83f272f0ff95820e52d7736fdcd9eeb106fd6456a",
        "TinyTeX-linux-arm64-v2026.11.tar.xz":
            "a493b548ba82aafd715f297397de959bc8131c16a9be9e4b90fa6454e5d57fb1"},
}


def test_it_runs_on_linux_x64_and_arm64_with_each_ones_own_builds():
    from adapters.ai_scientist_v3_adapter import runner

    m = _entry().manifest
    assert m.platforms == ("linux-x64", "linux-arm64") == tuple(m.install.extra)
    for platform, pins in PLATFORM_PINS.items():
        node, esbuild, tex = m.install.extra[platform]
        assert {d.url.rsplit("/", 1)[-1]: d.sha256 for d in (node, esbuild, tex)} == pins
        arch = platform.split("-")[1]
        assert (node.to, node.only) == ("node", (f"node-v24.21.0-linux-{arch}/bin/node",
                                                  f"node-v24.21.0-linux-{arch}/LICENSE"))
        assert esbuild.url.startswith(f"https://registry.npmjs.org/@esbuild/linux-{arch}/")
        assert esbuild.to == f"headless/node_modules/@esbuild/linux-{arch}"
        assert (tex.to, tex.strip) == ("tex", 1) and tex.url.startswith(
            "https://github.com/rstudio/tinytex-releases/releases/download/v2026.11/")
        assert platform == "linux-x64" or all(d.size for d in (node, esbuild, tex))
    # TeX Live names its programs' folder for the platform.
    assert runner.TEX_BINS == {"linux-x64": "tex/bin/x86_64-linux",
                               "linux-arm64": "tex/bin/aarch64-linux"}
    # Its agent image takes the Node build of its own processor, by the same sha256.
    text = (_entry().adapter_dir / "container" / "Containerfile").read_text(encoding="utf-8")
    for platform, key in (("linux-x64", "X64"), ("linux-arm64", "ARM64")):
        node = m.install.extra[platform][0]
        assert f"ARG NODE_SHA256_{key}={node.sha256}" in text
    assert "linux-${node_arch}.tar.xz" in text


@linux_only
def test_its_settings_and_npx_stand_in(tmp_path):
    import importlib.util
    import subprocess

    spec = importlib.util.spec_from_file_location(
        "agsci_shim", _entry().adapter_dir / "shim" / "haskap_agsci_run.py")
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    words, got, hydra = shim.settings_of(
        "example: circpack\nideas: 2\npaper: off\nopenalex: you@example.org\n"
        "investigation.execution.workers=2\n+preset=grpo\nPack circles.")
    assert words == "Pack circles." and got == {"example": "circpack", "ideas": "2",
                                                "paper": "off", "openalex": "you@example.org"}
    # Any Hydra override of its own, except what Haskap sets for the run.
    assert hydra == ["investigation.execution.workers=2", "+preset=grpo"]
    for owned in ("agent.model=x", "container.enabled=false", "run_id=mine", "container={enabled: false}"):
        with pytest.raises(ValueError, match="set by Haskap"):
            shim.settings_of(f"{owned}\nStudy it.")
    # Words alone: a task folder holding only task.md, which its task_drafting phase drafts.
    drafted = shim.task_folder(tmp_path, _entry().source_dir, None, "", "words only")
    assert sorted(p.name for p in drafted.iterdir()) == ["task.md"]
    from adapters.ai_scientist_v3_adapter import runner

    npx = tmp_path / "npx"
    npx.write_text(runner.stand_in("npx", tmp_path), encoding="utf-8")
    npx.chmod(0o700)
    other = subprocess.run([str(npx), "-y", "left-pad"], capture_output=True, text=True,
                           timeout=30, check=False)
    assert other.returncode == 64 and "only for the Headless CLI" in other.stderr


# With an "agents:" line its investigation runs alone, on the agents named (its agent.pool), as its
# own configuration reads it.
@linux_only
def test_its_investigation_draws_from_the_agents_named(tmp_path):
    from adapters.ai_scientist_v3_adapter import runner
    from adapters.ai_scientist_v3_adapter.shim import haskap_agsci_run as shim

    offered = tuple(_entry().manifest.agents)
    assert runner.pooled_agents("ideas: 2\nagents: claude, OpenCode, claude\nStudy.", offered) == (
        "claude-code", "opencode")
    assert runner.pooled_agents("agent: codex\nStudy.\nagents: claude, pi", offered) == ()
    for line, why in (("agents: claude", "two agents or more"), ("agents: claude, cursor", "'cursor'")):
        with pytest.raises(ValueError, match=why):
            runner.pooled_agents(f"{line}\nStudy.", offered)
    source = _entry().source_dir
    task = shim.task_folder(tmp_path, source, None, "circpack", "")
    _words, settings, hydra = shim.settings_of(
        "agents: claude, pi\nideas: 3\nexecution.workers=2\nagent.reasoning_effort=high\nStudy.")
    args = shim.investigation(["claude", "pi"], task, tmp_path / "study", "claude-x", "img:1", settings,
                              hydra, False)
    assert args[0] == "investigate"
    for line in ("refs: 4", "phases: paper"):
        with pytest.raises(ValueError, match="its investigation runs alone"):
            shim.investigation(["claude", "pi"], task, tmp_path / "study", "m", "", shim.settings_of(
                line + "\nx")[1], [], False)
    with pytest.raises(ValueError, match="set by Haskap"):
        shim.settings_of("agent.pool=[claude,codex]\nStudy.")
    found = install.installed(_entry())
    if found is None:
        pytest.skip("AI-Scientist-v3 is not installed here: its own reading of it is not checked")
    said = subprocess.run(
        [str(Path(found) / "venv" / "bin" / "python"), "-B", "-c",
         ("import json, sys; from src.investigation.config_loader import load_config as load; "
          "c = load(sys.argv[1:]); print(json.dumps([c.agent.pool, c.agent.model, "
          "c.execution.max_idea_cycles, c.execution.workers, c.paths.results_dir, c.paper.enabled, "
          "c.container.image, c.execution.draft_task_if_missing]))"), *args[1:]],
        cwd=source, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, timeout=120, check=False)
    assert said.returncode == 0, said.stderr[-2000:]
    assert json.loads(said.stdout.splitlines()[-1]) == [
        ["claude", "pi"], "claude-x", 3, 2, str(tmp_path / "study/circpack/claude/haskap"), False,
        "img:1", False]


# How each phase ended comes from its own record of the run, and a paper it would not write says why
# in its own words, not with the log's last line.
def test_a_study_that_fell_short_says_which_part_and_why(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "agsci_shim_ended", _entry().adapter_dir / "shim" / "haskap_agsci_run.py")
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    run = tmp_path / "study" / "circpack" / "claude" / "haskap"
    (run / "paper").mkdir(parents=True)

    def end(name, label, status, **more):
        return json.dumps({"event": "phase_end", "fields": {
            "phase_name": name, "label": label, "status": status, **more}})
    (run / "pipeline_events.jsonl").write_text("\n".join([
        json.dumps({"event": "phase_start", "fields": {"phase_name": "investigation"}}),
        end("investigation", "Investigation", "completed", outcome="winner"), "not json",
        end("posthoc", "Post-hoc analysis", "degraded", reason="selected ablations did not succeed"),
        end("paper", "Paper", "failed", return_code=1)]) + "\n", encoding="utf-8")
    phases = {"investigation": "completed", "posthoc": "degraded", "paper": "failed"}
    assert shim.ended_phases(tmp_path / "study") == (phases, "")
    (run / "paper" / "strategy_validation_feedback.json").write_text(json.dumps(
        {"ok": False, "hard_errors": ["paper strategy failed: no ablations"]}), encoding="utf-8")
    assert shim.ended_phases(tmp_path / "study") == (phases, "paper strategy failed: no ablations")
    assert shim.ended_phases(tmp_path / "none") == ({}, "")


# Its set-up check gets a study's settings in the form its own command line takes: the phases,
# a list with commas, quoted for Hydra (its `run` quotes them itself, its `doctor` does not), and
# its report written with what it said.
def test_its_setup_check_quotes_the_list_of_phases(tmp_path):
    import subprocess

    source = tmp_path / "source"
    (source / "src" / "agsci").mkdir(parents=True)
    (source / "src" / "agsci" / "main.py").write_text(
        "import sys\nprint('\\n'.join(sys.argv[1:]))\n", encoding="utf-8")
    task = tmp_path / "doctor-task.md"
    task.write_text("Check its setup.\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HASKAP_AGSCI", "AGENTIC"))}
    p = subprocess.run(
        [sys.executable, str(_entry().adapter_dir / "shim" / "haskap_agsci_run.py"), "--doctor",
         "--source", str(source), "--out", str(tmp_path / "out"), "--work", str(tmp_path / "work"),
         "--task", str(task), "--model", "claude-x"],
        env=env, capture_output=True, text=True, check=False, timeout=60)
    assert p.returncode == 0, p.stdout + p.stderr
    said = p.stdout.splitlines()
    phases = [x for x in said if x.startswith("execution.phases=")]
    assert said[0] == "doctor" and len(phases) == 1
    assert phases[0].startswith("execution.phases='task_drafting,") and phases[0].endswith("'")
    assert "execution.phases='" in (tmp_path / "out" / "doctor.md").read_text(encoding="utf-8")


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
    (tmp_path / "s" / "a" / "SKILL.md").write_text(GOOD, encoding="utf-8")
    os.symlink("/etc/hostname", tmp_path / "s" / "a" / "leak.md")
    with pytest.raises(rendered_skills.Refused, match="link"):
        rendered_skills.read_skills(tmp_path / "s")


@linux_only
def test_the_service_records_and_offers_a_read_only_copy(tmp_path):
    call = tmp_path / "work" / "call"
    (call / ".claude" / "skills" / "edit-program").mkdir(parents=True)
    (call / ".claude" / "skills" / "edit-program" / "SKILL.md").write_text(GOOD, encoding="utf-8")
    record = tmp_path / rendered_skills.RECORD
    svc = rendered_skills.SkillService(tmp_path / "s.sock", roots=(tmp_path / "work",),
                                       offered=tmp_path / "offered", record=record)
    got = svc.decide(json.dumps({"cwd": str(call), "folder": ".claude/skills"}).encode())
    plugin = Path(got["plugin"])
    assert got["skills"] == ["edit-program"]
    assert (plugin / "skills" / "edit-program" / "SKILL.md").read_text(encoding="utf-8") == GOOD
    assert json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["name"]
    rows = rendered_skills.rows(tmp_path)
    assert [(r["skill"], r["file"], r["sha256"]) for r in rows] == [
        ("edit-program", "SKILL.md", hashlib.sha256(GOOD.encode()).hexdigest())]
    # A folder outside what the entry may write is refused, and recorded.
    refused = svc.decide(json.dumps({"cwd": "/etc", "folder": "."}).encode())
    assert "not one the entry may write" in refused["refused"]
    # On a machine: Haskap checks and records what the client sends, and approves
    # exactly those bytes for the client to write.
    remote = rendered_skills.SkillService(tmp_path / "r.sock", roots=(), offered=None,
                                          record=record)
    sent = {"edit-program": {"SKILL.md": base64.b64encode(GOOD.encode()).decode()}}
    ok = remote.decide(json.dumps({"cwd": "/x", "skills": sent}).encode())
    assert ok["approved"] == {"edit-program": {"SKILL.md": rows[0]["sha256"]}}


# A call's folder is taken by its absolute path as this platform writes one (on Windows with its
# drive, as an orchestrator's wrapper in the AppContainer gives it); a relative one, or one
# outside the roots, is refused.
def test_the_service_takes_a_calls_folder_by_this_platforms_absolute_path(tmp_path):
    call = tmp_path / "work" / "call"
    call.mkdir(parents=True)
    svc = rendered_skills.SkillService(tmp_path / "s.sock", roots=(tmp_path / "work",),
                                       offered=tmp_path / "offered", record=None)
    assert svc._inside(str(call)) == call
    for refused in ("work/call", str(tmp_path / "elsewhere")):
        with pytest.raises(rendered_skills.Refused, match="not one the entry may write"):
            svc._inside(refused)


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
    (stand / "claude").write_text(CLAUDE, encoding="utf-8")
    (stand / "claude").chmod(0o755)
    (stand / "orchestrator.py").write_text(ORCHESTRATOR, encoding="utf-8")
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
    task.write_text("example: circpack\nPack circles.\n", encoding="utf-8")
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
    said = {s["call"]: s for s in json.loads((tmp_path / "out" / "said.json").read_text(encoding="utf-8"))}
    work = tmp_path / "scratch" / "work"
    good = json.loads((work / "good" / "claude-call.json").read_text(encoding="utf-8"))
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
    from harness.entries import accounts

    # The person's Semantic Scholar key, connected, maps to S2_API_KEY in the orchestrator's
    # environment, and S2_API_KEY and OPENALEX_EMAIL are passed into its agents' containers.
    monkeypatch.setattr(accounts, "env_for",
                        lambda m: {"SEMANTIC_SCHOLAR_API_KEY": "s2-test-key"})
    seen = {}

    class Dry(runner._Runner):
        def prepare(self, ctx):
            p = super().prepare(ctx)
            seen["env"] = p.env
            seen["containers"] = json.loads(
                (ctx.scratch / "bin" / runner.CONTAINERS).read_text())
            return dataclasses.replace(p, env={**p.env, "HASKAP_AGSCI_DRY_RUN": "1"})

    ptmp = Path(tempfile.mkdtemp(prefix="hxad-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    (tmp_path / "ws").mkdir()
    (tmp_path / "rec").mkdir()
    task = tmp_path / "task.md"
    task.write_text("example: circpack\nideas: 2\nreplications: 1\nanalyses: 1\n"
                    "openalex: you@example.org\nPack circles.\n", encoding="utf-8")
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
    log = (tmp_path / "scratch" / "work" / "agsci.log").read_text(encoding="utf-8")
    assert "container.enabled=true" in log and "Config error" not in log, log[-3000:]
    assert f"--container-image {runner.image_tag()}" in log
    assert "src/scripts/paper.sh --agent claude --agent-model claude-x" in log
    assert "max_idea_cycles=2" in log
    # Its own default phases, the container-only ones too: its task drafting (here checking the
    # example's task) and the sealed final evaluation.
    assert "execution.task_only=true" in log and "-m src.final_evaluation.cli" in log
    # The Semantic Scholar key reached the orchestrator's environment (its literature search),
    # and both it and the OpenAlex email are passed into its agents' containers.
    assert seen["env"]["S2_API_KEY"] == "s2-test-key"
    assert {"S2_API_KEY", "OPENALEX_EMAIL"} <= set(seen["containers"]["pass"])



# With Codex as its agent it starts as with any other: its jail, which has no working copy in it, covers Codex's skill
# folders where Codex works.
@needs_it
@pytest.mark.skipif(install.installed(registry.get("codex")) is None, reason="Codex is not installed")
@pytest.mark.parametrize("point", ["study", "doctor"])
def test_it_starts_with_codex_as_its_agent(point, tmp_path):
    from adapters.ai_scientist_v3_adapter import runner

    plans = []

    class Dry(runner._Runner):
        def prepare(self, ctx):
            p = super().prepare(ctx)
            plans.append(p)
            return dataclasses.replace(p, env={**p.env, "HASKAP_AGSCI_DRY_RUN": "1"})

    ptmp = Path(tempfile.mkdtemp(prefix="hxac-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    # (A project with skills of its own for Codex, as a person's may be.)
    (tmp_path / "ws" / ".agents" / "skills" / "mine").mkdir(parents=True)
    (tmp_path / "rec").mkdir()
    task = tmp_path / "task.md"
    task.write_text("agent: codex\nexample: circpack\nideas: 1\nPack circles.\n", encoding="utf-8")
    try:
        outcome = entry_run.run_entry(
            "ai-scientist-v3", point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=9, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-x", checker=Checker(tmp_path / "rec"),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=Dry())
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert "is not inside what it may use" not in str(outcome), outcome
    log = (tmp_path / "scratch" / "work" / "agsci.log").read_text(encoding="utf-8")
    # (Its setup's check ends with what is missing here, as its agent image.)
    assert ("--agent codex" if point == "study" else "agent=codex") in log, log[-3000:]
    assert outcome.status == "completed" or point == "doctor", outcome
    work = tmp_path / "scratch" / "work"
    assert {work / ".agents" / "skills", work / ".codex" / "skills"} <= set(plans[0].hidden)


# Its investigation alone, started in its jail on two agents: both are ready there, and the one it
# drew for the cycle is started by its own scripts. (Without its containers here, and with nothing
# behind the run's grant, so that agent's call ends without an idea.)
@needs_it
def test_its_investigation_alone_starts_the_agent_it_drew(tmp_path):
    from adapters.ai_scientist_v3_adapter import runner

    seen = {}

    class Host(runner._Runner):
        def prepare(self, ctx):
            p = super().prepare(ctx)
            seen["bin"] = sorted(f.name for f in (ctx.scratch / "bin").iterdir())
            seen["containers"] = json.loads((ctx.scratch / "bin" / runner.CONTAINERS).read_text())
            return dataclasses.replace(p, env={k: v for k, v in p.env.items()
                                               if k != "HASKAP_AGSCI_IMAGE"})

    ptmp = Path(tempfile.mkdtemp(prefix="hxap-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    (tmp_path / "ws").mkdir()
    (tmp_path / "rec").mkdir()
    task = tmp_path / "task.md"
    task.write_text("agents: claude, pi\nexample: circpack\nideas: 1\n"
                    "execution.idea_timeout_seconds=60\nexecution.run_timeout_seconds=60\n"
                    "Pack circles.\n", encoding="utf-8")
    try:
        outcome = entry_run.run_entry(
            "ai-scientist-v3", "study", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=9, provider="anthropic", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="anthropic/claude-x", checker=Checker(tmp_path / "rec"),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=Host())
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    log = (tmp_path / "scratch" / "work" / "agsci.log").read_text(encoding="utf-8")
    assert {"claude", "pi"} <= set(seen["bin"]), seen["bin"]
    assert {"CLAUDE_CODE_BIN", "PI_CODING_AGENT_BIN"} <= set(seen["containers"]["env"])
    study = tmp_path / "out" / "study" / "circpack" / "claude" / "haskap"
    states = [json.loads(f.read_text(encoding="utf-8")) for f in study.rglob("*state*.json")]
    drew = [a for st in states if isinstance(st, dict)
            for a in (st.get("agent_cycle_assignments") or {}).values()]
    print(outcome, log[-3000:], sorted(str(f.relative_to(study)) for f in study.rglob("*"))[:60])
    assert drew and set(drew) <= {"claude", "pi"}, states
    assert outcome.status == "failed" and "investigation failed" in outcome.detail


# The agent is the one that serves the run's connection, or the one the task names, each
# started by its own wrapper with the call's skills checked by Haskap first.
def test_it_chooses_its_agent_per_connection_and_by_the_task(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from adapters._shared import host_agents
    from adapters.ai_scientist_v3_adapter import runner

    assert runner.named_agent("agent: codex\nideas: 1\nStudy it.") == "codex"
    assert runner.named_agent("ideas: 1\nagent: opencode\nStudy.") == "opencode"
    assert runner.named_agent("Study it.\nagent: codex") == ""
    e = _entry()
    ctx = SimpleNamespace(entry=e, connection="chatgpt_sub", model="chatgpt/gpt-5.5",
                          compute="local")
    assert host_agents.choose(ctx, e.manifest.agents) == "codex"
    ctx.connection, ctx.model = "claude_sub", "claude-code/claude-haiku-5-5"
    assert host_agents.choose(ctx, e.manifest.agents) == "claude-code"
    ctx.compute = "machine"
    assert host_agents.choose(ctx, e.manifest.agents) == "opencode"
    assert runner.SKILL_DIRS == {"claude-code": ".claude/skills", "codex": ".codex/skills",
                                 "opencode": ".opencode/skills", "pi": ".pi/agent/skills",
                                 "gemini-cli": ".gemini/skills"}


# Gemini CLI reads a project's skills where AI-Scientist writes them (.gemini/skills): its
# wrapper has Haskap check them, then puts Haskap's read-only copy of exactly those in their
# place, against the real service; a skill Haskap refuses stops the call.
@linux_only
def test_a_gemini_agents_skills_are_replaced_by_haskaps_checked_copy(tmp_path):
    import subprocess

    from adapters._shared import host_agents

    call = tmp_path / "work" / "call"
    (call / ".gemini" / "skills" / "edit-program").mkdir(parents=True)
    (call / ".gemini" / "skills" / "edit-program" / "SKILL.md").write_text(GOOD, encoding="utf-8")
    stand = tmp_path / "gemini-standin"
    stand.write_text("#!/bin/sh\nreadlink .gemini/skills\ncat .gemini/skills/edit-program/SKILL.md\n", encoding="utf-8")
    stand.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    h = host_agents.Hosted(host="gemini-cli", command="gemini", binary=stand, flags=(),
                           env={"LANG": "C.UTF-8"}, bin_dir=bin_dir, ro=(), rw=(),
                           rendered_skills=".gemini/skills")
    host_agents.write_wrapper(h)
    svc = rendered_skills.SkillService(tmp_path / "s.sock", roots=(tmp_path / "work",),
                                       offered=tmp_path / "offered",
                                       record=tmp_path / rendered_skills.RECORD).start()
    try:
        done = subprocess.run([str(bin_dir / "gemini"), "-p", ""], cwd=call,
                              capture_output=True, text=True, timeout=60, check=False,
                              env={"HASKAP_SKILLS_SOCKET": str(tmp_path / "s.sock"),
                                   "PATH": "/usr/bin:/bin"})
    finally:
        svc.close()
    assert done.returncode == 0, done.stderr
    target, text = done.stdout.split("\n", 1)
    assert Path(target).is_relative_to(tmp_path / "offered") and GOOD in text
    assert (call / ".gemini" / "skills").is_symlink()


# Codex and OpenCode get the same checked, read-only copy: Codex as the call's home (its
# .agents/skills), OpenCode by a configuration of the call's own naming the folder and allowing
# exactly those skills. The client runs the whole exchange against the real service.
@pytest.mark.parametrize("host,folder", [("codex", ".codex/skills"),
                                         ("opencode", ".opencode/skills")])
@linux_only
def test_codex_and_opencode_are_offered_the_checked_copy(tmp_path, host, folder):
    import subprocess

    call = tmp_path / "work" / "call"
    (call / folder / "edit-program").mkdir(parents=True)
    (call / folder / "edit-program" / "SKILL.md").write_text(GOOD, encoding="utf-8")
    svc = rendered_skills.SkillService(tmp_path / "s.sock", roots=(tmp_path / "work",),
                                       offered=tmp_path / "offered",
                                       record=tmp_path / rendered_skills.RECORD).start()
    try:
        client = (Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail"
                  / "skills_client.py")
        done = subprocess.run(["/usr/bin/python3", "-I", str(client), folder, "--for", host],
                              cwd=call, capture_output=True, text=True, timeout=60, check=False,
                              env={"HASKAP_SKILLS_SOCKET": str(tmp_path / "s.sock"),
                                   "PATH": "/usr/bin:/bin"})
    finally:
        svc.close()
    assert done.returncode == 0, done.stderr
    out = done.stdout.strip()
    if host == "codex":
        home = Path(out)
        assert (home / ".agents" / "skills" / "edit-program" / "SKILL.md").read_text(encoding="utf-8") == GOOD
        assert str(home).startswith(str(tmp_path / "offered"))
    else:
        doc = json.loads(out)
        (skills,) = doc["skills"]
        assert (Path(skills) / "edit-program" / "SKILL.md").read_text(encoding="utf-8") == GOOD
        assert doc["permissions"] == [{"action": "skill", "resource": "edit-program",
                                       "effect": "allow"}]


# The wrappers ask for the call's skills before starting the agent, and Codex's refuses a call
# folder with skills of its own where it would read them.
@linux_only
def test_the_codex_and_opencode_wrappers_check_the_calls_skills(tmp_path):
    from adapters._shared import host_agents

    for host in ("codex", "opencode"):
        h = host_agents.Hosted(host=host, command=host, binary=Path("/bin/echo"), flags=(),
                               env={"X": "1"}, bin_dir=tmp_path, ro=(), rw=(),
                               rendered_skills=f".{host}/skills",
                               workdirs=(tmp_path,) if host == "codex" else ())
        text = host_agents.wrapper_text(h)
        assert f"skills_client.py .{host}/skills --for {host}" in text
    codex = host_agents.wrapper_text(host_agents.Hosted(
        host="codex", command="codex", binary=Path("/bin/echo"), flags=(), env={"X": "1"},
        bin_dir=tmp_path, ro=(), rw=(), rendered_skills=".codex/skills", workdirs=(tmp_path,)))
    assert "[ -e .agents/skills ]" in codex and 'export HOME="$home"' in codex
    assert 'shell_environment_policy.set.HOME=\\"$real_home\\"' in codex
    # Under its work folders, not only in them, its call folders being made as it runs.
    assert f"{tmp_path}/*" in codex


# A stand-in for Claude Code's binary in an agent container: records how it was started, the
# plugin folder it was given (and whether it can write there), its grant, and whether the run's
# way out answers at the jail's port, in its call folder (the container's /workspace).
CLAUDE_IN_CONTAINER = r'''#!/usr/bin/python3 -I
import json, os, sys, urllib.request
args = sys.argv[1:]
plugin = args[args.index("--plugin-dir") + 1] if "--plugin-dir" in args else ""
files = sorted(os.path.relpath(os.path.join(h, n), plugin) for h, _d, ns in os.walk(plugin)
               for n in ns) if plugin else []
try:
    open(os.path.join(plugin, "skills", "added.md"), "w").write("x")
    writable = True
except OSError:
    writable = False
try:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    way_out = str(opener.open("http://127.0.0.1:18080/", timeout=20).status)
except urllib.error.HTTPError as exc:
    way_out = str(exc.code)
except OSError as exc:
    way_out = "unreachable: " + str(exc)
json.dump({"args": args, "plugin": plugin, "files": files, "writable": writable,
           "grant": bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")),
           "way_out": way_out, "cwd": os.getcwd()}, open("claude-call.json", "w"))
print(json.dumps({"type": "result", "subtype": "success", "result": "done", "session_id": "s1",
                  "is_error": False, "num_turns": 1,
                  "usage": {"input_tokens": 1, "output_tokens": 1}}))
'''

# Its own container_agent.sh, as its phases call it: an agent session container on the run's
# daemon (its image in the entry's image store, as an earlier run built it), then the agent in
# it, from the call folder with the skills it rendered.
CONTAINER_ORCHESTRATOR = r'''
set -euo pipefail
src="$1"; work="$2"; skill="$3"; ctx="$4"
docker image inspect "$HASKAP_AGSCI_IMAGE" >/dev/null 2>&1 || {
  echo "its image is not in the entry's image store" >&2; exit 3; }
# Its private temporary storage, as the shim makes it (haskap_agsci_run.py).
mkdir -p -m 700 "$AGENTIC_TEMP_ROOT"
call="$work/call"; home="$work/agent-home"
mkdir -p "$call/.claude/skills/edit-program" "$home"
printf '%s' "$skill" > "$call/.claude/skills/edit-program/SKILL.md"
cd "$src"
source src/scripts/lib/container_agent.sh
run_agent_prompt claude "Improve the program." claude-x "$call" 1 "$HASKAP_AGSCI_IMAGE" bridge \
  "$home" "" "" haskap-agent-s1
docker rm -f haskap-agent-s1 >/dev/null 2>&1 || true
'''


def _online() -> bool:
    import socket

    if "registry-1.docker.io" not in os.environ.get("HASKAP_NETWORK_ALLOW", ""):
        return False
    try:
        socket.create_connection(("registry-1.docker.io", 443), timeout=5).close()
        return True
    except OSError:
        return False


@needs_it
@pytest.mark.skipif(not _online(), reason="no network for its agent image's base")
def test_its_agents_run_in_its_containers_with_haskaps_controls(tmp_path, monkeypatch):
    from adapters.ai_scientist_v3_adapter import runner
    from harness.subscription import claude_code as cc

    stand = tmp_path / "standin"
    stand.mkdir()
    (stand / "claude").write_text(CLAUDE_IN_CONTAINER, encoding="utf-8")
    (stand / "claude").chmod(0o755)
    (stand / "orchestrator.sh").write_text(CONTAINER_ORCHESTRATOR, encoding="utf-8")
    # A small agent image (its Containerfile's base and what Haskap's hooks need), named as
    # the run names its own.
    ctx = stand / "image"
    ctx.mkdir()
    base = ("docker.io/library/python@sha256:"
            "44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64")
    (ctx / "Containerfile").write_text(
        f"FROM {base}\nRUN ln -sf /usr/local/bin/python3 /usr/bin/python3 && mkdir -p /workspace\n", encoding="utf-8")
    tag = "localhost/haskap/ai-scientist-v3-agent:test"
    monkeypatch.setattr(runner, "image_tag", lambda: tag)
    # Built into the entry's own image store first (the run's way out here reaches only
    # stand-ins), through a stand-in of a way out to Docker Hub.
    from harness import paths
    from harness.runtime import podman_engine, toolchains
    from tests.entries.test_podman_engine import _WayOut

    way = _WayOut(tmp_path / "pull.sock")
    eng = podman_engine.PodmanEngine(
        tmp_path / "pull", paths.data_dir() / "container-storage" / "ai-scientist-v3",
        way_out=tmp_path / "pull.sock", writable=[tmp_path], socket_dir=Path("/tmp"))
    try:
        import subprocess

        built = subprocess.run(
            [str(broker.DOCKER_SHIM), "build", "-t", tag, "-f", str(ctx / "Containerfile"),
             str(ctx)], capture_output=True, text=True, timeout=900, check=False,
            env={"PATH": "/usr/bin:/bin", "HOME": str(eng.work / "home"),
                 "DOCKER_HOST": f"unix://{eng.path}", "DOCKER_BUILDKIT": "0",
                 "HASKAP_DOCKER_CLI": str(toolchains.pinned_tool("docker_cli")),
                 "HASKAP_CONTAINER_PROXY": broker._daemon_env()["HASKAP_CONTAINER_PROXY"]})
        assert built.returncode == 0, (built.stderr[-2000:], eng.tail())
    finally:
        eng.close()
        way.close()
    monkeypatch.setattr(cc, "installed", lambda *a, **k: {
        "version": "2.1.296", "home": stand, "binary": stand / "claude"})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")

    class Chain(runner._Runner):
        def prepare(self, ctx_):
            p = super().prepare(ctx_)
            argv = ("/bin/bash", str(stand / "orchestrator.sh"), str(ctx_.entry.source_dir),
                    str(ctx_.scratch / "work"), GOOD, str(ctx))
            return dataclasses.replace(p, argv=argv, ro=(*p.ro, stand))

        def interpret(self, ctx_, returncode, outputs, problems):
            from harness.entries.contract import Outcome

            return Outcome(status="completed" if returncode == 0 else "failed",
                           detail=f"exit {returncode}")

    # A stand-in of Haskap's proxy, answering every request the run's way out carries to it.
    import http.server
    import threading

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    answering = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=answering.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxac-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    (tmp_path / "ws").mkdir()
    (tmp_path / "rec").mkdir()
    task = tmp_path / "task.md"
    task.write_text("example: circpack\nPack circles.\n", encoding="utf-8")
    try:
        outcome = entry_run.run_entry(
            "ai-scientist-v3", "study", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=answering.server_address[1], provider="anthropic",
            workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="anthropic/claude-x", checker=Checker(tmp_path / "rec"),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=Chain())
    finally:
        b.stop()
        answering.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    call = tmp_path / "scratch" / "work" / "call"
    got = json.loads((call / "claude-call.json").read_text(encoding="utf-8"))
    # Started by its pinned Headless in the container, through Haskap's wrapper there: Headless's
    # --dangerously-skip-permissions gone, Claude Code's own adapter's controls given.
    assert got["cwd"] == "/workspace"
    assert "--dangerously-skip-permissions" not in got["args"]
    assert got["args"][got["args"].index("--permission-mode") + 1] == "dontAsk"
    assert "pretooluse_hook.py" in got["args"][got["args"].index("--settings") + 1]
    # Its call's skill, sent from the container, checked and recorded, offered read-only.
    assert "skills/edit-program/SKILL.md" in got["files"] and got["writable"] is False
    rows = rendered_skills.rows(tmp_path / "rec")
    assert any(r.get("cwd") == "/workspace" and r.get("skill") == "edit-program" for r in rows)
    # The run's grant reached it, and so did the run's way out at the jail's port.
    assert got["grant"] is True
    assert got["way_out"] == "200", got["way_out"]


# Its reviewer as `agsci review` runs it: its own command, Haskap's `uv` (only its reviewer
# script, from the pinned venv with the script's own dependencies), its OpenAI client on the
# run's OPENAI_BASE_URL (here a stand-in answering with valid reviews), the review written.
@pytest.mark.skipif(registry.get("ai-scientist-v3") is None
                    or install.installed(registry.get("ai-scientist-v3")) is None,
                    reason="AI-Scientist-v3 is not installed")
def test_its_reviewer_runs_through_haskaps_uv_on_the_runs_openai_route(tmp_path):
    import http.server
    import subprocess
    import threading

    from adapters.ai_scientist_v3_adapter import runner

    e = registry.get("ai-scientist-v3")
    inst = install.installed(e)
    python = inst / "venv" / "bin" / "python"
    review = {"Summary": "A study.", "Strengths": ["clear"], "Weaknesses": ["small"],
              "Originality": 3, "Quality": 3, "Clarity": 3, "Significance": 2,
              "Questions": ["why?"], "Limitations": ["scale"], "Ethical Concerns": False,
              "Soundness": 3, "Presentation": 3, "Contribution": 2, "Overall": 6,
              "Confidence": 4, "Decision": "Accept"}
    asked = []

    class OpenAI(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append((self.path, body["model"], self.headers.get("Authorization")))
            out = json.dumps({"id": "c1", "object": "chat.completion", "created": 1,
                              "model": body["model"], "choices": [{
                                  "index": 0, "finish_reason": "stop", "message": {
                                      "role": "assistant", "content": json.dumps(review)}}],
                              "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                                        "total_tokens": 2}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), OpenAI)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    pdf = tmp_path / "paper.pdf"
    subprocess.run([str(python), "-I", "-c",
                    ("import pymupdf, sys; d = pymupdf.open(); p = d.new_page(); "
                    "p.insert_text((72, 72), 'We study circle packing. ' * 20, fontsize=8); "
                    "d.save(sys.argv[1])"), str(pdf)], check=True, capture_output=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(runner.uv_stand_in(e.source_dir, python), encoding="utf-8")
    (bin_dir / "uv").chmod(0o755)
    other = subprocess.run([str(bin_dir / "uv"), "run", "--script", "/tmp/other.py"],
                           capture_output=True, text=True, check=False)
    assert other.returncode == 64 and "only for AI-Scientist-v3's reviewer" in other.stderr
    out, work = tmp_path / "out", tmp_path / "work"
    try:
        done = subprocess.run(
            [str(python), "-m", "haskap_agsci_run", "--review", str(pdf), "--source",
             str(e.source_dir), "--out", str(out), "--work", str(work)],
            capture_output=True, text=True, timeout=600, check=False, cwd=str(tmp_path),
            env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path),
                 # (Nothing written into the pinned upstream copy.)
                 "PYTHONDONTWRITEBYTECODE": "1",
                 "PYTHONPATH": f"{e.adapter_dir / 'shim'}:{e.source_dir}",
                 "OPENAI_API_KEY": "grant-token", "NO_PROXY": "127.0.0.1",
                 "OPENAI_BASE_URL": f"http://127.0.0.1:{srv.server_address[1]}/v1"})
    finally:
        srv.shutdown()
    assert done.returncode == 0, (done.stdout[-3000:], done.stderr[-3000:])
    got = json.loads((out / "review.json").read_text(encoding="utf-8"))
    assert got.get("Decision") == "Accept" or got.get("review", {}).get("Decision") == "Accept", got
    # Its five reviews and the meta-review, each on its own model, on the run's grant.
    assert len(asked) >= 2 and {m for _p, m, _a in asked} == {"o4-mini-2025-04-16"}
    assert all(p == "/v1/chat/completions" and a == "Bearer grant-token" for p, _m, a in asked)
    assert json.loads((out / "run.json").read_text(encoding="utf-8"))["phases"] == {"review": "completed"}


# Its run inspector (the inspect entry point), in its real jail: its own backend serving its
# API and the frontend built at install from its pinned source (install.node_builds), on the
# results given, through the preview bridge, until the person stops it.
@needs_it
def test_its_run_inspector_is_served_on_the_results_given(tmp_path):
    from tests.support import preview_run

    e = registry.get("ai-scientist-v3")
    dist = install.installed(e) / "inspector" / "dist"
    assert (dist / "index.html").is_file()
    assert not (e.source_dir / "apps" / "run_inspector" / "frontend" / "dist").exists()
    results = tmp_path / "earlier"
    results.mkdir()
    with preview_run.serving("ai-scientist-v3", "inspect", tmp_path, "", 8765,
                             inputs={"results": results}) as page:
        assert page.ports == [8765], page.ports
        got = page.get(8765, "/")
        assert got.startswith(b"HTTP/1.1 200") and b"<div id=\"root\">" in got, got[:300]
    assert page.outcome.status == "stopped", page.outcome.detail
    said = json.loads((tmp_path / "out" / "inspector.json").read_text(encoding="utf-8"))
    assert said["port"] == 8765 and said["state"] == "served"


def test_its_inspector_needs_results_and_its_built_pages(tmp_path):
    from adapters.ai_scientist_v3_adapter import runner

    e = registry.get("ai-scientist-v3")
    point = next(p for p in e.manifest.entry_points if p.id == "inspect")
    assert e.manifest.sandbox.preview is True
    assert [b.source for b in e.manifest.install.node_builds] == ["apps/run_inspector/frontend"]
    from harness.entries.contract import RunContext

    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir()
    ctx = RunContext(entry=e, entry_point=point, install_dir=tmp_path / "inst",
                     workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                     scratch=tmp_path / "scratch", inputs={}, connection="api_key",
                     model="openai/gpt-4.1-mini", proxy_port=18080, proxy_token="hx-grant")
    with pytest.raises(ValueError, match="pages are not built"):
        runner.RUNNER.prepare(ctx)
    (tmp_path / "inst" / "inspector" / "dist").mkdir(parents=True)
    (tmp_path / "inst" / "inspector" / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
    with pytest.raises(ValueError, match="results you give"):
        runner.RUNNER.prepare(ctx)
    (tmp_path / "r").mkdir()
    plan = runner.RUNNER.prepare(dataclasses.replace(ctx, inputs={"results": tmp_path / "r"}))
    assert plan.argv[2] == "haskap_agsci_inspect" and "--results" in plan.argv
    assert tmp_path / "r" in plan.ro


# Its study's agent, which runs in AI-Scientist-v3's own jail, is named to the broker with the
# launch (LaunchPlan.hosted), so on Windows the jail is given what that agent's manifest
# asks of a Windows jail. Its agent is a stand-in here (host_agents.prepare's Hosted), its
# installation the files the study looks for.
def test_its_agent_in_its_jail_is_named_with_the_launch(tmp_path, monkeypatch):
    from adapters._shared import host_agents
    from adapters.ai_scientist_v3_adapter import runner
    from harness.entries.contract import RunContext

    e = registry.get("ai-scientist-v3")
    if e is None:
        pytest.skip("AI-Scientist-v3 is not listed here")

    def prepare(ctx, host, bin_dir, **kw):
        return host_agents.Hosted(host=host, command=host_agents.COMMANDS.get(host, host),
                                  binary=bin_dir / host, flags=(), env={}, bin_dir=bin_dir,
                                  ro=(), rw=())

    monkeypatch.setattr(host_agents, "prepare", prepare)
    inst = tmp_path / "inst"
    tex = runner.TEX_BINS.get(runner.platform_key(), runner.TEX_BINS["linux-x64"])
    for rel in (runner.NODE, runner.HEADLESS, runner.TSX, f"{tex}/pdflatex"):
        (inst / rel).parent.mkdir(parents=True, exist_ok=True)
        (inst / rel).write_text("", encoding="utf-8")
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir()
    task = tmp_path / "task.md"
    task.write_text("agent: opencode\nStudy it.\n", encoding="utf-8")
    point = next(x for x in e.manifest.entry_points if x.id == "study")
    ctx = RunContext(entry=e, entry_point=point, install_dir=inst, workspace=tmp_path / "ws",
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                     inputs={"task": task}, connection="api_key", model="openai/gpt-4.1-mini",
                     proxy_port=18080, proxy_token="hx-grant")
    assert runner.RUNNER.prepare(ctx).hosted == ("opencode",)
