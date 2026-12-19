# tests/installation/test_arch_pins.py
# Purpose: Checks that the pinned toolchains resolve per machine (x86_64 and aarch64 Linux, and
#   macOS on Apple silicon and Intel): the same answer from harness.runtime.toolchains.declared()
#   and, on Linux, from ./setup.sh's pin function; and that macOS never resolves to a Linux
#   artifact.
# Used by: pytest (scripts/run_tests.py collects it).
#
# config/toolchains.yaml gives each declaration's own keys for x86_64 Linux, an "aarch64:" mapping
# inside it for the keys that differ on ARM64 Linux, and "darwin-arm64:"/"darwin-x64:" mappings
# for macOS. These cases read the real file: no download or install runs, and the system and
# machine are faked by patching os.uname.

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from harness.runtime import toolchain_install, toolchains

ROOT = Path(__file__).resolve().parents[2]
RAW = yaml.safe_load((ROOT / "config/toolchains.yaml").read_text(encoding="utf-8"))
ARM_SECTIONS = sorted(k for k, v in RAW.items() if isinstance(v, dict) and "aarch64" in v)
MAC_TAGS = ("darwin-arm64", "darwin-x64")
MAC_SECTIONS = sorted(k for k, v in RAW.items() if isinstance(v, dict) and set(MAC_TAGS) & set(v))
# The toolchains a Mac installs from a darwin pin of its own.
MAC_TOOLCHAINS = ("uv", "node", "codex", "claude_code")
MACHINES = [("Linux", "x86_64"), ("Linux", "aarch64"), ("Darwin", "arm64"), ("Darwin", "x86_64")]


# Makes this process report `name` as its machine and `system` as its kernel's name.
def _as(monkeypatch, name: str, system: str = "Linux") -> None:
    # (Windows has no os.uname: one is given for the test, which toolchains then reads.)
    import types

    fake = types.SimpleNamespace(sysname=system, nodename="test", release="", version="",
                                 machine=name)
    monkeypatch.setattr(os, "uname", lambda: fake, raising=False)


# Returns declared() as it reads on the machine `name` of `system`.
def _declared(monkeypatch, name: str, system: str = "Linux") -> dict:
    _as(monkeypatch, name, system)
    return toolchains.declared()


# Checks that the machine names other systems use are given as x86_64 and aarch64, and that the
#   platform tag follows the system and machine (an unknown pair gets the x86_64 Linux tag).
@pytest.mark.parametrize("system,raw,name,tag", [
    ("Linux", "x86_64", "x86_64", "linux-x64"), ("Linux", "AMD64", "x86_64", "linux-x64"),
    ("Linux", "amd64", "x86_64", "linux-x64"), ("Linux", "aarch64", "aarch64", "linux-arm64"),
    ("Linux", "arm64", "aarch64", "linux-arm64"), ("Linux", "riscv64", "riscv64", "linux-x64"),
    ("Darwin", "arm64", "aarch64", "darwin-arm64"), ("Darwin", "x86_64", "x86_64", "darwin-x64"),
    ("FreeBSD", "amd64", "x86_64", "linux-x64")])
def test_machine_names_are_normalised(monkeypatch, system, raw, name, tag):
    _as(monkeypatch, raw, system)
    assert toolchains.machine() == name
    assert toolchains.system() == system
    assert toolchains.platform_tag() == tag
    assert toolchains.is_darwin() is (system == "Darwin")


# Checks the PLATFORMS table the directory names are built from, and the block each reads.
def test_platforms_cover_linux_macos_and_windows():
    assert toolchains.PLATFORMS == {("Linux", "x86_64"): "linux-x64",
                                    ("Linux", "aarch64"): "linux-arm64",
                                    ("Darwin", "aarch64"): "darwin-arm64",
                                    ("Darwin", "x86_64"): "darwin-x64",
                                    ("Windows", "x86_64"): "win32-x64",
                                    ("Windows", "aarch64"): "win32-arm64"}
    assert toolchains.BLOCKS == {"linux-arm64": "aarch64", "darwin-arm64": "darwin-arm64",
                                 "darwin-x64": "darwin-x64", "win32-x64": "win32-x64",
                                 "win32-arm64": "win32-arm64"}


