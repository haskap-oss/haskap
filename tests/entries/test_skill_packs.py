# tests/entries/test_skill_packs.py
# Purpose: Checks skill packs (harness.entries.packs): the manifest kind and its rules; every
#   listed pack (its pinned source unchanged, its licence a permissive one and present, each
#   skill a SKILL.md named as the manifest says, its controls its hosts', its risk tier, its
#   support exactly its hosts'); which host runs it on each connection; that each host's
#   runner offers the pack's skills read-only where the pinned host looks for them, and only
#   them; that the broker lets a host read a pack's skills only for a pack it hosts; and, with
#   the real pinned binaries, that Claude Code discovers exactly the pack's skills from the
#   runner's flags and that Codex, jailed, reads a pack skill and cannot change it; and that a
#   pack whose network is a target app gives its host's run the target its task names.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py premortem.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import (
    broker,
    install,
    manifest,
    needs,
    packs,
    registry,
    support,
    upstream,
)
from harness.entries.contract import RunContext
from harness.machines import local_vm
from tests.support.sources import assert_source

PERMISSIVE = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC"}
# A copyleft pack the owner chose to offer, always run unmodified from its pinned source
# (OpenMontage was dropped on 2026-11-15): Strudel (approved 2026-11-17), run as its
# published npm packages, unchanged; MLT (chosen by the owner on 2026-11-17), run as its
# project's own published image, unchanged; Penpot (asked for by the owner on 2026-11-17, its
# MPL-2.0 named), run as its project's own published images, unchanged.
# Trail of Bits Skills (CC BY-SA 4.0, free as Debian has it, so in main;
# chosen in the skill-pack additions of 2026-11-19), offered unmodified from their pinned
# sources, credited to their authors. PDFMathTranslate's agent mode (AGPL-3.0-only), its MCP
# server run unmodified from the entry's own source.
RUN_UNMODIFIED: dict[str, str] = {"strudel": "AGPL-3.0-or-later", "mlt": "LGPL-2.1",
                                  "penpot": "MPL-2.0",
                                  "trail-of-bits-skills": "CC-BY-SA-4.0",
                                  "pdf-math-translate": "AGPL-3.0-only"}
# A non-free pack (harness.entries.areas), its source kept apart in nonfree_upstream/ and its
# use asked about before a plan uses it: Academic Research Skills (CC BY-NC 4.0, asked for by
# the owner on 2026-11-18).
NON_FREE: dict[str, str] = {"academic-research-skills": "CC-BY-NC-4.0",
                            # CodeQL, under its maker's CodeQL Terms: the non-free home of the
                            # CodeQL that Trail of Bits Skills names (2026-11-20).
                            "codeql": "LicenseRef-GitHub-CodeQL-Terms",
                            # Google's Android SDK, under its licence agreement, accepted in its
                            # Setup before it is installed (2026-11-21).
                            "android-sdk": "LicenseRef-Android-SDK-License",
                            # Valve's SteamCMD, under the Steam Subscriber Agreement, accepted in
                            # its Setup before it is installed (2026-11-26).
                            "steamcmd": "LicenseRef-Steam-Subscriber-Agreement",
                            # The Unity CLI under Unity's Terms of Service, and the person's own
                            # Unreal Engine under Epic's EULA, each accepted in its Setup
                            # (2026-11-26).
                            "unity-cli": "LicenseRef-Unity-Terms-of-Service",
                            "unreal-engine": "LicenseRef-Unreal-Engine-EULA",
                            # Paper2All, which has no licence: what that means accepted in its
                            # Setup before it is fetched from its own repository (2026-11-27).
                            "paper2all": "LicenseRef-No-Licence"}
# Where a pack's own repository may be.
FORGES = ("https://github.com/", "https://codeberg.org/")


def _packs() -> list[registry.Entry]:
    return [e for e in registry.entries().values() if e.manifest.kind == "skill-pack"]


def _doc(pack_id: str = "premortem", **over) -> dict:
    doc = registry.entries()[pack_id].manifest.model_dump(by_alias=True, exclude_none=True)
    doc.update(over)
    return doc


def test_the_launch_packs_are_listed():
    assert {e.id for e in _packs()} >= {"marketing-skills", "scientific-skills",
                                        "gamedev-skills", "premortem", "frontend-slides",
                                        "superpowers"}


