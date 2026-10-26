# tests/installation/test_arch_pins.py
# Purpose: Checks that the pinned toolchains resolve per machine (x86_64 and aarch64 Linux): the
#   same answer from harness.runtime.toolchains.declared() and from ./setup.sh's pin function.
# Used by: pytest (scripts/run_tests.py collects it).
#
# config/toolchains.yaml gives each declaration's own keys for x86_64 and an "aarch64:" mapping
# inside it for the keys that differ on ARM64. These cases read the real file: no download or
# install runs, and the machine is faked by patching os.uname or toolchains.machine.

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from harness.runtime import toolchains

ROOT = Path(__file__).resolve().parents[2]
RAW = yaml.safe_load((ROOT / "config/toolchains.yaml").read_text())
ARM_SECTIONS = sorted(k for k, v in RAW.items() if isinstance(v, dict) and "aarch64" in v)


# Makes this process report `name` as its machine (what toolchains.machine normalises).
def _as(monkeypatch, name: str) -> None:
    real = os.uname()
    fake = os.uname_result((real.sysname, real.nodename, real.release, real.version, name))
    monkeypatch.setattr(os, "uname", lambda: fake)


# Returns declared() as it reads on the machine `name`.
def _declared(monkeypatch, name: str) -> dict:
    _as(monkeypatch, name)
    return toolchains.declared()


# Checks that the machine names other systems use are given as x86_64 and aarch64, and that the
#   platform tag follows (an unknown machine gets the x86_64 tag).
@pytest.mark.parametrize("raw,name,tag", [
    ("x86_64", "x86_64", "linux-x64"), ("AMD64", "x86_64", "linux-x64"),
    ("amd64", "x86_64", "linux-x64"), ("aarch64", "aarch64", "linux-arm64"),
    ("arm64", "aarch64", "linux-arm64"), ("riscv64", "riscv64", "linux-x64")])
def test_machine_names_are_normalised(monkeypatch, raw, name, tag):
    _as(monkeypatch, raw)
    assert toolchains.machine() == name
    assert toolchains.platform_tag() == tag


# Checks the PLATFORMS table the directory names are built from.
def test_platforms_cover_both_linux_machines():
    assert toolchains.PLATFORMS == {"x86_64": "linux-x64", "aarch64": "linux-arm64"}


# Checks that on aarch64 the sections with an aarch64 block resolve to its url, digests, binary
#   and package, and that on x86_64 they keep their own keys.
def test_declared_resolves_per_machine(monkeypatch):
    x86, arm = _declared(monkeypatch, "x86_64"), _declared(monkeypatch, "aarch64")
    assert set(ARM_SECTIONS) >= {"uv", "node", "codex", "claude_code"}
    for section in ARM_SECTIONS:
        for key, value in RAW[section]["aarch64"].items():
            assert arm[section][key] == value, (section, key)
        for key, value in RAW[section].items():
            if key not in toolchains.PLATFORMS:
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


# Checks that no resolved declaration keeps a machine mapping, on either machine.
@pytest.mark.parametrize("name", ["x86_64", "aarch64"])
def test_resolved_declarations_hold_no_machine_keys(monkeypatch, name):
    for section, decl in _declared(monkeypatch, name).items():
        if isinstance(decl, dict):
            assert not set(decl) & set(toolchains.PLATFORMS), section


# Checks that sections without an aarch64 block (pnpm, kimi_code, the rest) are the same on both machines.
def test_platform_neutral_sections_are_identical(monkeypatch):
    x86, arm = _declared(monkeypatch, "x86_64"), _declared(monkeypatch, "aarch64")
    neutral = [k for k in RAW if k not in ARM_SECTIONS]
    assert {"pnpm", "kimi_code", "git"} <= set(neutral)
    for section in neutral:
        assert x86[section] == arm[section] == RAW[section], section


# Checks that every aarch64 block names only keys its base declaration has (a typo would add a
#   key nothing reads and leave the x86_64 value in place) and carries the keys that must differ.
@pytest.mark.parametrize("section", ARM_SECTIONS)
def test_aarch64_blocks_override_only_declared_keys(section):
    base, arm = RAW[section], RAW[section]["aarch64"]
    assert isinstance(arm, dict) and arm
    assert set(arm) <= set(base), sorted(set(arm) - set(base))
    assert "url" in arm and arm["url"] != base["url"]
    digests = {"sha256", "sha512", "binary_sha256"} & set(base)
    assert digests & set(arm)
    for key in digests & set(arm):
        assert arm[key] != base[key], key


# Checks that the directory names follow the platform tag.
def test_directory_names_use_the_platform_tag(monkeypatch):
    _as(monkeypatch, "aarch64")
    assert toolchains._node_name({"version": "1"}) == "node-v1-linux-arm64"
    assert toolchains._codex_name({"version": "2"}) == "codex-2-linux-arm64"
    assert toolchains._claude_name({"version": "3"}) == "claude-code-3-linux-arm64"
    _as(monkeypatch, "x86_64")
    assert toolchains._node_name({"version": "1"}) == "node-v1-linux-x64"
    assert toolchains._claude_name({"version": "3"}) == "claude-code-3-linux-x64"


# Returns what setup.sh's pin function prints for `section key` with MACHINE set to `machine`.
def _pin(machine: str, section: str, key: str) -> str:
    text = (ROOT / "setup.sh").read_text()
    start = text.index("pin() {")
    end = text.index("\n}\n", start) + 3
    script = f'MACHINE={machine}\n{text[start:end]}\npin {section} {key}\n'
    out = subprocess.run(["bash", "-c", script], cwd=ROOT, capture_output=True, text=True, check=True)
    return out.stdout.strip()


# Checks that setup.sh's pin function answers as declared() does: the machine's own block first,
#   the section's own key otherwise.
@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is needed")
@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
def test_setup_pin_matches_declared(monkeypatch, machine):
    want = _declared(monkeypatch, machine)
    for section, key in [("uv", "url"), ("uv", "sha256"), ("uv", "binary"), ("uv", "version"),
                         ("git", "version"), ("git", "sha256")]:
        assert _pin(machine, section, key) == str(want[section][key]), (machine, section, key)
    assert "aarch64" in _pin("aarch64", "uv", "url") and "x86_64" in _pin("x86_64", "uv", "url")


# Checks that pin prints nothing for a key a section lacks, and that a quoted value loses its quotes.
@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is needed")
def test_setup_pin_handles_missing_and_quoted_values():
    assert _pin("aarch64", "uv", "no_such_key") == ""
    assert _pin("aarch64", "no_such_section", "url") == ""
    assert _pin("aarch64", "uv", "version") == RAW["uv"]["version"]