# Checks that on aarch64 the sections with an aarch64 block resolve to its url, digests, binary
#   and package, and that on x86_64 they keep their own keys.
def test_declared_resolves_per_machine(monkeypatch):
    x86, arm = _declared(monkeypatch, "x86_64"), _declared(monkeypatch, "aarch64")
    assert set(ARM_SECTIONS) >= {"uv", "node", "codex", "claude_code"}
    for section in ARM_SECTIONS:
        for key, value in RAW[section]["aarch64"].items():
            assert arm[section][key] == value, (section, key)
        for key, value in RAW[section].items():
            if key not in toolchains.BLOCK_KEYS:
                assert x86[section][key] == value, (section, key)
    assert "arm64" in arm["node"]["url"] and "x64" in x86["node"]["url"]
    assert arm["uv"]["binary"] == "uv-aarch64-unknown-linux-gnu/uv"
    assert x86["uv"]["binary"] == "uv-x86_64-unknown-linux-gnu/uv"
    assert arm["codex"]["binary"].startswith("package/vendor/aarch64-")
    assert x86["codex"]["binary"].startswith("package/vendor/x86_64-")
    assert arm["claude_code"]["package"] == "@anthropic-ai/claude-code-linux-arm64"
    assert x86["claude_code"]["package"] == "@anthropic-ai/claude-code-linux-x64"
    assert arm["claude_code"]["sha256"] != x86["claude_code"]["sha256"]
    # Keys the aarch64 block does not name come from the base declaration.
    assert arm["node"]["version"] == x86["node"]["version"] and arm["node"]["npm"] == x86["node"]["npm"]
    assert arm["claude_code"]["version"] == x86["claude_code"]["version"]


# Checks that on each Mac the toolchains resolve to that Mac's own artifacts: its block's url,
#   digests and binary, with the base declaration's version, and no Linux URL anywhere.
@pytest.mark.parametrize("raw,tag,triple", [("arm64", "darwin-arm64", "aarch64-apple-darwin"),
                                            ("x86_64", "darwin-x64", "x86_64-apple-darwin")])
def test_declared_resolves_on_macos(monkeypatch, raw, tag, triple):
    mac, linux = _declared(monkeypatch, raw, "Darwin"), _declared(monkeypatch, "x86_64")
    for section in MAC_TOOLCHAINS:
        block = RAW[section][tag]
        for key, value in block.items():
            assert mac[section][key] == value, (section, key)
        assert mac[section]["version"] == linux[section]["version"]
        assert "linux" not in mac[section]["url"], section
        assert mac[section]["sha256"] != linux[section]["sha256"], section
        assert not toolchains.unavailable(mac[section]), section
    assert mac["uv"]["binary"] == f"uv-{triple}/uv" and triple in mac["uv"]["url"]
    assert mac["node"]["url"].endswith(f"node-v{mac['node']['version']}-{tag}.tar.xz")
    assert mac["codex"]["binary"] == f"package/vendor/{triple}/bin/codex"
    assert mac["codex"]["url"].endswith(f"codex-{mac['codex']['version']}-{tag}.tgz")
    assert mac["claude_code"]["package"] == f"@anthropic-ai/claude-code-{tag}"
    assert mac["claude_code"]["binary"] == "package/claude"
    assert mac["claude_code"]["binary_sha256"] != linux["claude_code"]["binary_sha256"]
    assert mac["python_runtime"]["sha256"] and triple in mac["python_runtime"]["url"]
    # Platform-neutral packages are the same everywhere.
    for section in ("kimi_code", "git", "documents"):
        assert mac[section] == linux[section] == RAW[section], section


# Checks that a Mac never falls back to a Linux artifact: Chrome resolves to Google's signed Mac
#   disk image (team-pinned, no Linux repository), a
#   declaration with only Linux blocks loses every download key on macOS, and the Linux-only
#   bundled-Python declaration has no download on Linux.
def test_macos_refuses_what_has_no_mac_pin(monkeypatch):
    mac = _declared(monkeypatch, "arm64", "Darwin")
    assert not toolchains.unavailable(mac["browser"])
    assert mac["browser"]["url"].startswith("https://dl.google.com/chrome/mac/")
    assert mac["browser"]["team_id"] == "EQHXZ8M8AV"
    linux_only = {"version": "1", "url": "https://x/linux-x64.tgz", "sha256": "a" * 64,
                  "binary": "b", "aarch64": {"url": "https://x/linux-arm64.tgz", "sha256": "c" * 64}}
    for tag in MAC_TAGS:
        got = toolchains.resolve(linux_only, tag)
        assert got["version"] == "1" and not {"url", "sha256", "binary"} & set(got)
        assert tag in toolchains.unavailable(got)
    assert toolchains.resolve(linux_only, "linux-arm64")["url"].endswith("linux-arm64.tgz")
    assert toolchains.resolve(linux_only, "linux-x64")["url"].endswith("linux-x64.tgz")
    for raw in ("x86_64", "aarch64"):
        linux = _declared(monkeypatch, raw)
        assert "url" not in linux["python_runtime"] and not toolchains.unavailable(linux["browser"])


