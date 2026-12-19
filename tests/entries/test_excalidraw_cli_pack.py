# tests/entries/test_excalidraw_cli_pack.py
# Purpose: Checks the Excalidraw entry ("Draw an editable diagram"): a pack giving its host the
#   Excalidraw team's own CLI (MIT) at its npm release 0.3.0, installed by npm ci from its
#   lockfile (every package open source, by its integrity hash), with the pinned Chrome and
#   Node, and no setting of Haskap's; and, where it is installed with Codex, the real jail
#   against a stand-in model: Codex writes Mermaid, the CLI turns it into an editable
#   .excalidraw scene and renders it to SVG and PNG in the pinned Chrome, offline.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py
#   excalidraw-cli claude-code/<model> draw.

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry
from tests.entries.test_pr_agent_adapter import OPEN
from tests.support.sources import assert_source


def _entry() -> registry.Entry:
    e = registry.get("excalidraw-cli")
    assert e is not None, "excalidraw-cli is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_cli():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "d1e716f1aef2c2417772366b3869bbaee7b385c6"
    assert m.upstream.licence == "MIT"
    assert_source(e)
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert m.install.method == "npm-ci" and m.compute.machine is True
    assert set(m.pack.tools) == {"excalidraw"}
    # Its pinned Node and Chrome Headless Shell are each platform's own (Windows' .exe files).
    assert set(m.pack.platform_tools) == set(m.platforms) and all(
        {"node", "chromium"} <= set(t) for t in m.pack.platform_tools.values())
    assert set(m.pack.env) == {"EXCALIDRAW_NO_UPDATE_NOTIFIER", "NO_UPDATE_NOTIFIER"}
    if install.installed(e) is None:
        pytest.skip("Excalidraw's tools are not installed here")
    out = Path("/out")   # (on Windows \out)
    text = packs.brief(e, out)
    fonts = install.installed(e) / "excalidraw-fonts" if install.installed(e) else None
    assert f"{out.as_posix()}/diagram.excalidraw" in text and "--fonts-url " in text
    assert "excalidraw-fonts/" in text
    # Its per-frame export (excalidraw render --all-frames / --frame-id), written to frames/,
    # as a draw output: a deck's slides, or one frame of a drawing a person gave in their Library.
    assert "--all-frames" in text and "--frame-id" in text and "/out/frames/" in text
    draw = next(p for p in m.entry_points if p.id == "draw")
    assert any(o.name == "frames" and o.glob == "frames/*" and not o.required
               for o in draw.outputs)
    if fonts is not None:
        assert len(list((fonts / "fonts" / "Xiaolai").glob("*.woff2"))) > 100
    # Its Excalidraw+ features on the person's own key, api.excalidraw.com its one host.
    assert "EXCALIDRAW_API_KEY" in text and "Never print or copy the key" in text
    assert e.manifest.network.hosts == ("api.excalidraw.com",)
    assert e.manifest.accounts == ("excalidraw-plus",)


def test_its_lockfile_pins_only_open_source_packages():
    lock = json.loads((_entry().adapter_dir / "package-lock.json").read_text(encoding="utf-8"))
    pkgs = {k: v for k, v in lock["packages"].items() if k}
    assert pkgs["node_modules/@excalidraw/cli"]["version"] == "0.3.0"
    assert all(v.get("integrity", "").startswith("sha512-") for v in pkgs.values())
    assert [k for k, v in pkgs.items() if not OPEN.search(v.get("license", ""))] == []


# Returns: Whether Codex, the host its real run is driven by, runs on this computer (not on
#   Windows yet: its manifest names no Windows build).
def _codex_runs_here() -> bool:
    from harness.entries import support

    return support.refusal(registry.get("codex").manifest, "api_key") == ""


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return (install.installed(registry.get("excalidraw-cli")) is not None
            and toolchains.codex() is not None and _codex_runs_here() and _bwrap_works())


@pytest.mark.skipif(not _ready(), reason="Excalidraw, Codex (here) or the sandbox is missing")
def test_codex_draws_an_editable_diagram_in_the_jail(tmp_path):
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "out"
    fonts = install.installed(_entry()) / "excalidraw-fonts"
    cmd = ("printf 'flowchart LR\\n  A[Pick berries] --> B{Ripe?}\\n  B -->|yes| C[Make jam 果酱]\\n"
           "  B -->|no| A\\n' > diagram.mmd && "
           f"excalidraw mermaid diagram.mmd --out {out}/diagram.excalidraw && "
           f"excalidraw render {out}/diagram.excalidraw --out {out}/diagram.svg "
           f"--fonts-url {fonts}/ && "
           f"excalidraw render {out}/diagram.excalidraw --out {out}/diagram.png "
           f"--fonts-url {fonts}/ && echo ok")
    steps = [call("exec_command", {"cmd": cmd}), text("Done: a berry-picking flowchart.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Draw how we decide when to make jam.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "excalidraw-cli", "draw", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    scene = json.loads((out / "diagram.excalidraw").read_text(encoding="utf-8"))
    assert scene["type"] == "excalidraw" and len(scene["elements"]) > 5
    assert any("Make jam" in (el.get("text") or "") for el in scene["elements"])
    svg = (out / "diagram.svg").read_text(encoding="utf-8")
    assert svg.startswith("<svg") and "svg-source:excalidraw" in svg
    # Its Chinese label is drawn in Excalidraw's own CJK font, read from the installation.
    assert "Xiaolai" in svg
    assert artifacts.check_file("image", out / "diagram.png") == ""
    assert any("excalidraw mermaid" in c for c in Checker.asked)
    assert_source(_entry())
