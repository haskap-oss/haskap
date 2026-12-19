# tests/entries/test_modern_web_guidance.py
# Purpose: Checks the Modern Web Guidance entry (adapters/modern_web_guidance_adapter): a skill
#   pack of Google Chrome's modern-web-guidance, whose SKILL.md and ~211 guides are pinned from
#   the git repository (catalog_upstream/modern-web-guidance) while its runtime CLI and prebuilt
#   static search index are pinned to the npm tarball 1.0.2 (install.release, by url + sha256 +
#   size). The shipped SKILL.md documents `npx -y modern-web-guidance@latest ...`, so the pack
#   ships an offline npx wrapper, written into the installation by an install build step, that
#   resolves that command to the pinned CLI with no network; telemetry is off. With the real
#   pinned install and a sandbox, the documented search / retrieve / list / legacy-scan commands
#   run in the pack's host jail with the network denied, and the guides are offered read-only.
#   On Windows the same wrapper and CLI run on the pinned node.exe through programs of their
#   names (broker._windows_tool_programs), and the jailed commands run in Windows PowerShell, a
#   host's shell there.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs need the pinned install
#   (harness entries install modern-web-guidance) and a sandbox (bubblewrap, or Windows').

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess

import pytest

from harness.entries import install, packs, registry
from harness.paths import harness_root
from tests.support import pack_jail
from tests.support.sources import assert_source

PINNED_TGZ = ("https://registry.npmjs.org/modern-web-guidance/-/"
              "modern-web-guidance-1.0.2.tgz")
PINNED_SHA = "8c346df178c96284a6516920e182f70789d4641f0fb8acb221364259536c500d"
PINNED_SIZE = 8904305
COMMIT = "2b4aa13a72dd47cd135b06ce5abfccd92e19b24f"


def _entry() -> registry.Entry:
    e = registry.get("modern-web-guidance")
    assert e is not None, "modern-web-guidance is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_apache_skill_pack_on_the_software_skills_shelf():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.models is None and m.pack is not None
    assert (m.shelf, m.group) == ("software", "skills")
    # Pinned, unmodified source; Apache-2.0 code with its LICENSE in the pinned copy.
    assert m.upstream.licence == "Apache-2.0" and m.upstream.commit == COMMIT
    assert m.upstream.repo == "https://github.com/GoogleChrome/modern-web-guidance"
    assert_source(e)
    for f in m.upstream.licence_files:
        assert (e.source_dir / f).is_file(), f
    # Hosts, controls, entry points and each offered skill hold up.
    assert packs.problems(e) == []
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    assert m.risk.tier == "R1"


def test_it_offers_exactly_the_two_guidance_skills_read_only():
    e = _entry()
    offered = {n for n, _ in packs.skills(e)}
    assert offered == {"modern-web-guidance", "chrome-extensions"}
    # Both are declared R1 (advisory; the one CLI is a bundled Apache-2.0 JS tool).
    assert {s.risk for s in e.manifest.pack.skills} == {"R1"}
    # Each is a real SKILL.md named as the manifest names it, with its guides/references payload.
    for name, folder in packs.skills(e):
        assert (folder / "SKILL.md").is_file()
        fm = packs.frontmatter(folder / "SKILL.md")
        assert fm.get("name") == name and str(fm.get("description") or "").strip()
    src = e.source_dir
    assert (src / "skills" / "modern-web-guidance" / "guides").is_dir()
    assert (src / "skills" / "chrome-extensions" / "references").is_dir()


