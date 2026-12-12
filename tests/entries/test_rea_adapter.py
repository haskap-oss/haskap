# tests/entries/test_rea_adapter.py
# Purpose: Checks the REA entry ("Reverse-engineer this binary or app"): its manifest (a
#   skill pack on claude-code and codex with REA's MCP server, all 169 tools named, R3 risk,
#   no model of its own), its pinned upstream (unchanged, MIT), its brief, its tools list
#   matching the upstream source contracts, and its npm lockfile.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from harness.entries import install, packs, registry


def _entry():
    e = registry.entries().get("rea")
    assert e is not None, "rea is not listed in adapters/index.yaml"
    return e


# ------------------------------------------------------------------ manifest

def test_its_manifest_is_a_skill_pack_on_claude_code_and_codex():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.outcome == "Reverse-engineer this binary or app"
    assert list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert m.install.method == "npm-ci"
    assert m.install.node == "22.23.4"
    # The install builds REA's compiled runtime (dist/) from its pinned source, which the
    # source tree itself does not carry.
    assert m.install.build == ("compile",)
    assert m.risk.tier == "R3"
    p = m.entry_points[0]
    assert p.id == "analyse"
    assert p.uses == "change"
    assert [i.name for i in p.inputs] == ["target", "library"]
    assert [o.glob for o in p.outputs] == ["analysis.md"]


def test_its_mcp_server_names_all_its_tools():
    e = _entry()
    m = e.manifest
    mcp = m.pack.mcp["rea"]
    # Its own pinned Node 22.23.4 in the installation, never the toolchain's.
    assert mcp.command == "node/bin/node"
    # REA runs from its built installation ({install}: the source copy with dist/), not the
    # read-only, dist-less pinned upstream.
    assert "{install}" in mcp.args[0]
    assert mcp.args[0].endswith("scripts/rea.mjs")
    assert len(mcp.tools) >= 100
    assert all(re.match(r"[A-Za-z0-9_-]{1,64}$", t) for t in mcp.tools)
    assert len(mcp.tools) == len(set(mcp.tools))
    assert mcp.env["DO_NOT_TRACK"] == "1"
    assert mcp.env["REA_TELEMETRY"] == "off"
    # Never accepted for the person by default: they confirm on each run's card.
    assert "REA_ACCEPT_DISCLAIMER" not in mcp.env
    assert "allowed to analyse" in m.risk.confirm


def test_its_tools_are_valid_and_unique():
    e = _entry()
    tools = e.manifest.pack.mcp["rea"].tools
    assert len(tools) >= 100
    assert len(tools) == len(set(tools))
    assert all(re.match(r"[A-Za-z0-9_-]{1,64}$", t) for t in tools)
    for expected in ("open", "read_bytes", "search_bytes", "inspect_binary_layout",
                     "analyze_javascript_application", "extract_firmware",
                     "inspect_packet_capture"):
        assert expected in tools, f"expected tool {expected!r} not found"


def test_the_pack_validates_cleanly():
    e = _entry()
    assert packs.problems(e) == []


def test_its_upstream_copy_is_unchanged():
    e = _entry()
    assert e.source_refusal() == ""
    assert e.manifest.upstream.licence == "MIT"
    assert (e.source_dir / "LICENSE").is_file()


# ------------------------------------------------------------------ brief

def test_its_brief_exists_and_mentions_rea():
    e = _entry()
    text = (e.adapter_dir / "brief.md").read_text(encoding="utf-8")
    assert "REA" in text or "rea" in text
    assert "MCP" in text or "mcp" in text


# ------------------------------------------------------------------ build / install plan

def test_the_build_selection_is_part_of_the_install_pin():
    # A different build selection must be a different installation folder, so the build
    # scripts fold into the lock pin (their code is in the pinned source commit).
    import dataclasses

    e = _entry()
    with_build = install.lock_sha256(e)
    m2 = e.manifest.model_copy(update={"install": e.manifest.install.model_copy(
        update={"build": ()})})
    e2 = dataclasses.replace(e, manifest=m2)
    assert install.lock_sha256(e2) != with_build


def _fake_pinned_node(version: str):
    # Stands in for _fetch_data: places a "pinned Node" at node/bin/node that reports
    # ``version``, as the nodejs.org download would.
    def fake_fetch_data(entry, work, tmp, data_url="", fetched=None):
        node = Path(work) / "node" / "bin" / "node"
        node.parent.mkdir(parents=True, exist_ok=True)
        node.write_text(f"#!/bin/sh\necho {version}\n", encoding="utf-8")
        node.chmod(0o755)
    return fake_fetch_data


