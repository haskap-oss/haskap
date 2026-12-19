# tests/entries/test_penpot_pack.py
# Purpose: Checks the Penpot entry ("Design a screen, post or flyer"): a pack giving its host a
#   real Penpot 2.19.2 (MPL-2.0) of its own for the run, started from Penpot's official images
#   (and its compose's PostgreSQL and Valkey) pinned by digest as a service stack on a private
#   network, driven through Penpot's own MCP server behind Haskap's gate:
#   * its pin, its images and their compose, its stack's settings (Google Fonts and its
#     templates its only way out, through the run's gate; no telemetry; every address the
#     stack's own), the setup and export steps reaching only the
#     stack's own loopback, and the MCP tools it offers being exactly those Penpot's server
#     offers in its multi-user mode (none of which reads or writes a file);
#   * its brief and its graph;
#   * where the images and Codex are installed, the real stack and jail: the pinned Codex
#     against a stand-in model calls Penpot's execute_code through the bridge and the gate;
#     the design it builds is in the open file, the code Haskap refuses never reaches Penpot,
#     and when it finishes Penpot's own exporter exports the board as PNG, SVG and PDF and the
#     file as .penpot into the outputs, and the stack is torn down.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py penpot
#   claude-code/<model> design.

from __future__ import annotations

import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import ClassVar

import pytest
import yaml

from harness.entries import broker, packs, registry
from harness.runtime import container
from tests.support.sources import assert_source

NOT_WINDOWS = pytest.mark.skipif(sys.platform == "win32", reason=(
    "Penpot runs only on Linux (its manifest names no Windows platform), so its brief "
    "names the jail's paths"))


def _entry() -> registry.Entry:
    e = registry.get("penpot")
    assert e is not None, "penpot is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_release_and_images():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "909a29cf50d180b7d4fbe4bd73746cb8604c68d8"
    assert m.upstream.tag == "2.19.2"
    assert m.upstream.licence == "MPL-2.0"
    assert_source(e)
    assert (e.source_dir / "LICENSE").read_text(encoding="utf-8").startswith("Mozilla Public License")
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert (m.shelf, m.group) == ("content", "design-copy")
    assert m.install.method == "none" and m.sandbox.needs == ("service-stack",)
    st = m.sandbox.stack
    tags = {i.ref: i.tag for i in st.images}
    assert tags == {"docker.io/penpotapp/frontend": "2.19.2",
                    "docker.io/penpotapp/backend": "2.19.2",
                    "docker.io/penpotapp/exporter": "2.19.2",
                    "docker.io/penpotapp/mcp": "2.19.2",
                    "docker.io/postgres": "15.20", "docker.io/valkey/valkey": "8.1.11"}
    assert all(re.fullmatch(r"sha256:[0-9a-f]{64}", i.digest) for i in st.images)


# Its images are its compose's services' (docker/images/docker-compose.yaml at the tag), the
# same majors of PostgreSQL and Valkey; the admin console (instance administration, not
# design) and Mailpit (mail it never sends here) are not started.
def test_its_stack_is_its_composes_services():
    compose = yaml.safe_load((_entry().source_dir / "docker" / "images"
                              / "docker-compose.yaml").read_text(encoding="utf-8"))
    images = {s["image"].split(":")[0].strip('"') for s in compose["services"].values()}
    assert {"penpotapp/frontend", "penpotapp/backend", "penpotapp/exporter", "penpotapp/mcp",
            "postgres", "valkey/valkey"} <= images
    assert compose["services"]["penpot-postgres"]["image"] == "postgres:15"
    assert compose["services"]["penpot-valkey"]["image"] == "valkey/valkey:8.1"
    st = _entry().manifest.sandbox.stack
    assert [s.name for s in st.steps] == ["postgres", "valkey", "backend", "exporter", "mcp",
                                          "frontend", "setup", "workspace"]
    assert [s.name for s in st.end] == ["export"]