def test_the_runtime_is_pinned_to_the_npm_tarball_on_every_platform():
    m = _entry().manifest
    assert m.install.method == "release"
    # The self-contained npm tarball, by url + sha256 + size, on every platform it runs on
    # (pure JS, so the same download each time).
    assert set(m.install.release) == {"linux-x64", "linux-arm64", "darwin-arm64", "darwin-x64",
                                      "windows-x64"}
    for plat, d in m.install.release.items():
        assert (d.url, d.sha256, d.size) == (PINNED_TGZ, PINNED_SHA, PINNED_SIZE), plat
        assert d.unpack == "tar.gz" and d.strip == 1
    # The CLI's bin is its program; it is never built or fetched from source.
    assert m.install.program == "skills/modern-web-guidance/modern-web.mjs"
    # The same on Windows (a host runs it through a program of its name there).
    assert not m.install.programs
    # Node 26.13.1, the shared Haskap pin (same URLs as config/toolchains.yaml), per platform.
    for plat, (node, *rest) in m.install.extra.items():
        assert not rest
        assert node.to == "node"
        if plat == "windows-x64":
            assert node.url == "https://nodejs.org/dist/v26.13.1/node-v26.13.1-win-x64.zip"
            assert node.only == ("node-v26.13.1-win-x64/node.exe",
                                 "node-v26.13.1-win-x64/LICENSE")
            continue
        assert node.url == f"https://nodejs.org/dist/v26.13.1/node-v26.13.1-{plat}.tar.xz"


def test_the_npm_tarball_is_a_permanent_registry_download_not_mirrored():
    # registry.npmjs.org is a permanent registry (build_mirror REGISTRY_HOSTS): the tarball is
    # listed, never copied; the pinned Node comes from nodejs.org (mirrored, MIT).
    from scripts import build_mirror

    tgz = build_mirror.Item(url=PINNED_TGZ, sha256=PINNED_SHA, size=PINNED_SIZE, kind="")
    build_mirror.decide(tgz, {})
    assert tgz.status == "registry"
    node = build_mirror.Item(
        url="https://nodejs.org/dist/v26.13.1/node-v26.13.1-linux-x64.tar.xz",
        sha256="5c063e46bab0fbc1c17cc445d7ff129cbdcd0471be6ed83b6ab864f8143bc864", size=0, kind="")
    build_mirror.decide(node, {})
    assert node.status == "mirror"


def _shim_source() -> str:
    return (_entry().adapter_dir / "shim" / "npx.mjs").read_text(encoding="utf-8")


def test_the_build_step_writes_exactly_the_committed_offline_wrapper():
    # The install build step writes bin/npx from the base64 in the manifest; that base64 must
    # decode to the committed wrapper (adapters/.../shim/npx.mjs), so neither drifts.
    m = _entry().manifest
    builds = m.install.builds["linux-x64"]
    assert len(builds) == 1 and builds[0].makes == ("bin/npx",)
    (step,) = builds[0].steps
    assert step[0] == "node" and step[1] == "-e"
    b64 = step[-1]
    assert base64.b64decode(b64).decode("utf-8") == _shim_source()
    # Every platform builds the same wrapper (on Windows from node.exe's own folder).
    for plat in m.install.release:
        (b,) = m.install.builds[plat]
        assert b.makes == ("bin/npx",) and b.steps == builds[0].steps, plat
        assert b.path == (("node",) if plat == "windows-x64" else ("node/bin",)), plat


def test_the_wrapper_resolves_the_documented_command_offline_with_telemetry_off():
    # It is the pack's `npx` (first on the host's PATH), execs the bundled CLI directly, and
    # never reaches npm or a registry; telemetry is forced off.
    m = _entry().manifest
    for plat in m.install.release:
        tools = m.pack.platform_tools[plat]
        if plat == "windows-x64":
            assert tools == {"node": "node/node.exe", "npx": "bin/npx",
                             "modern-web-guidance": "skills/modern-web-guidance/modern-web.mjs"}
        else:
            assert tools["npx"] == "bin/npx" and tools["node"] == "node/bin/node"
    assert m.pack.env.get("DISABLE_TELEMETRY") == "1"       # telemetry off for the whole jail
    assert m.network.web == "none" and m.network.search == "none"
    src = _shim_source()
    assert "DISABLE_TELEMETRY" in src                       # and again in the wrapper
    assert "modern-web.mjs" in src and "spawnSync" in src
    # It runs the pinned CLI on the running Node; it does not shell out to npm/npx/registry.
    assert "execPath" in src
    assert "registry" not in src and "npm" not in src.replace("npx", "")