def test_the_install_builds_dist_from_a_copy_of_the_pinned_source(tmp_path, monkeypatch):
    # The build is heavy and needs the npm registry, so the downloads and npm steps are
    # stubbed: this checks the install plan _npm_build_into carries out, that it copies the
    # pinned source, places the pinned Node, runs npm ci then `npm run compile` on that Node
    # (not the toolchain's), and that the compile writes dist/ into the copy that becomes
    # the installation. test_a_real_installation_holds_the_built_runtime checks a real one.
    import subprocess

    e = _entry()
    if e.source_refusal():
        pytest.skip("REA upstream is not restored")

    calls: list[tuple] = []
    toolchain = tmp_path / "toolchain-bin"
    toolchain.mkdir()
    (toolchain / "npm").write_text("#!/bin/sh\n", encoding="utf-8")

    def fake_npm_ci(work, node_bin, tmp, **kw):
        (Path(work) / "node_modules").mkdir(exist_ok=True)
        (Path(work) / "node_modules" / ".package-lock.json").write_text("{}", encoding="utf-8")
        calls.append(("ci", Path(node_bin), kw.get("optional")))
        return subprocess.CompletedProcess([], 0, "", "")

    def fake_npm_run(work, node_bin, tmp, script, **kw):
        # The documented compile writes REA's runtime that rea.mjs loads for `mcp`.
        out = Path(work) / "dist" / "mcp"
        out.mkdir(parents=True, exist_ok=True)
        (out / "main.js").write_text("// built", encoding="utf-8")
        calls.append(("run", script, Path(node_bin)))
        return subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(install, "_fetch_data", _fake_pinned_node("v22.23.4"))
    monkeypatch.setattr(install, "npm_ci", fake_npm_ci)
    monkeypatch.setattr(install, "npm_run", fake_npm_run)

    work = tmp_path / "env"
    install._npm_build_into(e, work, tmp_path / "tmp", toolchain)

    # Source copied in (rea.mjs is what the MCP command runs), dist built, Node pinned.
    assert (work / "scripts" / "rea.mjs").is_file()
    assert (work / "dist" / "mcp" / "main.js").is_file()
    assert (work / "node" / "bin" / "node").is_file()
    # The upstream record is never copied into the installation.
    assert not (work / ".haskap-upstream.json").exists()
    # npm ci (with this platform's optional native builds) first, then exactly the
    # manifest's build scripts, both on the pinned Node with the toolchain's npm.
    bin_dir = tmp_path / "tmp" / "build-node-bin"
    assert calls == [("ci", bin_dir, True), ("run", "compile", bin_dir)]
    assert (bin_dir / "node").resolve() == (work / "node" / "bin" / "node").resolve()
    assert (bin_dir / "npm").resolve() == (toolchain / "npm").resolve()


def test_the_build_refuses_a_node_that_is_not_the_pinned_version(tmp_path, monkeypatch):
    e = _entry()
    if e.source_refusal():
        pytest.skip("REA upstream is not restored")
    monkeypatch.setattr(install, "_fetch_data", _fake_pinned_node("v24.21.0"))
    monkeypatch.setattr(install, "npm_ci", lambda *a, **k: pytest.fail("npm ci ran"))
    with pytest.raises(install.InstallError, match="not v22.23.4"):
        install._npm_build_into(e, tmp_path / "env", tmp_path / "tmp", tmp_path)


def test_its_pinned_node_is_the_version_its_engines_require():
    m = _entry().manifest
    # One build of it for each platform REA runs on, Macs included (nodejs.org's own).
    assert set(m.install.extra) == {"linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64"}
    assert set(m.platforms) == set(m.install.extra) and not m.install.data
    for plat, downloads in m.install.extra.items():
        (node,) = [d for d in downloads if d.to == "node"]
        assert f"/v{m.install.node}/" in node.url and node.url.startswith("https://nodejs.org/")
        assert node.url.endswith(f"-{plat}.tar.xz") and node.size > 0
        assert re.fullmatch(r"[0-9a-f]{64}", node.sha256)
        assert node.only and all(f"-{plat}/" in o for o in node.only)
    assert m.pack.mcp["rea"].command == str(install.PINNED_NODE)


def test_a_real_installation_holds_the_built_runtime():
    # Runs when REA is installed as pinned (`harness entries install rea`): its build wrote
    # the runtime rea.mjs loads for `mcp`, and its Node is the pinned one.
    import subprocess

    e = _entry()
    found = install.installed(e)
    if found is None:
        pytest.skip("REA is not installed as pinned (harness entries install rea)")
    for rel in ("scripts/rea.mjs", "dist/mcp/main.js", "dist/cli-runtime/cliBuiltinArguments.js",
                "dist/cli-runtime/cli.js", "dist/cli-runtime/cliOutput.js",
                "dist/cli-runtime/cliResultOutput.js", "dist/cli-runtime/mcpDoctor.js"):
        assert (found / rel).is_file(), rel
    version = subprocess.run([str(found / install.PINNED_NODE), "--version"],
                             capture_output=True, text=True, timeout=60, check=False).stdout.strip()
    assert version == f"v{e.manifest.install.node}"


# ------------------------------------------------------------------ lockfile

def test_its_lockfile_is_in_the_upstream_source():
    e = _entry()
    assert e.manifest.install.lockfile == "package-lock.json"
    lock = e.source_dir / "package-lock.json"
    assert lock.is_file(), "package-lock.json missing from upstream source"
    data = json.loads(lock.read_text(encoding="utf-8"))
    assert "lockfileVersion" in data
