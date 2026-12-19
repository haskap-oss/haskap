# tests/installation/test_shown_versions.py
# Purpose: Checks that every version Haskap shows a person is the one it pins: the model
#   clients' version lines (the Connect pop-ups and Settings, Models), the setup check's
#   toolchain rows, each catalog entry's pinned version (its card and page, its upstream
#   record and docs/guides/entries.md), the clients named in docs/models/providers.md, and Haskap's own
#   version in the desktop app and pyproject.toml.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

import harness
from harness.runtime import toolchains

ROOT = Path(__file__).resolve().parents[2]

# Each connection with a CLI of its own: the toolchain key it runs and the tool it names.
ROUTES = {"claude-code": ("claude_code", "Claude Code CLI"),
          "glm-coding": ("claude_code", "Claude Code CLI"),
          "chatgpt": ("codex", "Codex CLI"),
          "kimi-code": ("kimi_code", "Kimi Code CLI"),
          "copilot": ("copilot", "GitHub Copilot CLI")}


# Makes a toolchains folder holding every declared client as installed (its expected file and
# a marker equal to its pin, as harness.runtime.toolchain_install leaves them), and points
# HASKAP_TOOLCHAINS at it. No stand-in CLI is named, so the real lookups answer.
@pytest.fixture
def installed(tmp_path, monkeypatch):
    for name in ("HASKAP_KIMI_CLI", "HASKAP_COPILOT_CLI", "HASKAP_NATIVE_DESKTOP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path))
    d = toolchains.declared()
    for key, (name, _check) in toolchains._checks().items():
        decl = d[key]
        home = tmp_path / name
        rel = {"node": toolchains.NODE_PROGRAM, "kimi_code": decl.get("entry", "")}.get(key, decl.get("binary"))
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text("", encoding="utf-8")
        marker = (decl["lockfile_sha256"] if key == "kimi_code"
                  else toolchains.package_marker(decl))
        (home / toolchains.MARKER).write_text(marker, encoding="utf-8")
    return d


# Checks that each Connect pop-up's version line ("Kimi Code CLI 2.1.1") names the version
# config/toolchains.yaml pins, read through the same code the providers listing uses.
# (GitHub Copilot's CLI is not built for Windows in Haskap yet: config/toolchains.yaml pins none.)
@pytest.mark.parametrize("route", [
    pytest.param(r, marks=pytest.mark.skipif(
        sys.platform == "win32" and r == "copilot",
        reason="config/toolchains.yaml pins no Windows build of GitHub Copilot's CLI "
               "(its runtime's bridge has no Windows form yet)"))
    for r in sorted(ROUTES)])
def test_each_connect_pop_up_shows_the_pinned_cli_version(installed, route):
    from harness.providers import connections

    key, tool = ROUTES[route]
    pinned = installed[key]["version"]
    assert pinned, key
    assert connections._installed(route) is True, route
    assert connections._cli(route) == {"tool": tool, "version": pinned}


# Checks that the setup check's toolchain rows (Settings, System, Tools and ./setup.sh check)
# name and carry the pinned versions.
def test_the_setup_check_shows_the_pinned_toolchain_versions(installed):
    from harness import install

    for cid, key in (("node", "node"), ("codex", "codex"), ("kimi-code", "kimi_code"),
                     ("claude-code", "claude_code"), ("copilot", "copilot")):
        c = install._toolchain(cid)
        pinned = installed[key]["version"]
        assert c.version == pinned and c.name.endswith(" " + pinned), (cid, c.name, pinned)


# Reads every catalog entry's card as GET /api/catalog serves it, with its manifest.
def _catalog():
    from harness.ui import entries_routes

    good, bad = entries_routes._entries()
    assert not bad, bad
    cards = {c["id"]: c for c in entries_routes.catalog()["entries"]}
    return good, cards


# Checks that every entry's card shows its manifest's tag (or, with no tag, its commit), that
# its upstream record (catalog_upstream/, nonfree_upstream/ .haskap-upstream.json) pins the
# same tag and commit, and that the page shows the same version as the card.
def test_every_catalog_entry_shows_its_manifest_s_pinned_version():
    from harness.ui import entries_routes

    good, cards = _catalog()
    for eid, e in good.items():
        up = e.manifest.upstream
        shown = cards[eid]["credit"]
        assert shown["version"] == (up.tag or up.commit[:12]), eid
        assert (shown["tag"], shown["commit"]) == (up.tag, up.commit), eid
        path = getattr(e.manifest.source, "path", "") if e.manifest.source else ""
        record = ROOT / path / ".haskap-upstream.json" if path else None
        if record is not None and record.is_file():
            rec = json.loads(record.read_text(encoding="utf-8"))
            assert (rec.get("tag") or "") == (up.tag or ""), (eid, rec.get("tag"), up.tag)
            if rec.get("commit"):
                assert rec["commit"] == up.commit, eid
    status, page = entries_routes.entry_page("hermes-agent")
    assert status == 200 and page["credit"]["version"] == cards["hermes-agent"]["credit"]["version"]


# Checks that each row of docs/guides/entries.md's table names its entry's pinned version: its tag
# (with or without a leading "v" or a "<name>-" prefix) or its short commit.
def test_docs_entries_table_names_the_pinned_versions():
    import yaml

    by_repo: dict[str, set[str]] = {}
    # Every manifest, listed in the catalog or kept unlisted (the table names both).
    for path in sorted((ROOT / "adapters").glob("*/manifest.yaml")):
        up = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("upstream") or {}
        if up.get("repo"):
            by_repo.setdefault(up["repo"].rstrip("/").lower(), set()).add(
                str(up.get("tag") or "") or str(up.get("commit") or "")[:7])
    stale = []
    for line in (ROOT / "docs" / "guides" / "entries.md").read_text(encoding="utf-8").splitlines():
        m = re.match(r"\| \[[^\]]+\]\((https://[^)]+)\) ?([^|]*?) ?\|", line)
        if not m or m.group(1).rstrip("/").lower() not in by_repo:
            continue
        said = m.group(2)
        forms = {f for w in by_repo[m.group(1).rstrip("/").lower()]
                 for f in (w, w.lstrip("v"), re.sub(r"^[a-z-]+-v?", "", w))}
        if not any(f and f in said for f in forms):
            stale.append((m.group(1), said, sorted(by_repo[m.group(1).rstrip("/").lower()])))
    assert not stale, stale


# Checks that docs/models/providers.md's table names the pinned client of each subscription route.
def test_docs_providers_table_names_the_pinned_clients():
    d = toolchains.declared()
    text = (ROOT / "docs" / "models" / "providers.md").read_text(encoding="utf-8")
    rows = {"Claude subscription": f"Claude Code {d['claude_code']['version']}",
            "GLM Coding Plan": f"Claude Code {d['claude_code']['version']}",
            "ChatGPT plan": f"Codex {d['codex']['version']}",
            "Kimi Code": f"Kimi Code CLI {d['kimi_code']['version']}"}
    for plan, client in rows.items():
        row = next(x for x in text.splitlines() if x.startswith("|") and f"| {plan} |" in x)
        assert f"| {client} |" in row, (plan, row)


# Checks that Haskap's own version agrees everywhere it is shown: pyproject.toml's (harness's
# __version__) and the desktop app's package.json.
def test_haskap_s_own_version_agrees_everywhere():
    label = harness.VERSION_LABEL
    pkg = json.loads((ROOT / "desktop" / "electron" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == label


# Checks that the Mac install hints name the Mac app's own pins (read from them, not copied).
def test_mac_install_hints_name_the_mac_pins():
    from harness.subscription import native_claude, native_codex
    from harness.ui import platform_text

    assert f"Claude Code {native_claude.SUPPORTED_VERSION} " in platform_text.INSTALL["claude-code"][1]
    assert f"Codex {native_codex.VERSION} " in platform_text.INSTALL["codex"][1]