def test_its_stack_reaches_its_fonts_and_templates_alone():
    m = _entry().manifest
    st = m.sandbox.stack
    steps = {s.name: s for s in (*st.steps, *st.end)}
    # Its one way out: the hosts its frontend's own proxy fetches from (its nginx external
    # locations), through the run's gate, every connection recorded.
    assert st.egress and m.network.hosts == ("fonts.googleapis.com", "fonts.gstatic.com",
                                             "raw.githubusercontent.com")
    locations = (_entry().source_dir / "docker/images/files/nginx-external-locations.conf")
    assert set(re.findall(r"proxy_pass https://([a-z.]+)", locations.read_text(encoding="utf-8"))) == set(
        m.network.hosts)
    for name in ("backend", "exporter", "frontend"):
        flags = steps[name].env["PENPOT_FLAGS"].split()
        # Every feature on: its Google Fonts catalogue and its dashboard's templates.
        assert "enable-mcp" in flags and not {
            "enable-air-gapped-conf", "disable-google-fonts-provider",
            "disable-dashboard-templates-section"} & set(flags)
        assert steps[name].env["PENPOT_PUBLIC_URI"] == "http://localhost:8080"
    assert steps["backend"].env["PENPOT_TELEMETRY_ENABLED"] == "false"
    assert steps["backend"].env["PENPOT_SECRET_KEY"] == "{secret}"
    # Its MCP server as its image runs it: multi-user mode.
    assert steps["mcp"].argv == ("node", "index.js", "--multi-user")
    # Haskap's own steps reach only the stack's loopback.
    for f in (_entry().adapter_dir / "shim").glob("*.mjs"):
        for url in re.findall(r"https?://[A-Za-z0-9][A-Za-z0-9.:-]*", f.read_text(encoding="utf-8")):
            assert url in ("http://127.0.0.1:8080", "http://localhost:8080"), (f.name, url)


# The tools offered are exactly those Penpot's MCP server registers in multi-user mode (its
# filesystem and developer tools are never registered there).
def test_it_offers_exactly_the_tools_of_penpots_server():
    src = _entry().source_dir / "mcp" / "packages" / "server" / "src"
    server = (src / "PenpotMcpServer.ts").read_text(encoding="utf-8")
    always = re.search(r"const toolInstances: Tool<any>\[\] = \[(.*?)\];", server, re.DOTALL)
    classes = re.findall(r"new (\w+)\(", always.group(1))
    names = {re.search(r'getToolName\(\): string \{\s*return "(\w+)"',
                       (src / "tools" / f"{c}.ts").read_text(encoding="utf-8")).group(1) for c in classes}
    mcp = _entry().manifest.sandbox.stack.mcp
    assert set(mcp.tools) == names == {"execute_code", "high_level_overview",
                                       "penpot_api_info", "export_shape"}
    assert "isFileSystemAccessEnabled()) {\n            toolInstances.push(new ImportImageTool" \
        in server
    assert mcp.code_tools == {"execute_code": "code"} and mcp.token_param == "userToken"


@NOT_WINDOWS
def test_its_brief_says_how_to_design_and_where_the_exports_go():
    e = _entry()
    text = packs.brief(e, Path("/out"), None, e.manifest.entry_points[0])
    assert "high_level_overview" in text and "execute_code" in text
    assert "export_shape" in text and "/out" in text and ".penpot" in text
    assert "sourcesanspro" in text and "uploadMediaData" in text
    assert f"{e.source_dir.as_posix()}/mcp" in text
    assert "<!--" not in text


def test_its_graph_is_drawn():
    g = _entry().manifest.graph
    assert g is not None
    ids = [s.id for r in g.rows for s in r.steps]
    assert ids == ["penpot", "overview", "designer", "look", "png", "svg", "pdf", "file"]


# ------------------------------------------------------------------ the real stack, jailed

def _ready() -> bool:
    from harness.runtime import memory_limit, toolchains
    from tests.entries.test_run_entry import _bwrap_works

    st = _entry().manifest.sandbox.stack
    return (toolchains.codex() is not None and _bwrap_works() and not container.problem()
            and not memory_limit.problem()
            and all(container.installed(container.pin_of(i)) is not None for i in st.images))


class Checker:
    asked: ClassVar[list[str]] = []

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        Checker.asked.append(action.command)
        ok = "forbidden" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "not this one")


BUILD = """const b = penpot.createBoard();
b.name = "Launch Post";
b.resize(1080, 1080);
b.fills = [{ fillColor: "#1E2A78" }];
const t = penpot.createText("Launch day");
t.fontSize = "96";
t.fills = [{ fillColor: "#FFFFFF" }];
b.appendChild(t);
t.x = b.x + 100;
t.y = b.y + 400;
return b.name;"""