# Checks that the installers refuse a toolchain this Mac has no pin for before any download.
def test_installers_refuse_unpinned_toolchains_on_macos(monkeypatch):
    _as(monkeypatch, "arm64", "Darwin")
    monkeypatch.setattr(toolchain_install.urllib.request, "urlopen",
                        lambda *a, **k: pytest.fail("nothing may be downloaded"))
    # A declaration whose Mac block says it is unavailable there is refused with its reason,
    # before any download.
    only_arm = toolchains.resolve({"version": "1", "url": "u", "darwin-arm64": {"url": "m"},
                                   "darwin-x64": {"unavailable": "built only on Apple Silicon, "
                                                                 "never on an Intel Mac"}},
                                  "darwin-x64")
    with pytest.raises(toolchain_install.InstallError, match="never on an Intel Mac"):
        toolchain_install._require_pin("Example", only_arm)
    with pytest.raises(toolchain_install.InstallError, match="pins no darwin-arm64 build"):
        toolchain_install._require_pin("Example", toolchains.resolve(
            {"version": "1", "url": "u", "aarch64": {"url": "v"}}, "darwin-arm64"))
    assert toolchain_install._require_pin("Node", toolchains.declared()["node"]) is None


# Checks that no resolved declaration keeps a machine mapping, on any machine.
@pytest.mark.parametrize("system,name", MACHINES)
def test_resolved_declarations_hold_no_machine_keys(monkeypatch, system, name):
    for section, decl in _declared(monkeypatch, name, system).items():
        if isinstance(decl, dict):
            assert not set(decl) & toolchains.BLOCK_KEYS, section


# Checks that sections without any machine block (kimi_code, git, the rest) are the same on
#   every machine.
def test_platform_neutral_sections_are_identical(monkeypatch):
    seen = [_declared(monkeypatch, name, system) for system, name in MACHINES]
    neutral = [k for k in RAW if not (isinstance(RAW[k], dict) and toolchains.BLOCK_KEYS & set(RAW[k]))]
    assert {"kimi_code", "git"} <= set(neutral)
    for section in neutral:
        assert all(d[section] == RAW[section] for d in seen), section


# Checks every aarch64 block: either a refusal with its reason (as linux_vm_image's, pinned for
#   x86_64 PCs only), or one that names only keys its base declaration has (a typo would add a
#   key nothing reads and leave the x86_64 value in place) and carries the keys that must differ.
@pytest.mark.parametrize("section", ARM_SECTIONS)
def test_aarch64_blocks_override_only_declared_keys(section):
    base, arm = RAW[section], RAW[section]["aarch64"]
    assert isinstance(arm, dict) and arm
    if "unavailable" in arm:
        assert set(arm) == {"unavailable"} and len(arm["unavailable"]) > 40
        return
    assert set(arm) <= set(base), sorted(set(arm) - set(base))
    assert "url" in arm and arm["url"] != base["url"]
    digests = {"sha256", "sha512", "binary_sha256"} & set(base)
    assert digests & set(arm)
    for key in digests & set(arm):
        assert arm[key] != base[key], key


# Checks every darwin block: either a refusal with its reason, or a complete pin of its own (an
#   https url and every digest kind its Linux declaration pins, all different from Linux's),
#   with no key the declaration does not otherwise know.
@pytest.mark.parametrize("section", MAC_SECTIONS)
@pytest.mark.parametrize("tag", MAC_TAGS)
def test_darwin_blocks_are_complete_pins_or_refusals(section, tag):
    base, block = RAW[section], RAW[section].get(tag)
    assert isinstance(block, dict) and block, (section, tag)
    if "unavailable" in block:
        assert set(block) == {"unavailable"} and len(block["unavailable"]) > 40
        return
    assert "checked" in block
    if "team_id" in block:
        # Google Chrome for Mac has no publisher digest: it is pinned by Developer ID team.
        assert block["url"].startswith("https://") and len(block["team_id"]) == 10
        assert block["bundle_id"] and block["app"] and block["binary"]
        return
    assert block["url"].startswith("https://") and len(block["sha256"]) == 64
    if "url" in base:
        assert set(block) <= set(base), sorted(set(block) - set(base))
        for key in {"sha256", "sha512", "binary_sha256"} & set(base):
            assert block.get(key) and block[key] != base[key], (section, key)
        assert block["url"] != base["url"]