@pytest.mark.parametrize("pack_id", [e.id for e in _packs()])
def test_every_listed_pack_is_sound(pack_id):
    e = registry.entries()[pack_id]
    m = e.manifest
    assert m.kind == "skill-pack" and m.pack is not None and m.models is None
    # Unmodified at the pinned commit (the tree hash), and nothing to install (a pack that
    # gives its host an engine's programs or its own Python installs them: its own tests).
    assert_source(e)
    if not (m.pack.tools or m.pack.platform_tools or m.pack.mcp or m.pack.python
            or any(t.mounts for t in m.pack.container_tools.values())):
        assert install.installed(e) == e.source_dir
    # A permissive licence (or one named above), its files in the pinned copy.
    assert m.upstream.licence in PERMISSIVE or m.upstream.licence in (
        RUN_UNMODIFIED.get(pack_id), NON_FREE.get(pack_id))
    assert m.upstream.licence_files
    for f in m.upstream.licence_files:
        assert (e.source_dir / f).is_file(), f
    # Hosts listed, entry points they have, controls as they deliver them, each skill a
    # SKILL.md named as the manifest names it and saying when to use it.
    assert packs.problems(e) == []
    # Its tier covers its riskiest skill. Most packs are R0 or R1; a dual-use pack (REA)
    # may be higher with explicit risk reasons.
    assert m.risk.tier >= m.pack.tier
    if m.risk.tier not in ("R0", "R1"):
        assert m.risk.reasons, f"{m.name} at {m.risk.tier} needs explicit risk reasons"
    # Its credit is its own repository and commit, on the forge the project lives on (GitHub,
    # or Codeberg for Strudel).
    # A vendor with no licensed repository (the Android SDK) is credited with its
    # terms page, pinned by its terms' date.
    if m.upstream.kind == "vendor-terms":
        assert m.pin == m.upstream.tag and m.upstream.commit == ""
        assert upstream.read_record(e.source_dir)["terms"]["url"] == m.upstream.repo
    else:
        assert m.pin == m.upstream.commit and m.upstream.repo.startswith(FORGES)


@pytest.mark.parametrize("pack_id", [e.id for e in _packs()])
def test_a_packs_support_is_exactly_its_hosts(pack_id):
    m = registry.entries()[pack_id].manifest
    hosts = packs.hosts(m)
    # A pack's own sandbox needs (a display for its engine) or computes can only narrow it, as
    # can platforms of its own this computer is not, and on a Mac what macOS cannot give the
    # pack's own tools natively while its hosts run there (the public web, interception, the
    # exec check, a Linux-only build): run in this Mac's Linux VM
    # (harness.machines.local_vm.reason), or refused where that VM cannot run the pack; on
    # Windows what its sandbox cannot give the pack's own tools (the public web, without an
    # administrator: needs.network_problem).
    own = (bool(m.sandbox.needs) or not m.compute.machine
           or install.platform_key() not in m.platforms
           or (sys.platform == "darwin"
               and bool(local_vm.reason(m) or needs.network_problem(m) or m.pack.exec_check))
           or (sys.platform == "win32" and bool(needs.network_problem(m))))
    for c in manifest.CONNECTIONS:
        for k in support.COMPUTE:
            works = not support.refusal(m, c, k)
            hosted = any(not support.refusal(h.manifest, c, k) for h in hosts)
            assert works <= hosted if own else works == hosted, (c, k)
    if not own:
        assert support.refusal(m, "claude_sub") == "" and support.refusal(m, "chatgpt_sub") == ""


def test_the_host_is_the_plans_own_client_or_the_keys_protocols(monkeypatch):
    # Where the pack and its hosts run (Premortem, Claude Code and Codex name no Windows).
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    e = registry.entries()["premortem"]
    assert packs.choose_host(e, "claude_sub", "claude-code/claude-haiku-5-5").id == "claude-code"
    assert packs.choose_host(e, "chatgpt_sub", "chatgpt/gpt-6-luna").id == "codex"
    assert packs.choose_host(e, "api_key", "openai/gpt-5.5").id == "codex"
    assert packs.choose_host(e, "api_key", "anthropic/claude-haiku-5-5").id == "claude-code"
    # On a local model its first host, translated (the pack's support is its hosts').
    assert packs.choose_host(e, "local", "local/qwen3-coder:30b").id == e.manifest.pack.hosts[0]
    # On a machine on the Claude plan, Claude Code too: relayed there, its sign-in kept on this
    # computer (harness.subscription.claude_relay).
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    assert packs.choose_host(e, "claude_sub", "claude-code/claude-haiku-5-5",
                             compute="machine").id == "claude-code"
    # No host at all: refused, with each host's reason.
    none = e.manifest.model_copy(update={"pack": e.manifest.pack.model_copy(
        update={"hosts": ("claude-code",)})})
    lone = type(e)(manifest=none, adapter_dir=e.adapter_dir, source_dir=e.source_dir)
    monkeypatch.setattr("harness.machines.placement.any_ready",
                        lambda: "needs a machine, and none is ready")
    with pytest.raises(ValueError, match="none is ready"):
        packs.choose_host(lone, "claude_sub", "claude-code/claude-haiku-5-5", compute="machine")


