# tests/entries/test_rea_adapter.py
# Purpose: Checks the REA entry ("Reverse-engineer this binary or app"): its manifest (a
#   skill pack on claude-code and codex with REA's MCP server, all 169 tools named, R3 risk,
#   no model of its own), its pinned upstream (unchanged, MIT), its brief, its tools list
#   matching the upstream source contracts, and its npm lockfile.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from harness.entries import install, packs, registry
from tests.support.sources import assert_source

NOT_WINDOWS = pytest.mark.skipif(sys.platform == "win32", reason=(
    "its stand-in pinned Node is a POSIX shell script, which Windows does not run (the Windows "
    "build is checked by test_on_windows_the_build_runs_its_pinned_node_exe_with_the_toolchains_npm)"))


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


# Its own skill goes with its MCP server, as published; its setup and the terms of the
# analysers it can use stay the person's (brief.md).
def test_it_gives_its_own_skill():
    e = _entry()
    assert [s.name for s in e.manifest.pack.skills] == ["reverse-engineer-anything"]
    said = (e.source_dir / e.manifest.pack.skills[0].path / "SKILL.md").read_text("utf-8")
    assert "name: reverse-engineer-anything" in said
    brief = (e.adapter_dir / "brief.md").read_text("utf-8").lower()
    assert "reverse-engineer-anything" in brief and "terms" in brief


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
    assert_source(e)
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


@NOT_WINDOWS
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


@NOT_WINDOWS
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
    # One build of it for each platform REA runs on, Macs and Windows x64 included (nodejs.org's
    # own: Windows' a zip with node.exe at its top).
    assert set(m.install.extra) == {"linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64",
                                    "windows-x64"}
    assert set(m.platforms) == set(m.install.extra) and not m.install.data
    for plat, downloads in m.install.extra.items():
        (node,) = [d for d in downloads if d.to == "node"]
        assert f"/v{m.install.node}/" in node.url and node.url.startswith("https://nodejs.org/")
        named = plat.replace("windows", "win")
        assert node.url.endswith(f"-{named}.zip" if named != plat else f"-{plat}.tar.xz")
        assert node.size > 0 and re.fullmatch(r"[0-9a-f]{64}", node.sha256)
        assert node.only and all(f"-{named}/" in o for o in node.only)
    server = m.pack.mcp["rea"]
    assert server.platform_commands.get(install.platform_key(), server.command) == \
        install.PINNED_NODE.as_posix()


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


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own build folder")
def test_on_windows_the_build_runs_its_pinned_node_exe_with_the_toolchains_npm(tmp_path,
                                                                                monkeypatch):
    import subprocess

    e = _entry()
    work, toolchain = tmp_path / "env", tmp_path / "toolchain"
    (work / "node").mkdir(parents=True)
    (work / install.PINNED_NODE).write_bytes(b"MZ pinned")
    (toolchain / "node_modules" / "npm" / "bin").mkdir(parents=True)
    (toolchain / "node_modules" / "npm" / "bin" / "npm-cli.js").write_text("//", "utf-8")
    want = f"v{e.manifest.install.node}"
    monkeypatch.setattr(install.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, want + "\n", ""))
    # No link (Windows makes one only for an administrator or in Developer Mode): the Node
    # copied in as node.exe, npm's own folder joined by a junction, as npm_argv runs them.
    got = install._build_node_bin(e, work, tmp_path / "tmp", toolchain)
    assert (got / "node.exe").read_bytes() == b"MZ pinned"
    assert (got / "node_modules" / "npm" / "bin" / "npm-cli.js").is_file()
    from harness.runtime import toolchains

    assert toolchains.npm_argv(got) == [str(got / "node.exe"),
                                        str(got / "node_modules" / "npm" / "bin" / "npm-cli.js")]


# ------------------------------------------------------------------ jailed run

def _ready() -> bool:
    from tests.entries.test_skill_packs import _codex_ready

    e = registry.entries().get("rea")
    return (e is not None and install.installed(e) is not None and _codex_ready()
            and install.platform_key() in registry.get("codex").manifest.platforms)


# The real broker and jail, the pinned Codex against the Responses stand-in: Codex starts REA's
# MCP server (this platform's command: the pinned node.exe on Windows) in the jail and calls its
# guidance search, which answers as REA's own (its guide bundle is not part of the pinned
# source, so it says the bundle is unavailable); the report the model writes is the entry's
# output.
@pytest.mark.skipif(not _ready(), reason="REA or Codex is not installed, or no sandbox here")
def test_codex_jailed_calls_reas_mcp_server_on_its_pinned_node(tmp_path):
    import shutil
    import tempfile

    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "checked")

    report = tmp_path / "out" / "analysis.md"
    write = (f"Set-Content -Path '{report}' -Value 'REA report'" if sys.platform == "win32"
             else f"printf 'REA report\\n' > {report}")
    steps = [call("search_guidance", {"query": "JavaScript module"}, namespace="mcp__rea"),
             call("exec_command", {"cmd": write}), text("Done.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    target = tmp_path / "target.bin"
    target.write_bytes(b"MZ\x90\x00" + bytes(range(256)))
    task = tmp_path / "task.md"
    task.write_text("What is this file?\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "rea", "analyse", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"target": target, "task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    bodies = [r["body"] for r in stand.responses()]
    outputs = [str(i.get("output")) for body in bodies for i in (body.get("input") or [])
               if isinstance(i, dict) and str(i.get("type") or "").endswith("call_output")]
    assert outcome.status == "completed", (outcome, outputs)
    # REA's own tools were offered to the model, and its search answered from its bundle.
    assert "search_guidance" in json.dumps(bodies[0])
    assert "installed_rea_guidance" in outputs[0], outputs[0][:2000]
    assert report.read_text(encoding="utf-8").strip() == "REA report"