def test_the_disclosed_command_in_the_skill_is_the_one_the_wrapper_handles():
    # The SKILL.md that ships (and is offered) documents `npx ... modern-web-guidance@latest`.
    skill = (_entry().source_dir / "skills" / "modern-web-guidance" / "SKILL.md").read_text(
        encoding="utf-8")
    assert "npx -y modern-web-guidance@latest search" in skill
    assert "--skill-version 2026_11_16-268fb9ea" in skill


def test_it_is_named_with_its_commit_in_the_third_party_notices():
    notices = (harness_root() / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "modern-web-guidance" in notices and COMMIT[:8] in notices
    # The CC-BY-4.0 guides and the tarball's bundled MIT/ISC/BSD deps are disclosed too.
    assert "CC-BY-4.0" in notices or "CC BY 4.0" in notices


# ----- The real jail, offline -----

def _bwrap_works() -> bool:
    bw = shutil.which("bwrap")
    if not bw:
        return False
    try:
        return subprocess.run([bw, "--ro-bind", "/", "/", "--unshare-net", "true"],
                              capture_output=True, timeout=20, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _installed_ready() -> bool:
    e = registry.get("modern-web-guidance")
    return (e is not None and _bwrap_works() and install.platform_key() == "linux-x64"
            and install.installed(e) is not None)


@pytest.mark.skipif(not _installed_ready(),
                    reason="modern-web-guidance is not installed, not Linux x86-64, or "
                           "bubblewrap cannot start a sandbox")
def test_the_documented_command_runs_in_a_network_denied_sandbox(tmp_path):
    # The documented command, verbatim, in a bubblewrap sandbox with the network unshared (no
    # host agent needed): the pack's offline npx wrapper first on PATH (as the broker places it
    # at TOOLS_INSIDE) resolves `npx -y modern-web-guidance@latest ...` to the pinned CLI, which
    # answers from its bundled static index. Proof that it needs, and makes, zero network.
    inst = install.installed(_entry())
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "npx").symlink_to(inst / "bin" / "npx")
    bw = shutil.which("bwrap")
    path = f"{tools}:{inst / 'node' / 'bin'}:/usr/bin:/bin"
    script = ('npx -y modern-web-guidance@latest search "light dismiss dialog" '
              "--skill-version 2026_11_16-268fb9ea; echo rc=$?")
    # The sandbox's own empty /tmp, then the test's folder bound back over it: pytest's
    # temporary folders are under /tmp (scripts/run_tests.py's root always is), and the empty
    # /tmp would otherwise hide the folder the command runs in and its tools.
    cmd = [bw, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
           "--tmpfs", "/tmp", "--bind", str(tmp_path), str(tmp_path),
           "--unshare-net", "--chdir", str(tmp_path),
           "--setenv", "PATH", path, "--setenv", "HOME", str(tmp_path),
           "/bin/sh", "-c", script]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0 and "rc=0" in proc.stdout, (proc.stdout[-3000:],
                                                            proc.stderr[-3000:])
    results = json.loads(re.search(r"\[.*\]", proc.stdout, re.DOTALL).group(0))
    assert "light-dismiss-a-dialog" in {r["id"] for r in results}


def _jail_ready() -> bool:
    e = registry.get("modern-web-guidance")
    host = registry.get("claude-code")
    return (e is not None and host is not None and pack_jail.jail_works()
            and install.installed(e) is not None and install.installed(host) is not None)


# Runs ``script`` (``windows``: its Windows PowerShell form) in Modern Web Guidance's host jail
# (the pack's tools on PATH, its source and installation read-only), offline (the jail has no
# network way out).
def _jailed(tmp_path, script: str, windows: str) -> subprocess.CompletedProcess:
    return pack_jail.run(tmp_path, "modern-web-guidance", script, windows=windows)[0]


@pytest.mark.skipif(not _jail_ready(),
                    reason="modern-web-guidance or Claude Code is not installed, or no "
                           "sandbox starts here")
def test_the_jail_runs_the_documented_cli_offline_and_telemetry_is_off(tmp_path):
    # The documented command, verbatim, in the real jail with no network: the offline npx
    # wrapper resolves it to the pinned CLI, which answers from its bundled static index.
    proc = _jailed(tmp_path, (
        'echo "TELEMETRY=$DISABLE_TELEMETRY"; '
        'npx -y modern-web-guidance@latest search "light dismiss dialog" '
        "--skill-version 2026_11_16-268fb9ea; echo rc=$?"), windows=(
        "echo TELEMETRY=$env:DISABLE_TELEMETRY; "
        "npx -y modern-web-guidance@latest search 'light dismiss dialog' "
        "--skill-version 2026_11_16-268fb9ea; echo rc=$LASTEXITCODE"))
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    assert "TELEMETRY=1" in proc.stdout                      # telemetry off in the jail
    assert "rc=0" in proc.stdout
    results = json.loads(re.search(r"\[.*\]", proc.stdout, re.DOTALL).group(0))
    ids = {r["id"] for r in results}
    assert "light-dismiss-a-dialog" in ids, ids


@pytest.mark.skipif(not _jail_ready(),
                    reason="modern-web-guidance or Claude Code is not installed, or no "
                           "sandbox starts here")
def test_the_jail_runs_retrieve_list_and_legacy_scan_offline(tmp_path):
    proc = _jailed(tmp_path, (
        'npx -y modern-web-guidance@latest list >/dev/null && echo list=ok; '
        'npx -y modern-web-guidance@latest retrieve "dialog" >/dev/null && echo retrieve=ok; '
        'printf "<marquee>x</marquee>\\n" > index.html; '
        'npx -y modern-web-guidance@latest legacy-scan >/dev/null && echo legacy=ok'), windows=(
        "npx -y modern-web-guidance@latest list > $null; if (!$LASTEXITCODE) { echo list=ok }; "
        "npx -y modern-web-guidance@latest retrieve dialog > $null; "
        "if (!$LASTEXITCODE) { echo retrieve=ok }; "
        "Set-Content -Path index.html -Value '<marquee>x</marquee>'; "
        "npx -y modern-web-guidance@latest legacy-scan > $null; "
        "if (!$LASTEXITCODE) { echo legacy=ok }"))
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    for ok in ("list=ok", "retrieve=ok", "legacy=ok"):
        assert ok in proc.stdout, (ok, proc.stdout[-2000:], proc.stderr[-2000:])


@pytest.mark.skipif(not _jail_ready(),
                    reason="modern-web-guidance or Claude Code is not installed, or no "
                           "sandbox starts here")
def test_the_guides_are_bound_read_only_in_the_jail(tmp_path):
    # The pinned source (SKILL.md, guides, references) is offered read-only; a write is refused.
    skill = (_entry().source_dir / "skills" / "modern-web-guidance").as_posix()
    proc = _jailed(tmp_path, (
        f'test -f "{_entry().source_dir}/skills/modern-web-guidance/SKILL.md" && echo have; '
        f'( : > "{_entry().source_dir}/skills/modern-web-guidance/x" ) 2>/dev/null '
        "&& echo wrote || echo readonly"), windows=(
        f"if (Test-Path '{skill}/SKILL.md') {{ echo have }}; "
        f"try {{ Set-Content -Path '{skill}/x' -Value x -ErrorAction Stop; echo wrote }} "
        "catch { echo readonly }"))
    assert "have" in proc.stdout and "wrote" not in proc.stdout
    assert "readonly" in proc.stdout
    assert not (_entry().source_dir / "skills" / "modern-web-guidance" / "x").exists()
