"""Parsing reuse must not cache readiness, stale pins, platforms, or mutations."""
from __future__ import annotations

import os

import pytest
import yaml

from harness.runtime import toolchains


@pytest.fixture
def pins(monkeypatch, tmp_path):
    path = tmp_path / "pins.yaml"
    monkeypatch.setattr(toolchains, "harness_root", lambda: tmp_path)
    monkeypatch.setattr(toolchains, "DECLARED", path.name)
    toolchains._parsed.cache_clear()
    yield path
    toolchains._parsed.cache_clear()


def test_identical_contents_parse_once_but_results_are_independent(pins, monkeypatch):
    pins.write_text("node:\n  version: one\n  nested: [original]\n", encoding="utf-8")
    original = yaml.load
    calls = []

    def parse(content, Loader):
        calls.append(content)
        return original(content, Loader=Loader)

    monkeypatch.setattr(yaml, "load", parse)
    first = toolchains.declared()
    first["node"]["nested"].append("changed")
    first["node"]["version"] = "changed"
    assert toolchains.declared() == {"node": {"version": "one", "nested": ["original"]}}
    assert len(calls) == 1


def test_same_size_and_timestamp_pin_edit_is_seen(pins):
    pins.write_text("node: {version: one}\n", encoding="utf-8")
    stamp = pins.stat()
    assert toolchains.declared()["node"]["version"] == "one"
    pins.write_text("node: {version: two}\n", encoding="utf-8")
    os.utime(pins, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert toolchains.declared()["node"]["version"] == "two"


def test_platform_resolution_is_not_cached(pins, monkeypatch):
    pins.write_text("node:\n  url: linux\n  darwin-arm64: {url: mac}\n", encoding="utf-8")
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "linux-x64")
    assert toolchains.declared()["node"]["url"] == "linux"
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "darwin-arm64")
    assert toolchains.declared()["node"]["url"] == "mac"


def test_installation_changes_are_seen_with_unchanged_pins(pins, monkeypatch, tmp_path):
    pins.write_text("node: {version: '1.2.3', sha256: pinned, url: unused}\n", encoding="utf-8")
    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "tools")
    monkeypatch.setattr(toolchains, "platform_tag", lambda: "linux-x64")
    assert toolchains.node() is None
    home = toolchains.node_home(toolchains.declared()["node"])
    program = home / toolchains.NODE_PROGRAM          # bin/node; node.exe at the top on Windows
    program.parent.mkdir(parents=True, exist_ok=True)
    program.write_text("executable", encoding="utf-8")
    (home / toolchains.MARKER).write_text("pinned\n", encoding="utf-8")
    assert toolchains.node() is not None
    program.unlink()
    assert toolchains.node() is None


@pytest.mark.parametrize("content", ["[broken", "[]", "null", "scalar"])
def test_invalid_or_nonmapping_pins_do_not_reuse_previous_success(pins, content):
    pins.write_text("node: {version: one}\n", encoding="utf-8")
    assert toolchains.declared()
    pins.write_text(content, encoding="utf-8")
    assert toolchains.declared() == {}
    pins.unlink()
    assert toolchains.declared() == {}