# Here, and on a machine (this computer through harness.entries.remote's LocalTransport): there
# its stack and its MCP gate are the machine's own, its images found in the pack's own store
# there (seeded with this computer's copies: a pull through the pull gate home is
# tests/entries/test_remote_entry's), its egress the gate here through the tunnel home, its
# exports in the machine's copy of the outputs folder, which comes home with the rest.
@pytest.mark.skipif(not _ready(), reason="Penpot's images, Codex, bubblewrap or a memory "
                                         "limit is missing")
@pytest.mark.parametrize("where", ["here", "machine"])
def test_codex_designs_in_its_own_penpot_and_penpot_exports_it(tmp_path, monkeypatch, where):
    import socket

    from harness.entries import kinds as artifacts
    from harness.entries import remote
    from harness.entries import run as entry_run
    from harness.runtime import browser_gate, proxy
    from tests.support.standin_responses import Responses, call, text

    # Its way out's names, answered offline (TEST-NET-3 addresses), and any other refused:
    # its frontend looks its upstreams up when it starts.
    hosts = _entry().manifest.network.hosts
    monkeypatch.setattr(browser_gate, "vetted", lambda name, port, local=False: (
        ([(socket.AF_INET, ("203.0.113.9", port))], "") if name in hosts
        else ([], "not one of its hosts")))
    out = tmp_path / "out"
    steps = [call("execute_code", {"code": BUILD}, namespace="mcp__penpot"),
             call("execute_code", {"code": "return 'forbidden';"}, namespace="mcp__penpot"),
             text("Done: one square post.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Design a square launch post.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir="/tmp"))
    rroot = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp"))
    on = {}
    if where == "machine":
        from harness.entries import remote_agent
        from harness.runtime import container

        if not remote_agent._scope_works()[0]:
            pytest.skip("no systemd user scope can be made here")
        store = rroot / "container-images" / "penpot"
        store.mkdir(parents=True)
        for img in _entry().manifest.sandbox.stack.images:
            (store / img.digest.removeprefix("sha256:")).symlink_to(
                container.image_dir(container.pin_of(img)))
        monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
        on = {"machine": "m1"}
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path], machines=lambda _mid: remote.LocalTransport(),
                      remote_root=str(rroot)).start()
    Checker.asked = []
    events = []
    try:
        outcome = entry_run.run_entry(
            "penpot", "design", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=out, scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, on_event=events.append,
            **on)
        # On a machine its installation was shipped there and its run's folder is gone.
        ran_there = (rroot / "trees").is_dir() and not any((rroot / "runs").iterdir())
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
        shutil.rmtree(rroot, ignore_errors=True)
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert outcome.status == "completed", (outcome.detail[-3000:], results[-2:])
    assert ran_there == (where == "machine")
    assert "Launch Post" in str(results[0].get("output"))
    assert "Haskap's safety check did not allow this code" in str(results[-1].get("output"))
    # Haskap saw both pieces of code first, as the JavaScript they are.
    assert [c.startswith("node --input-type=module <<'JS'") for c in Checker.asked
            if "penpot" in c or "forbidden" in c] == [True, True]
    designs = out / "designs"
    for ext, kind in (("png", "image"), ("svg", "image"), ("pdf", "pdf")):
        assert artifacts.check_file(kind, designs / f"Launch Post.{ext}") == "", ext
    assert (designs / "Launch Post.png").read_bytes()[16:24] == \
        (1080).to_bytes(4, "big") + (1080).to_bytes(4, "big")
    penpot_file, = designs.glob("*.penpot")
    assert penpot_file.read_bytes()[:2] == b"PK"
    controls = [e.get("control") for e in events if e.get("event") == "adapter_control"]
    assert "stack_started" in controls and "stack_stopped" in controls
    assert "stack_code_refused" in controls
    # Its frontend looked its upstreams up through its gate when it started.
    assert any(e.get("control") == "stack_egress" for e in events), controls
    # Torn down: no folder of it left in the run's places.
    assert not any((tmp_path / "service-stack").glob("penpot-*"))