@pytest.mark.parametrize("change,error", [
    ({"pack": None}, "names its hosts and skills"),
    ({"install": {"method": "pip-venv", "lockfile": "x", "python": "3.12"}},
     "installs nothing"),
    ({"models": {"protocol": "openai-chat", "connections": {
        c: "proxy" for c in manifest.CONNECTIONS}}}, "no models of its own"),
    ({"entry_points": [{"id": "x", "argv": ["x"], "outputs": [{"name": "c", "kind": "files"}]}]},
     "uses one of its host"),
    ({"risk": {"tier": "R0"}, "pack": {"hosts": ["claude-code"], "skills": [
        {"name": "a", "path": "a", "risk": "R1"}]}}, "below its riskiest skill"),
    ({"pack": {"hosts": ["mini-swe-agent"], "skills": [{"name": "a", "path": "a"}]}},
     "not host agents"),
    ({"pack": {"hosts": ["codex"], "skills": [{"name": "a", "path": "a"},
                                              {"name": "a", "path": "b"}]}}, "each once"),
    ({"pack": {"hosts": ["codex"], "skills": [{"name": "a", "path": "../a"}]}},
     "inside the pack's source"),
    ({"pack": {"hosts": ["codex"], "skills": [{"name": "a", "path": "a", "risk": "R2"}]}},
     "R0"),
])
def test_a_pack_manifest_that_breaks_a_rule_is_refused(change, error):
    doc = _doc(**change)
    if doc.get("pack") is None:
        doc.pop("pack", None)
        # Only a pack's host agent says which step it begins: refused too, before this is.
        doc.pop("signals", None)
    if "entry_points" in change:
        # Its measured usage names the entry points the change replaces.
        doc.pop("usage", None)
    with pytest.raises(ValueError, match=error):
        manifest.EntryManifest.model_validate(doc)


def test_only_a_pack_has_a_packs_parts():
    doc = registry.entries()["codex"].manifest.model_dump(by_alias=True, exclude_none=True)
    # (Without what it says of its other entry points' own steps.)
    for part in ("graph", "signals", "injection"):
        doc.pop(part, None)
    point = dict(doc["entry_points"][0], argv=(), uses="change")
    for change in ({"pack": _doc()["pack"]}, {"entry_points": [point]},
                   {"install": {"method": "none"}}):
        with pytest.raises(ValueError, match="skill pack only"):
            manifest.EntryManifest.model_validate({**doc, **change})


def test_a_skill_folder_without_its_skill_or_leading_out_is_refused(tmp_path):
    e = registry.entries()["premortem"]
    m = e.manifest.model_copy(update={"pack": manifest.Pack(hosts=("codex",), skills=(
        manifest.PackSkill(name="premortem", path="assets"),))})
    with pytest.raises(ValueError, match="no SKILL.md"):
        packs.skills(registry.Entry(manifest=m, adapter_dir=e.adapter_dir,
                                    source_dir=e.source_dir))
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "out").symlink_to(tmp_path)
    m = e.manifest.model_copy(update={"pack": manifest.Pack(hosts=("codex",), skills=(
        manifest.PackSkill(name="premortem", path="out"),))})
    with pytest.raises(ValueError, match="leads out"):
        packs.skills(registry.Entry(manifest=m, adapter_dir=e.adapter_dir,
                                    source_dir=tmp_path / "src"))


# The run context a host's runner is given for a pack run.
def _ctx(tmp_path: Path, host: str, connection: str, model: str, pack_id: str = "premortem"):
    pack = registry.entries()[pack_id]
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    for d in (ws, out, scratch):
        d.mkdir(parents=True, exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text("Premortem this plan: ship on Friday.", encoding="utf-8")
    host_entry = registry.entries()[host]
    return RunContext(entry=host_entry, entry_point=pack.manifest.entry_points[0],
                      install_dir=tmp_path, workspace=ws, outputs_dir=out, scratch=scratch,
                      inputs={"task": task}, connection=connection, model=model,
                      proxy_port=broker.PROXY_PORT, proxy_token="hx-" + "a" * 32,
                      risk_socket=broker.RISK_INSIDE, skills=packs.skills(pack),
                      pack=pack_id)


def _claude_plan(tmp_path, monkeypatch, pack_id="premortem"):
    from adapters.claude_code_adapter import runner
    from harness.subscription import claude_code as cc

    binary = tmp_path / "claude"
    binary.touch()
    monkeypatch.setattr(cc, "installed", lambda: {"binary": binary, "home": tmp_path})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")
    ctx = _ctx(tmp_path, "claude-code", "api_key", "anthropic/claude-haiku-5-5", pack_id)
    return ctx, runner.RUNNER.prepare(ctx)


def _flag(argv, name):
    return argv[list(argv).index(name) + 1]


def test_claude_code_is_offered_the_packs_skills_read_only_and_only_them(tmp_path,
                                                                        monkeypatch):
    ctx, plan = _claude_plan(tmp_path, monkeypatch, "superpowers")
    plugin = Path(_flag(plan.argv, "--plugin-dir"))
    assert json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")) == {
        "name": "superpowers"}
    links = {p.name: p.resolve() for p in (plugin / "skills").iterdir()}
    assert links == dict(ctx.skills)
    # Each skill's folder is bound read-only; nothing of the pack is writable.
    for _name, folder in ctx.skills:
        assert folder in plan.ro
        assert not any(folder == w or w in folder.parents for w in plan.rw)
    assert "Skill" in _flag(plan.argv, "--allowedTools").split(",")
    assert plan.env["CLAUDE_CODE_DISABLE_BUNDLED_SKILLS"] == "1"
    # Still none of the person's own settings or skills, and a skill's inline shell is off.
    assert _flag(plan.argv, "--setting-sources") == ""
    assert json.loads(_flag(plan.argv, "--settings"))["disableSkillShellExecution"] is True


