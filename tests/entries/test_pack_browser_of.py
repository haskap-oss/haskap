# tests/entries/test_pack_browser_of.py
# Purpose: Checks a skill pack's browser given to its host's run (harness.entries.run
#   _browser_of): it gets the working copy as its upload folder and, for a pack keeping a home
#   (Scientific Skills' fictiv and ginkgo ordering), its kept sign-in profile there.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from harness.entries import contract, homes, registry
from harness.entries import run as entry_run
from harness.runtime import proxy


def test_a_packs_browser_gets_the_working_copy_and_its_kept_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "homes" / i)
    host = registry.get("claude-code").manifest
    plan = contract.LaunchPlan(argv=("/bin/true",), env={}, chdir=tmp_path)
    ws = tmp_path / "ws"
    got = entry_run._browser_of(host, registry.get("scientific-skills"),
                                SimpleNamespace(run_dir=str(tmp_path)), tmp_path / "s", plan,
                                proxy.ProxyState({}, generations={}), lambda e: None,
                                "scientific-skills", workspace=ws)
    assert got.request["uploads"] == [str(ws)]
    assert got.request["profile"] == str(tmp_path / "homes" / "scientific-skills" /
                                         "browser-profiles" / "sign-in")
    # A pack without a home (Browser Use MCP): the working copy, no kept profile.
    got = entry_run._browser_of(host, registry.get("browser-use-mcp"),
                                SimpleNamespace(run_dir=str(tmp_path)), tmp_path / "s", plan,
                                proxy.ProxyState({}, generations={}), lambda e: None,
                                "browser-use-mcp", workspace=ws)
    assert got.request["uploads"] == [str(ws)] and "profile" not in got.request
