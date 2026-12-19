# tests/entries/test_game_studios_pack.py
# Purpose: Checks Claude Code Game Studios (Donchitos' game-studio template): pin, licence, shelf,
#   the skills offered and the few left out; its 49 agents on every host, each on the run's model
#   and only narrowed, and no skill moving the run to another model or bringing Claude Code's own
#   question tool back; its hooks and settings given to no host; the adapter's open.sh, which puts
#   the template's own files beside a project's without replacing any and in a folder git ignores;
#   its brief's files; its update check off; and, where it is installed, in the real jail on the
#   real Codex: the studio opened, a game made from its starter, played and pictured in the pinned
#   headless browser and shared, its packages from npm's registry.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from harness.entries import areas, install, packs, registry
from tests.entries.test_skill_packs import _claude_plan, _codex_ready, _ctx, _flag
from tests.support.sources import assert_source

ID = "claude-code-game-studios"
NOT_OFFERED = {"changelog", "help", "settings"}


def _made(folder: Path) -> Path:
    folder.mkdir(parents=True)
    return folder


def _entry() -> registry.Entry:
    return registry.entries()[ID]


def _installed() -> Path | None:
    try:
        return install.installed(_entry())
    except Exception:  # noqa: BLE001 - not installed here
        return None


def test_its_pin_licence_shelf_and_skills():
    e = _entry()
    m = e.manifest
    assert m.upstream.repo == "https://github.com/Donchitos/Claude-Code-Game-Studios"
    assert (m.upstream.commit, m.upstream.tag) == (
        "abc0de79d6ceb0b5d7aa693945849b3937afbe6a", "v1.3.0")
    assert m.upstream.licence == "MIT" and areas.area(m) == areas.MAIN
    assert_source(e)
    assert packs.problems(e) == []
    assert (m.shelf, m.group, m.risk.tier) == ("games", "games", "R1")
    found = {p.parent.name for p in e.source_dir.glob(".claude/skills/*/SKILL.md")}
    offered = {s.name for s in m.pack.skills}
    assert len(found) == 78 and found - offered == NOT_OFFERED and offered <= found
    text = (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    for name in NOT_OFFERED:
        assert name in text, name
    # npm's registry, and itch.io's API and build storage for butler's uploads (on the
    # person's own itch.io account, after their yes); and the public-web way out for SteamCMD's
    # updates and Steam's servers, where the SteamCMD entry (a companion) is installed.
    assert m.network.hosts == ("registry.npmjs.org", "itch.io", "api.itch.io",
                               "storage.googleapis.com") and m.network.web == "public"
    assert m.pack.companions == ("gamedev-skills", "steamcmd", "unity-cli", "unreal-engine")
    assert m.accounts == ("itch-io",)
    for plat, tools in m.pack.platform_tools.items():
        win = plat == "windows-x64"
        assert tools["butler"] == ("butler/butler.exe" if win else "butler/butler")
        assert tools["node"] == ("node/node.exe" if win else "node/bin/node")
        assert tools["npm"] == ("node/node_modules/npm/bin/npm-cli.js" if win
                                else "node/bin/npm")
        # On Windows its scripts' POSIX shell: the pinned BusyBox (Haskap's own pin) as bash.
        assert tools.get("bash") == ("shell/bash.exe" if win else None)
    shell = [d for d in m.install.extra["windows-x64"] if d.to == "shell/bash.exe"]
    import yaml

    from harness.paths import harness_root

    pins = yaml.safe_load((harness_root() / "config" / "toolchains.yaml").read_text("utf-8"))
    assert [(d.url, d.sha256) for d in shell] == [
        (pins["busybox"]["win32-x64"]["url"], pins["busybox"]["win32-x64"]["sha256"])]
    assert {k: [d.url for d in v if "butler" in d.url] for k, v in m.install.extra.items()} == {
        p: [f"https://broth.itch.zone/butler/{b}/15.32.0/archive/default"]
        for p, b in (("linux-x64", "linux-amd64"), ("linux-arm64", "linux-arm64"),
                     ("darwin-x64", "darwin-amd64"), ("darwin-arm64", "darwin-arm64"),
                     ("windows-x64", "windows-amd64"))}
    assert [p.id for p in m.entry_points] == ["make-game", "change-game", "studio"]


def test_its_agents_are_on_every_host_and_only_narrowed(tmp_path, monkeypatch):
    from adapters.codex_adapter import runner as codex
    from adapters.opencode_adapter import runner as opencode
    from harness.runtime import toolchains

    e = _entry()
    files = sorted((e.source_dir / ".claude" / "agents").glob("*.md"))
    names = {packs.frontmatter(f)["name"] for f in files}
    assert len(names) == 49
    _c, plan = _claude_plan(_made(tmp_path / "c"), monkeypatch, ID)
    plugin = Path(_flag(plan.argv, "--plugin-dir"))
    assert {packs.frontmatter(f)["name"] for f in (plugin / "agents").glob("*.md")} == names
    # Each on the run's model, whatever it or a skill names; its own question tool refused.
    bare = plan.env["CLAUDE_CODE_SUBAGENT_MODEL"]
    for k in ("HAIKU", "SONNET", "OPUS"):
        assert plan.env[f"ANTHROPIC_DEFAULT_{k}_MODEL"] == bare
    assert "AskUserQuestion" in _flag(plan.argv, "--disallowedTools").split(",")
    # No settings of its own; its 15 hooks are its plugin's (its .claude/settings.json's, its
    # shipped .claude/hooks scripts), each command run through Haskap's check first.
    assert _flag(plan.argv, "--setting-sources") == ""
    mine = json.loads((plugin / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    commands = [h["command"] for groups in mine.values() for g in groups for h in g["hooks"]]
    assert len(commands) == 15 and all("hook_check.py" in c for c in commands)
    assert any("${CLAUDE_PLUGIN_ROOT}/hooks/session-start.sh" in c for c in commands)
    assert (plugin / "hooks" / "session-start.sh").exists()
    hooks = json.loads(_flag(plan.argv, "--settings"))["hooks"]
    assert "session-start.sh" not in json.dumps(hooks)
    binary = tmp_path / "codex"
    binary.touch()
    monkeypatch.setattr(toolchains, "codex", lambda: {"binary": binary, "home": tmp_path})
    plan = codex.RUNNER.prepare(_ctx(tmp_path / "x", "codex", "api_key", "openai/gpt-5.5", ID))
    roles = [tomllib.loads(f.read_text(encoding="utf-8"))
             for f in (Path(plan.env["CODEX_HOME"]) / "agents").glob("*.toml")]
    assert {r["name"] for r in roles} == {f"{ID}:{n}" for n in names}
    assert all(set(r) == {"name", "description", "developer_instructions"} for r in roles)
    parts = opencode.plugin_parts(_ctx(tmp_path / "o", "opencode", "api_key", "openai/gpt-5.5",
                                       ID))
    assert set(parts["agents"]) == {f"{ID}/{n}" for n in names}
    # A director may not use the shell; a programmer may.
    shell = {"action": "shell", "resource": "*", "effect": "deny"}
    assert shell in parts["agents"][f"{ID}/creative-director"]["permissions"]
    assert "permissions" not in parts["agents"][f"{ID}/gameplay-programmer"]
    assert opencode._narrowed(None, "Bash") == {"permissions": [shell]}


def test_its_brief_names_files_that_are_there(tmp_path):
    e = _entry()
    for point in e.manifest.entry_points:
        text = packs.brief(e, tmp_path / "out", tmp_path / "studio", point)
        assert f"bash {(tmp_path / 'studio').as_posix()}/haskap-open.sh" in text and f"**{point.id}**" in text
        for rel in re.findall(r"\.claude/(?:scripts|hooks|genres)/[A-Za-z0-9_./-]*[a-z]", text):
            assert (e.source_dir / rel).exists(), rel
    started = {n for n, folder in packs.skills(e)
               if packs.frontmatter(folder / "SKILL.md").get("disable-model-invocation")}
    assert started == {"dev-story", "story-done", "hotfix", "launch-checklist", "day-one-patch"}
    for n in started:
        assert f"`{n}`" in text
    # The exact packages its scripts install at run time.
    vendor = (e.source_dir / ".claude/scripts/vendor-three.sh").read_text(encoding="utf-8")
    assert re.search(r"^THREE_VERSION=\d+\.\d+\.\d+$", vendor, re.MULTILINE)
    assert re.search(r"^ESBUILD_VERSION=\d+\.\d+\.\d+$", vendor, re.MULTILINE)
    assert e.manifest.pack.env["CI"] == "1"
    assert "CI environment variable is set" in (
        e.source_dir / ".claude/hooks/update-check.sh").read_text(encoding="utf-8")


def _open(tmp_path: Path, ws: Path, *args: str) -> subprocess.CompletedProcess:
    studio = packs.prepare_workdir(_entry(), tmp_path / "scratch")
    assert (studio / "haskap-open.sh").read_bytes() == (_entry().adapter_dir / "open.sh").read_bytes()
    return subprocess.run(["bash", str(studio / "haskap-open.sh"), *args], cwd=ws, text=True,
                          capture_output=True, timeout=120, check=False,
                          env={"PATH": "/usr/bin:/bin"})


def _git(ws: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t",
                           *args], check=True, capture_output=True, text=True).stdout


def _digest(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file() and ".git" not in p.parts}


def _need_installed():
    if _installed() is None:
        pytest.skip("claude-code-game-studios is not installed")


@pytest.mark.skipif(sys.platform == "win32",
                    reason="its opener is a bash script of its jail; Claude Code Game Studios "
                           "runs only on Linux and macOS")
def test_opening_the_studio_hides_its_files_and_replaces_none(tmp_path, monkeypatch):
    monkeypatch.setattr(packs, "tools", lambda e: (tmp_path, ()))
    ws = tmp_path / "a project with spaces"
    (ws / ".claude" / "scripts").mkdir(parents=True)
    (ws / ".claude" / "scripts" / "game-read.sh").write_text("mine\n", encoding="utf-8")
    (ws / "project.yaml").write_text("mine: true\n", encoding="utf-8")
    (ws / "CLAUDE.md").write_text("mine\n", encoding="utf-8")
    (ws / "main.js").write_text("1\n", encoding="utf-8")
    _git(ws, "init", "-q")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", "x")
    before = _digest(ws)
    for _ in range(2):
        r = _open(tmp_path, ws)
        assert r.returncode == 0, r.stderr
    after = _digest(ws)
    assert all(after[k] == v for k, v in before.items())
    # Every file of the template's own folder but its settings, byte for byte.
    src = _entry().source_dir / ".claude"
    for p in src.rglob("*"):
        rel = p.relative_to(src).as_posix()
        if p.is_file() and rel not in ("settings.json", "statusline.sh", "scripts/game-read.sh"):
            assert (ws / ".claude" / rel).read_bytes() == p.read_bytes(), rel
    assert not (ws / ".claude" / "settings.json").exists()
    # None of it is in the change.
    assert _git(ws, "status", "--porcelain").strip() == ""
    # A new project gets its settings, and the studio's registries when it works as one.
    new = tmp_path / "new"
    new.mkdir()
    _git(new, "init", "-q")
    assert _open(tmp_path, new, "--studio").returncode == 0
    shown = {x[3:] for x in _git(new, "status", "--porcelain", "-uall").splitlines()}
    assert shown == {"project.yaml", "design/registry/entities.yaml",
                     "docs/registry/architecture.yaml", "docs/architecture/tr-registry.yaml"}
    assert (new / "docs/engine-reference/godot/VERSION.md").is_file()


def test_opening_the_studio_refuses_a_linked_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(packs, "tools", lambda e: (tmp_path, ()))
    ws, out = tmp_path / "ws", tmp_path / "elsewhere"
    ws.mkdir()
    out.mkdir()
    (ws / ".claude").symlink_to(out)
    r = _open(tmp_path, ws)
    assert r.returncode != 0 and "link" in r.stderr and not any(out.iterdir())


# In its host's real jail (offline), as its host's shell starts them (on Windows from
# PowerShell, its scripts on the pinned BusyBox it is given as bash): the studio opened, a
# prototype made from its starter and pictured in the pinned headless browser, and npm there.
def test_its_scripts_open_the_studio_make_and_picture_a_game_jailed(tmp_path):
    from tests.support import pack_jail

    _need_installed()
    if not pack_jail.jail_works():
        pytest.skip("no sandbox starts here")
    studio = packs.prepare_workdir(_entry(), tmp_path / "run" / "scratch").as_posix()
    steps = [f"bash {studio}/haskap-open.sh", "bash -c 'echo bash-ok; node --version'",
             "bash .claude/scripts/one-shot-new.sh snail-post --question 'Is it fun?'",
             "bash .claude/scripts/page-shot.sh prototypes/snail-post/index.html shot.png",
             "npm --version"]
    names = ["open", "bash", "new", "shot", "npm"]
    proc, ws = pack_jail.run(
        tmp_path, ID, "; ".join(f"{c}; echo {n}=$?" for c, n in zip(steps, names)),
        windows="; ".join(f"{c}; echo {n}=$LASTEXITCODE" for c, n in zip(steps, names)),
        timeout=1800)
    out = proc.stdout
    print(out, proc.stderr[-3000:])  # (shown when it fails)
    for n in names:
        assert f"{n}=0" in out, (n, out[-3000:], proc.stderr[-2000:])
    assert "bash-ok" in out and "v24.21.0" in out
    assert (ws / "prototypes/snail-post/index.html").is_file()
    assert (ws / "shot.png").read_bytes().startswith(b"\x89PNG")
    assert (ws / ".claude/.gitignore").read_text(encoding="utf-8") == "*\n"


@pytest.mark.skipif(not _codex_ready(), reason="Codex is not installed or listed, or no sandbox")
@pytest.mark.skipif(sys.platform == "win32", reason=(
    "its commands are POSIX shell and curl, which Codex's Windows PowerShell does not run; the "
    "jailed test above runs its scripts there"))
def test_codex_jailed_makes_plays_and_shares_a_game(tmp_path):
    _need_installed()
    from tests.entries.test_engineering_packs import _codex_run

    e = _entry()
    cmds = [
        "bash %s/haskap-open.sh" % (tmp_path / "scratch" / "game-studio"),
        "bash .claude/hooks/yaml-helper.sh resolve_config --keys review_mode,automation,workflow",
        "bash .claude/scripts/one-shot-new.sh snail-post --question 'Is it fun?'; echo new=$?",
        "bash .claude/scripts/page-shot.sh prototypes/snail-post/index.html shot.png; echo shot=$?",
        ("bash .claude/scripts/one-shot-run.sh prototypes/snail-post run.png --log "
         "'Enter wait:1'; echo run=$?"),
        "bash .claude/scripts/one-shot-share.sh prototypes/snail-post; echo share=$?",
        ("mkdir -p {o}/web && cp -R prototypes/snail-post/dist/. {o}/web/ && cp shot.png "
         "{o}/screenshot.png && mv shot.png run.png prototypes/snail-post/evidence/; ls {o}/web").replace(
             "{o}", str(tmp_path / "out")),
        "curl -sS -m 5 https://example.com/ 2>&1; echo net=$?; env | grep -c HASKAP_CODEX_GRANT",
        "node --version; git status --short 2>&1 | head -5"]
    outcome, outputs, bodies, asked = _codex_run(
        tmp_path, ID, "make-game", cmds, "Make a game about a snail postman. Title: Snail Post.\n")
    joined = "\n".join(outputs)
    assert outcome.status == "completed", (outcome, joined[-3000:])
    first = json.dumps(bodies[0])
    assert "prototype" in first and "**make-game**" in first
    for said in ("new=0", "shot=0", "run=0", "share=0", "v24.21.0", "HeadlessChrome/156"):
        assert said in joined, (said, joined[-3000:])
    assert "net=0" not in joined and "CONNECT tunnel failed" in joined
    by = {o.name: o for o in outcome.outputs}
    assert by["build"].kind == "game-build"
    assert by["screenshot"].path.read_bytes().startswith(b"\x89PNG")
    ws = tmp_path / "ws"
    assert (ws / "prototypes/snail-post/index.html").is_file() and (ws / "project.yaml").is_file()
    assert (ws / ".claude/.gitignore").read_text(encoding="utf-8") == "*\n"
    assert_source(e)
    assert asked
    if shutil.which("git"):
        _git(ws, "init", "-q")
        assert not [x for x in _git(ws, "status", "--porcelain", "-uall").splitlines()
                    if ".claude/" in x]


def _claude_ready() -> bool:
    from harness.subscription import claude_code as cc

    try:
        return cc.installed() is not None
    except Exception:  # noqa: BLE001 - not installed here
        return False


@pytest.mark.skipif(not _claude_ready(), reason="Claude Code is not installed")
def test_the_pinned_claude_code_lists_its_agents_and_skills(tmp_path, monkeypatch):
    from tests.entries.test_engineering_packs import claude_init

    e = _entry()
    init = claude_init(tmp_path, monkeypatch, ID)
    names = {packs.frontmatter(f)["name"] for f in (e.source_dir / ".claude/agents").glob("*.md")}
    assert {f"{ID}:{n}" for n in names} <= set(init["agents"])
    assert {f"{ID}:{s.name}" for s in e.manifest.pack.skills} <= set(init["skills"])
    assert "AskUserQuestion" not in init["tools"]