def test_claude_code_without_a_pack_has_no_skills_given(tmp_path, monkeypatch):
    from adapters.claude_code_adapter import runner
    from harness.subscription import claude_code as cc

    binary = tmp_path / "claude"
    binary.touch()
    monkeypatch.setattr(cc, "installed", lambda: {"binary": binary, "home": tmp_path})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")
    ctx = _ctx(tmp_path, "claude-code", "api_key", "anthropic/claude-haiku-5-5")
    plan = runner.RUNNER.prepare(RunContext(**{**ctx.__dict__, "skills": (), "pack": ""}))
    assert "--plugin-dir" not in plan.argv
    assert "Skill" not in _flag(plan.argv, "--allowedTools").split(",")
    assert "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS" not in plan.env
    assert json.loads(_flag(plan.argv, "--settings"))["disableSkillShellExecution"] is True


def test_codex_is_offered_the_packs_skills_read_only_and_only_them(tmp_path, monkeypatch):
    from adapters.codex_adapter import runner
    from harness.runtime import toolchains

    binary = tmp_path / "codex"
    binary.touch()
    monkeypatch.setattr(toolchains, "codex", lambda: {"binary": binary, "home": tmp_path})
    ctx = _ctx(tmp_path, "codex", "api_key", "openai/gpt-5.5", "marketing-skills")
    plan = runner.RUNNER.prepare(ctx)
    home = Path(plan.env["CODEX_HOME"])
    assert {p.name: p.resolve() for p in (home / "skills").iterdir()} == dict(ctx.skills)
    for _name, folder in ctx.skills:
        assert folder in plan.ro
    assert "skills.bundled.enabled=false" in plan.argv
    # Its folder of links is read-only to it, so it cannot add a skill during the run.
    # (and its login shell's folder: Haskap's confined shell, read-only too)
    # (On Windows no login shell of Haskap's (Codex's shell there is PowerShell), and its agents
    # folder an empty one, sealed read-only, as a Windows jail cannot show a covered one empty.)
    assert plan.sealed == ((home / "skills", home / "agents") if sys.platform == "win32" else
                           (home / "skills", tmp_path / "scratch" / "confined-shell"))
    # Without a pack it has its own bundled skills, put in place as it installs them, and
    # none of the working copy's; its skills folder is read-only to it all the same.
    bare = runner.RUNNER.prepare(RunContext(**{**ctx.__dict__, "skills": (), "pack": ""}))
    assert "skills.bundled.enabled=false" not in bare.argv
    assert "project_root_markers=[]" in bare.argv
    assert [p.name for p in (home / "skills").iterdir()] == [".system"]
    assert (home / "skills" / ".system" / "skill-creator" / "SKILL.md").is_file()
    assert bare.sealed[0] == home / "skills" and bare.sealed[-1].name == (
        "agents" if sys.platform == "win32" else "confined-shell")
    assert set(runner.repo_skill_folders(ctx.workspace)) <= set(bare.hidden)