# Checks that the directory names follow the platform tag.
def test_directory_names_use_the_platform_tag(monkeypatch):
    _as(monkeypatch, "aarch64")
    assert toolchains._node_name({"version": "1"}) == "node-v1-linux-arm64"
    assert toolchains._codex_name({"version": "2"}) == "codex-2-linux-arm64"
    assert toolchains._claude_name({"version": "3"}) == "claude-code-3-linux-arm64"
    assert toolchains.uv_home_dir({"version": "4"}).name == "uv-4-aarch64-linux"
    _as(monkeypatch, "x86_64")
    assert toolchains._node_name({"version": "1"}) == "node-v1-linux-x64"
    assert toolchains._claude_name({"version": "3"}) == "claude-code-3-linux-x64"
    assert toolchains.uv_home_dir({"version": "4"}).name == "uv-4-x86_64-linux"
    _as(monkeypatch, "arm64", "Darwin")
    assert toolchains._node_name({"version": "1"}) == "node-v1-darwin-arm64"
    assert toolchains._codex_name({"version": "2"}) == "codex-2-darwin-arm64"
    assert toolchains._claude_name({"version": "3"}) == "claude-code-3-darwin-arm64"
    assert toolchains.uv_home_dir({"version": "4"}).name == "uv-4-aarch64-darwin"
    _as(monkeypatch, "x86_64", "Darwin")
    assert toolchains._node_name({"version": "1"}) == "node-v1-darwin-x64"
    assert toolchains.uv_home_dir({"version": "4"}).name == "uv-4-x86_64-darwin"


# Checks that Claude Code processes are found where there is no /proc (macOS), from ps.
def test_running_claude_code_without_proc(monkeypatch, tmp_path):
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path))
    _as(monkeypatch, "arm64", "Darwin")
    real_is_dir = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda self: False if str(self) == "/proc" else real_is_dir(self))
    # (A Mac's: its process list from ps, its paths with "/", on any computer.)
    monkeypatch.setattr(toolchains.sys, "platform", "darwin")
    root = tmp_path.as_posix()
    listing = (f"  101 {root}/claude-code-2.1.290-darwin-arm64/package/claude --print\n"
               f"  102 /opt/homebrew/bin/claude-code-2.1.290-darwin-arm64/claude\n"
               f"  {os.getpid()} {root}/claude-code-2.1.291-darwin-arm64/package/claude\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, listing, ""))
    assert toolchains.running_claude_code() == [{"pid": 101, "version": "2.1.290"}]


# Returns what setup.sh's pin function prints for `section key` with MACHINE set to `machine`.
def _pin(machine: str, section: str, key: str) -> str:
    text = (ROOT / "setup.sh").read_text(encoding="utf-8")
    start = text.index("pin() {")
    end = text.index("\n}\n", start) + 3
    script = f'MACHINE={machine}\n{text[start:end]}\npin {section} {key}\n'
    out = subprocess.run(["bash", "-c", script], cwd=ROOT, capture_output=True, text=True, check=True)
    return out.stdout.strip()


# Checks that setup.sh's pin function answers as declared() does on Linux: the machine's own
#   block first, the section's own key otherwise; the darwin blocks never leak into it.
@pytest.mark.skipif(sys.platform == "win32", reason="setup.sh's pin block, in bash")
@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is needed")
@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
def test_setup_pin_matches_declared(monkeypatch, machine):
    want = _declared(monkeypatch, machine)
    for section, key in [("uv", "url"), ("uv", "sha256"), ("uv", "binary"), ("uv", "version"),
                         ("git", "version"), ("git", "sha256")]:
        assert _pin(machine, section, key) == str(want[section][key]), (machine, section, key)
    assert "aarch64" in _pin("aarch64", "uv", "url") and "x86_64" in _pin("x86_64", "uv", "url")
    assert "darwin" not in _pin(machine, "uv", "url")


# Checks that pin prints nothing for a key a section lacks, and that a quoted value loses its quotes.
@pytest.mark.skipif(sys.platform == "win32", reason="setup.sh's pin block, in bash")
@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is needed")
def test_setup_pin_handles_missing_and_quoted_values():
    assert _pin("aarch64", "uv", "no_such_key") == ""
    assert _pin("aarch64", "no_such_section", "url") == ""
    assert _pin("aarch64", "uv", "version") == RAW["uv"]["version"]