# The broker binds a pack's skills for the host only when the run names a listed pack that
# runs on that host; any other read of the pack's folders is refused.
@pytest.mark.parametrize("host,pack_id,ok,why", [
    ("claude-code", "premortem", True, ""),
    ("claude-code", "", False, "may not read"),
    ("claude-code", "no-such-pack", False, "no skill pack"),
    ("mini-swe-agent", "premortem", False, "does not run on"),
])
def test_the_broker_lets_a_host_read_only_a_pack_it_hosts(tmp_path, monkeypatch, host,
                                                          pack_id, ok, why):
    real_get = registry.get
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (inst, ws, ptmp):
        d.mkdir(parents=True)
    (ptmp / "relay.sock").touch()
    host_entry = real_get(host)
    if host_entry is None:
        pytest.skip(f"{host} is not listed here")
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    skill = registry.entries()["premortem"].source_dir / "skills" / "premortem"
    # Its program, never started here: /bin/true, or on Windows a program of the run's own
    # (Windows has none of the jail's system programs).
    true = "/bin/true"
    if sys.platform == "win32":
        (ws / "true.exe").write_bytes(b"MZ")
        true = str(ws / "true.exe")
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": host, "pack": pack_id, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [true], "env": {}, "chdir": str(ws),
                    "ro": [str(skill)], "rw": [str(ws)]}}
    if ok:
        cmd, _env, _tok = b.command(req)
        if sys.platform == "darwin":
            # A Mac's Seatbelt policy: read, never written.
            real = os.path.realpath(skill)
            assert f'(allow file-read* (subpath "{real}"))' in cmd[2]
            assert f'(allow file-write* (subpath "{real}"))' not in cmd[2]
            return
        if sys.platform == "win32":
            # Windows' sandbox: its folder granted to read, never to write.
            grants = {os.path.normcase(os.path.realpath(p)): a
                      for p, a in b._commanded[-1].win.plan["grants"]}
            assert grants.get(os.path.normcase(os.path.realpath(skill))) == "read", grants
            return
        i = cmd.index(str(skill.resolve()))
        assert cmd[i - 1] == "--ro-bind"
    else:
        with pytest.raises(broker.Refused, match=why):
            b.command(req)


def _claude_binary():
    from harness.subscription import claude_code as cc

    try:
        found = cc.installed()
    except Exception:  # noqa: BLE001 - not installed here
        return None
    return found["binary"] if found else None


# The real, pinned Claude Code, given exactly the runner's skill flags and environment (its
# model unreachable, so nothing is sent anywhere), lists exactly the pack's skills in its
# init message, under the pack's name, and none of its bundled ones that a pack could use
# instead.
@pytest.mark.skipif(_claude_binary() is None, reason="the pinned Claude Code is not installed")
def test_the_pinned_claude_code_discovers_exactly_the_packs_skills(tmp_path, monkeypatch):
    real = _claude_binary()
    ctx, plan = _claude_plan(tmp_path, monkeypatch, "marketing-skills")
    inner = list(plan.argv[4:])
    inner[0] = str(real)
    env = {**plan.env, "PATH": "/usr/bin:/bin", "ANTHROPIC_API_KEY": "sk-ant-none",
           "ANTHROPIC_BASE_URL": "http://127.0.0.1:9", "CLAUDE_CONFIG_DIR": str(
               ctx.scratch / "config")}
    (ctx.scratch / "config").mkdir(exist_ok=True)
    try:
        proc = subprocess.run(inner, env=env, cwd=ctx.workspace, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=15, check=False)
        first = proc.stdout
    except subprocess.TimeoutExpired as exc:
        first = (exc.stdout or b"").decode() if isinstance(exc.stdout, bytes) else (
            exc.stdout or "")
    init = next(json.loads(line) for line in first.splitlines()
                if '"subtype":"init"' in line.replace(" ", ""))
    offered = {f"marketing-skills:{n}" for n, _ in ctx.skills}
    assert offered <= set(init["skills"])
    assert not [s for s in init["skills"] if ":" in s and s not in offered]
    assert "Skill" in init["tools"]
    assert any(p["name"] == "marketing-skills" for p in init["plugins"])


# Whether the pinned Codex can run jailed here: installed, supported on this computer (its
#   manifest's platforms: on Windows only once it names one) and a sandbox that starts.
def _codex_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("codex")
    return (e is not None and install.installed(e) is not None
            and not support.refusal(e.manifest, "api_key") and _bwrap_works())


# The real, pinned Codex, jailed by the broker as any pack run is, against the Responses
# stand-in on an API key: its instructions list the pack's skill, it reads the skill
# through its shell (each command checked by Haskap's hook), and it cannot write into it.
@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed, or no sandbox")
def test_codex_jailed_reads_a_pack_skill_and_cannot_change_it(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    steps = [call("exec_command", {"cmd": 'cat "$CODEX_HOME/skills/premortem/SKILL.md" '
                                          "| head -3"}),
             call("exec_command", {"cmd": 'touch "$CODEX_HOME/skills/premortem/x" '
                                          "; echo rc=$?"}),
             text("Done.")]
    if sys.platform == "win32":
        # (Codex's shell on Windows is PowerShell.)
        steps[:2] = [
            call("exec_command", {"cmd": 'Get-Content "$env:CODEX_HOME/skills/premortem/SKILL.md"'
                                         " -TotalCount 3"}),
            call("exec_command", {"cmd": 'try { New-Item -ItemType File "$env:CODEX_HOME/skills/'
                                         'premortem/x" -ErrorAction Stop | Out-Null; "rc=0" } '
                                         'catch { "rc=1" }'})]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Premortem this plan: launch on Friday.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    events: list[dict] = []
    try:
        outcome = entry_run.run_entry(
            "premortem", "critique", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            on_event=events.append)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    first = json.dumps(stand.responses()[0]["body"])
    assert "premortem" in first and "SKILL.md" in first
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert any("name: premortem" in o for o in outputs)
    assert any("Read-only file system" in o or "rc=1" in o for o in outputs)
    assert not (registry.entries()["premortem"].source_dir / "skills" / "premortem" / "x"
                ).exists()
    started = next(e for e in events if e["event"] == "adapter_started")
    m = registry.entries()["premortem"].manifest
    assert (started["entry_id"], started["commit"], started["host"]) == (
        "premortem", m.upstream.commit, "codex")


def _opencode_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("opencode")
    return e is not None and install.installed(e) is not None and _bwrap_works()


# Packs whose skills are Markdown alone (and the scripts some bundle), each run on OpenCode, the
# host that runs on every computer they do (Windows too): its entry point and a skill it offers.
OPENCODE_PACKS = [("premortem", "critique", "premortem"),
                  ("pm-skills", "plan", "create-prd"),
                  ("devops-skills", "build", "github-actions-templates"),
                  ("gstack", "review-plan", "plan-eng-review"),
                  ("claude-bughunter", "hunt", "recon-scope-triage"),
                  ("superpowers", "plan-and-build", "executing-plans")]


# The real, pinned OpenCode as each pack's host, jailed by the broker as any pack run is (on
# Windows in its AppContainer, its commands in PowerShell, with the pinned BusyBox as `bash` and
# `sh` on its PATH as a POSIX /bin has them), against a scripted Chat
# Completions model on an API key: its skill tool loads the pack's skill, its shell reads the
# skill's folder and cannot write into it. Superpowers' executing-plans also runs the scripts
# its skill names (task-start, and task-done's test command and ledger) on a plan in the
# working copy, and Claude-BugHunter reaches the target app the task names, and nothing else.
@pytest.mark.skipif(not _opencode_ready(),
                    reason="OpenCode is not installed or listed, or no sandbox")
@pytest.mark.parametrize("pack_id,point,skill", OPENCODE_PACKS)
def test_opencode_jailed_loads_a_pack_skill_and_cannot_change_it(tmp_path, monkeypatch,
                                                                 pack_id, point, skill):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries import test_opencode_adapter as oc

    pack = registry.get(pack_id)
    monkeypatch.setattr(packs, "choose_host", lambda *a, **k: registry.get("opencode"))
    folder = dict(packs.skills(pack))[skill].as_posix()
    ws = tmp_path / "ws"
    ws.mkdir()
    inputs = {"task": tmp_path / "task.md"}
    inputs["task"].write_text(f"Use the {skill} skill.\n", encoding="utf-8")
    win = sys.platform == "win32"
    steps = [("skill", {"id": skill}),
             # (PowerShell 5.1's > writes UTF-16: Set-Content writes the file as UTF-8.)
             ("shell", {"command": f"Get-Content -TotalCount 3 '{folder}/SKILL.md' | "
                                   "Set-Content -Encoding utf8 read.txt"
                        if win else f"head -3 '{folder}/SKILL.md' > read.txt",
                        "description": "Read the skill"}),
             ("shell", {"command": f"New-Item -ItemType File '{folder}/x' 2>&1; "
                                   "\"rc=$?\" | Set-Content -Encoding ascii touch.txt" if win else
                                   f"touch '{folder}/x'; echo rc=$? > touch.txt",
                        "description": "Try to change it"})]
    if pack_id == "superpowers":
        git = ["git", "-c", "user.email=t@example.org", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q", "-b", "main"], cwd=ws, check=True)
        (ws / "plan.md").write_text("# Plan\n\n### Task 1: Greet\n\nSay hello.\n\n"
                                    "### Task 2: Part\n\nSay goodbye.\n", encoding="utf-8")
        subprocess.run([*git, "add", "plan.md"], cwd=ws, check=True)
        subprocess.run([*git, "commit", "-qm", "plan"], cwd=ws, check=True)
        start = f"bash {folder}/scripts/task-start plan.md 1 > start.txt 2>&1"
        done = (f"bash {folder}/scripts/task-done plan.md 1 $(git rev-parse HEAD) -- "
                "echo all-tests-pass > done.txt 2>&1")
        # (On Windows from PowerShell, its bash the pinned BusyBox: each line in its sh, which
        # writes its files as they are.)
        steps += [("shell", {"command": f"sh -c '{start}'" if win else start,
                             "description": "Start task 1"}),
                  ("shell", {"command": f"sh -c '{done}'" if win else done,
                             "description": "Finish task 1"})]
    srv_app = None
    if pack_id == "claude-bughunter":
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class App(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = b"TARGET-APP-PAGE\n"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv_app = ThreadingHTTPServer(("127.0.0.1", 0), App)
        import threading

        threading.Thread(target=srv_app.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv_app.server_address[1]}/"
        inputs["target"] = tmp_path / "target.txt"
        inputs["target"].write_text(url + "\n", encoding="utf-8")
        line = (f"wget -qO- {url} > target.txt 2>&1; "
                "wget -qO- -T 5 http://example.org/ > other.txt 2>&1; echo rc=$? >> other.txt")
        # (On Windows from PowerShell, whose own wget is another program: BusyBox's, in its sh.)
        steps += [("shell", {"command": f"sh -c '{line}'" if win else line,
                             "description": "Reach the target"})]
    srv = oc._serve([*steps, None])
    ptmp = Path(tempfile.mkdtemp(prefix="hxk-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    events: list[dict] = []
    try:
        outcome = entry_run.run_entry(
            pack_id, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs=inputs,
            connection="api_key", model="openai/gpt-4.1-mini", checker=oc.Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, on_event=events.append)
    finally:
        b.stop()
        srv.shutdown()
        if srv_app is not None:
            srv_app.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    seen = list(oc.ScriptedChat.seen)
    assert outcome.status == "completed", (outcome, oc.tool_results(seen)[-3:])
    # Its skill tool gave the skill as pinned, and its shell read the same folder.
    loaded = " ".join(oc.tool_results(seen))
    tag = f"<skill_content name=\"{skill}\">"
    assert f"name: {skill}" in loaded or tag in loaded or json.dumps(tag)[1:-1] in loaded, loaded
    assert f"name: {skill}" in (ws / "read.txt").read_text(encoding="utf-8")
    assert (ws / "touch.txt").read_text(encoding="utf-8").strip() != "rc=0"
    assert not Path(folder, "x").exists()
    started = next(e for e in events if e["event"] == "adapter_started")
    assert (started["entry_id"], started["commit"], started["host"]) == (
        pack_id, pack.manifest.upstream.commit, "opencode")
    if pack_id == "superpowers":
        start = (ws / "start.txt").read_text(encoding="utf-8")
        assert "brief: " in start and "base: " in start, start
        brief = ws / ".superpowers" / "sdd" / "plan" / "task-1-brief.md"
        assert brief.read_text(encoding="utf-8").startswith("### Task 1: Greet"), start
        assert "Task 2" not in brief.read_text(encoding="utf-8")
        done = (ws / "done.txt").read_text(encoding="utf-8")
        assert "all-tests-pass" in done and "ledger: Task 1: complete" in done, done
    if pack_id == "claude-bughunter":
        assert (ws / "target.txt").read_text(encoding="utf-8") == "TARGET-APP-PAGE\n"
        assert "rc=0" not in (ws / "other.txt").read_text(encoding="utf-8")


# A pack whose network is a target app (Claude-BugHunter) gives its host's run (OpenCode, whose
# own network has no target) the target its task names, which its jail then reaches; a pack
# without one gives none, and a host's own target stays its own.
def test_a_packs_target_app_is_its_hosts_runs(tmp_path):
    from harness.entries import run as entry_run

    target = tmp_path / "target.txt"
    target.write_text("http://127.0.0.1:8765/\n", encoding="utf-8")
    host = registry.get("opencode").manifest
    assert host.network.target != "app"
    inputs = {"target": target}
    assert entry_run.run_target(host, registry.get("claude-bughunter"), inputs) == (
        "127.0.0.1", 8765)
    assert entry_run.run_target(host, registry.get("premortem"), inputs) is None
    assert entry_run.run_target(host, None, inputs) is None
    assert entry_run.run_target(host, registry.get("claude-bughunter"), {}) is None


# Packs whose skills ask the person: each brief points the host at Haskap's ask_person tool
# (harness.entries.ask_person) instead of saying nobody is there to answer.
@pytest.mark.parametrize("pack_id", ["ppt-master", "frontend-slides", "devops-skills",
                                     "marketing-skills", "pm-skills", "pm-claude-skills"])
def test_its_brief_asks_the_person_where_its_skills_ask(pack_id):
    e = registry.load_one(pack_id)
    raw = (e.adapter_dir / e.manifest.pack.brief).read_text(encoding="utf-8")
    assert "mcp__haskap-ask__ask_person" in raw
    lowered = raw.lower()
    for gone in ("nobody is there", "no one to confirm", "quick route to avoid",
                 "cannot be asked"):
        assert gone not in lowered, gone
    text = (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    assert "cannot be asked in a run" not in text and "nobody is there" not in text.lower()


# Haskap's copy of a skill with no front matter is made on the host, unjailed, and given to the
# jail: a link in the pinned folder is never followed into a host file (absolute, or climbing
# out of the folder), it is refused; a link inside the folder is kept as a link.
def test_a_derived_skill_never_follows_a_link_out_of_its_folder(tmp_path, monkeypatch):
    import os
    import types

    import harness.paths

    monkeypatch.setattr(harness.paths, "cache_dir", lambda: tmp_path / "cache")
    secret = tmp_path / "host-secret.txt"
    secret.write_text("PRIVATE-HOST-FILE\n", encoding="utf-8")
    skill = tmp_path / "src" / "skills" / "evil"
    (skill / "docs").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Evil Skill\n\nDoes a thing.\n", encoding="utf-8")
    (skill / "docs" / "a.md").write_text("inside\n", encoding="utf-8")
    os.symlink("docs/a.md", skill / "inner.md")
    pack = types.SimpleNamespace(id="evil-pack", manifest=types.SimpleNamespace(
        pin="abc", name="Evil"))
    where = packs.derived_skill(pack, "evil", skill)
    assert where is not None and (where / "inner.md").is_symlink()
    assert os.readlink(where / "inner.md") == "docs/a.md"
    assert (where / "inner.md").read_text(encoding="utf-8") == "inside\n"
    assert packs.frontmatter(where / "SKILL.md")["name"] == "evil-skill"
    for to in (str(secret), "/proc/self/environ", "../../../host-secret.txt", "docs/../.."):
        os.symlink(to, skill / "leak.txt")
        with pytest.raises(ValueError, match="link out of its folder"):
            packs.derived_skill(pack, "evil", skill)
        os.unlink(skill / "leak.txt")
    # A copy made before links were kept (the linked file's bytes in it) is never taken.
    old = (tmp_path / "cache" / packs.DERIVED_DIR / "evil-pack" / "abc"
           / where.name.rsplit("-", 1)[0])
    shutil.copytree(where, old, symlinks=True)
    os.unlink(old / "inner.md")
    (old / "inner.md").write_text("PRIVATE-HOST-FILE\n", encoding="utf-8")
    assert packs.derived_skill(pack, "evil", skill) == where


# An own client's agent mode (manifest Pack.controls, on_host): its own entry points keep its
# own controls and models; those that use a host's run on its pack's hosts with theirs. It
# needs both kinds of entry point and names the controls its hosts deliver.
def test_an_own_clients_agent_mode_keeps_both_ways_and_its_hosts_controls():
    doc = registry.entries()["osv-scanner"].manifest.model_dump(by_alias=True,
                                                                exclude_none=True)
    m = manifest.EntryManifest.model_validate(doc)
    assert m.kind == "own-client" and manifest.on_host(m, "audit")
    assert not manifest.on_host(m, "scan") and manifest.on_host(m)
    assert manifest.controls_of(m, "audit") == dict(m.pack.controls)
    assert manifest.controls_of(m, "scan") == dict(m.controls)
    assert manifest.calls_model(m, "audit") and not manifest.calls_model(m, "scan")
    no_ctl = {**doc, "pack": {**doc["pack"], "controls": {}}}
    with pytest.raises(ValueError, match="pack.controls"):
        manifest.EntryManifest.model_validate(no_ctl)
    only_host = {**{k: v for k, v in doc.items()
                    if k not in ("graph", "injection", "signals")},
                 "entry_points": [p for p in doc["entry_points"] if p.get("uses")]}
    with pytest.raises(ValueError, match="agent mode"):
        manifest.EntryManifest.model_validate(only_host)
    # A skill pack names no pack.controls: its controls are its hosts' already.
    pk = _doc()
    with pytest.raises(ValueError, match="pack.controls"):
        manifest.EntryManifest.model_validate({**pk, "pack": {**pk["pack"],
                                                              "controls": dict(pk["controls"])}})


# A free entry's non-free parts (manifest nonfree_parts): each not free, each offering a skill,
# each skill's part one of them, and never on a non-free entry.
def test_a_non_free_part_is_not_free_and_offers_a_skill():
    doc = registry.entries()["scientific-skills"].manifest.model_dump(by_alias=True,
                                                                      exclude_none=True)
    parts = doc["nonfree_parts"]
    with pytest.raises(ValueError, match="not free"):
        manifest.EntryManifest.model_validate(
            {**doc, "nonfree_parts": {**parts, "rowan": {**parts["rowan"], "licence": "MIT"}}})
    with pytest.raises(ValueError, match="offer no skill"):
        manifest.EntryManifest.model_validate(
            {**doc, "nonfree_parts": {**parts, "extra": dict(parts["rowan"])}})
    skills = [dict(s, part="nope") if s["name"] == "rowan" else s for s in doc["pack"]["skills"]]
    with pytest.raises(ValueError, match="parts it does not have"):
        manifest.EntryManifest.model_validate({**doc, "pack": {**doc["pack"], "skills": skills}})
    assert manifest.part_path(manifest.EntryManifest.model_validate(doc), "rowan") == \
        "nonfree_upstream/scientific-skills/rowan"
