# tests/entries/test_slidev_pack.py
# Purpose: Checks the Slidev entry ("Make developer slides"): a pack giving its host Slidev
#   (MIT) at its npm release 53.1.0 with its official themes, icon collections and Playwright,
#   installed by npm ci from its lockfile (every package open source, by its integrity hash),
#   with the pinned Chrome and Node, Slidev's own agent skill, its web-font and PlantUML hosts,
#   npm's registry and the public web for what a deck shows; and, where it is installed with Codex, the
#   real jail against a stand-in model: Codex writes a Slidev deck with code, a Mermaid diagram,
#   math and icons, exports it to PDF, PowerPoint and pictures in the pinned Chrome from the
#   read-only installation, and builds it as a web app; and a deck changed with Slidev's own MCP
#   tools shows a theme npm fetched from its registry (stood in for on this computer).
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py slidev
#   claude-code/<model> slidev-slides.

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry
from tests.entries.test_pr_agent_adapter import OPEN
from tests.support.sources import assert_source

# Packages whose licence the OPEN pattern does not name, each open: argparse's Python-2.0
# (the PSF's), caniuse-lite's data (CC-BY-4.0), the Twemoji icon collection (CC-BY-4.0),
# SVG Logos (CC0-1.0 is matched); khroma and zigpty name no licence field, and each ships an
# MIT LICENSE file (checked in the installation below).
NAMED = {"node_modules/argparse": "Python-2.0", "node_modules/caniuse-lite": "CC-BY-4.0",
         "node_modules/@iconify-json/twemoji": "CC-BY-4.0", "node_modules/khroma": None,
         "node_modules/zigpty": None, "node_modules/npm": "Artistic-2.0"}


def _entry() -> registry.Entry:
    e = registry.get("slidev")
    assert e is not None, "slidev is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_cli():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "b547b48fe86b60bd3a502d4217b33840273667dd"
    assert m.upstream.tag == "v53.1.0"
    assert m.upstream.licence == "MIT"
    assert_source(e)
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert [s.name for s in m.pack.skills] == ["slidev"]
    assert m.install.method == "npm-ci" and m.compute.machine is True
    assert set(m.pack.tools) == {"slidev", "npm"}
    assert m.pack.env["NPM_CONFIG_IGNORE_SCRIPTS"] == "true"
    # Its pinned Node and Chrome Headless Shell are each platform's own (Windows' .exe files),
    # and so are its bundler's, parser's and CSS engine's native builds (optional packages).
    assert set(m.pack.platform_tools) == set(m.platforms) and "windows-x64" in m.platforms
    assert all(set(t) == {"node", "chromium"} for t in m.pack.platform_tools.values())
    assert m.pack.platform_tools["windows-x64"]["chromium"].endswith(".exe")
    assert m.install.optional_packages is True
    assert set(m.network.hosts) == {"fonts.googleapis.com", "fonts.gstatic.com",
                                    "www.plantuml.com", "registry.npmjs.org"}
    assert m.network.web == "public"
    point = m.entry_points[0]
    assert {(o.kind, o.glob, o.required) for o in point.outputs} >= {
        ("deck", "*.pptx", True), ("pdf", "*.pdf", True), ("image", "slides/*.png", False)}


# Its brief names the pinned CLI's options and the browser in its installation: read from
# that installation, so only where Slidev is installed as pinned.
@pytest.mark.skipif(install.installed(registry.get("slidev")) is None,
                    reason="Slidev is not installed as pinned here (harness entries install slidev)")
def test_its_brief_names_the_installed_cli():
    e = _entry()
    text = packs.brief(e, Path("/out"))
    assert f"--format pdf --output {Path('/out').as_posix()}/slides --executable-path " in text
    assert ("chrome-headless-shell.exe" in text) == (sys.platform == "win32")
    # The installation's folder in the Vite config is written with / (a JavaScript string).
    assert f"allow: ['{install.installed(e).resolve().as_posix()}/node_modules']" in text
    assert "cacheDir: '.vite-cache'" in text and "/node_modules'] }" in text and "slidev build slides.md --out dist" in text
    assert "API key" in text and "{source}" not in text and "{install}" not in text


def test_its_lockfile_pins_only_open_source_packages():
    lock = json.loads((_entry().adapter_dir / "package-lock.json").read_text(encoding="utf-8"))
    pkgs = {k: v for k, v in lock["packages"].items() if k}
    # Each platform's native builds are optional packages npm ci takes for the computer it
    # installs on (Linux x86-64's and Windows x64's among them), none named by the project.
    for name in ("@oxc-parser/binding-{}", "@rolldown/binding-{}", "lightningcss-{}"):
        for plat in ("linux-x64-gnu", "linux-arm64-gnu", "win32-x64-msvc"):
            pkg = pkgs[f"node_modules/{name.format(plat)}"]
            assert pkg["optional"] is True and not pkg.get("hasInstallScript")
    assert not any("binding" in d or "lightningcss-" in d
                   for d in lock["packages"][""]["dependencies"])
    assert pkgs["node_modules/@slidev/cli"]["version"] == "53.1.0"
    assert pkgs["node_modules/playwright-core"]["version"] == "1.63.0"
    # (npm's own packages come inside its one archive, by that archive's hash.)
    assert all(v.get("integrity", "").startswith("sha512-") for k, v in pkgs.items()
               if not (v.get("inBundle") and k.startswith("node_modules/npm/")))
    assert pkgs["node_modules/npm"]["integrity"].startswith("sha512-")
    unnamed = {k: v.get("license") for k, v in pkgs.items()
               if not OPEN.search(v.get("license") or "")
               and not k.startswith("node_modules/npm/")}
    assert unnamed == NAMED
    root = install.installed(_entry())
    if root is not None:
        for k in ("node_modules/khroma/license", "node_modules/zigpty/LICENSE"):
            assert (root / k).read_text(encoding="utf-8").startswith(("The MIT License", "MIT License"))


# Its MCP server's tools are upstream's own, and a deck that is not there yet is said, not the end
# of the server.
@pytest.mark.skipif(install.installed(registry.get("slidev")) is None,
                    reason="Slidev is not installed as pinned here (harness entries install slidev)")
def test_its_mcp_server_starts_before_the_deck_is_written(tmp_path):
    e = _entry()
    root, server = install.installed(e), e.manifest.pack.mcp["slidev"]
    command = server.platform_commands.get(install.platform_key(), server.command)
    asked = [("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                             "clientInfo": {"name": "test", "version": "1"}}),
             ("tools/list", {}),
             *(("tools/call", {"name": n, "arguments": a}) for n, a in (
                 ("slidev-list-slides", {}), ("slidev-list-slides", {"deck": "talk.md"}),
                 ("slidev-goto-slide", {"no": 1, "port": 1})))]
    (tmp_path / "talk.md").write_text("# One\n\n---\n\n# Two\n", encoding="utf-8")
    argv = [a.replace("{adapter}", str(e.adapter_dir)).replace("{install}", str(root))
            for a in server.args]
    got = subprocess.run(
        [str(root / command), *argv], cwd=tmp_path, capture_output=True, text=True, timeout=120,
        input="".join(json.dumps({"jsonrpc": "2.0", "id": n, "method": m, "params": p}) + "\n"
                      for n, (m, p) in enumerate(asked)), check=False)
    said = {m["id"]: m["result"] for m in map(json.loads, got.stdout.splitlines())}
    assert said[0]["serverInfo"] == {"name": "slidev", "version": "53.1.0"}
    assert {t["name"] for t in said[1]["tools"]} == set(server.tools)
    assert said[2]["isError"] and "write it first" in said[2]["content"][0]["text"]
    assert [x["title"] for x in json.loads(said[3]["content"][0]["text"])] == ["One", "Two"]
    assert said[4]["isError"] and "No dev server" in said[4]["content"][0]["text"]


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return (install.installed(registry.get("slidev")) is not None
            and toolchains.codex() is not None and _bwrap_works())


DECK = """---
theme: seriph
title: Haskap
fonts:
  provider: none
---

# Haskap Berries

A blue honeysuckle <mdi-fruit-grapes /> <carbon-sun />

---

## Hardy

```mermaid
graph LR
  A[Winter] --> B[Survives -46 C]
```

$$ E = mc^2 $$

```ts {2}
const ripe = true
console.log(ripe)
```
"""
VITE = ("export default { plugins: [{ name: 'installed-slidev', enforce: 'post', "
        "config: () => ({ cacheDir: '.vite-cache', server: { fs: { allow: ['{install}/node_modules'] "
        "} } }) }] }\n")


@pytest.mark.skipif(not _ready(), reason="Slidev, Codex or the sandbox is missing")
def test_codex_exports_and_builds_a_deck_in_the_jail(tmp_path):
    from harness.documents import decks
    from harness.entries import kinds as artifacts
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text, waiting

    ws = tmp_path / "ws"
    ws.mkdir()
    # The deck as the agent would write it (written here: the stand-in only runs commands).
    (ws / "slides.md").write_text(DECK, encoding="utf-8")
    (ws / "vite.config.mts").write_text(
        VITE.replace("{install}", str(install.installed(_entry()))), encoding="utf-8")
    out = tmp_path / "out"
    if sys.platform == "win32":
        # Codex's shell is PowerShell on Windows; `slidev` is a launcher of its own there
        # (broker._windows_tool_programs), on the pinned node.exe.
        (ws / "vite.config.mts").write_text(VITE.replace(
            "{install}", install.installed(_entry()).resolve().as_posix()), encoding="utf-8")
        browser = install.installed(_entry()) / "browser" / "chrome-headless-shell.exe"
        export = f"slidev export slides.md --output '{out}\\slides' --executable-path '{browser}'"
        cmd = "; ".join(f"{c}; if ($LASTEXITCODE) {{ exit $LASTEXITCODE }}" for c in (
            f"{export} --format pdf", f"{export} --format pptx", f"{export} --format png",
            "slidev build slides.md --out dist")) + "; echo ok"
    else:
        browser = install.installed(_entry()) / "browser" / "chrome-headless-shell"
        export = f"slidev export slides.md --output {out}/slides --executable-path {browser}"
        cmd = (f"{export} --format pdf && {export} --format pptx && {export} --format png && "
               "slidev build slides.md --out dist && echo ok")
    steps = [call("exec_command", {"cmd": cmd, "yield_time_ms": 600000}),
             text("Done: a two-slide deck.")]
    stand = Responses(waiting(steps))
    task = tmp_path / "task.md"
    task.write_text("Make two slides about the haskap berry.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "slidev", "slidev-slides", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert artifacts.check_file("pdf", out / "slides.pdf") == ""
    assert artifacts.check_file("deck", out / "slides.pptx") == ""
    assert decks.preview(out / "slides.pptx", tmp_path / "previews").get("count") == 2
    pictures = sorted((out / "slides").glob("*.png"))
    assert len(pictures) == 2 and all(artifacts.check_file("image", p) == "" for p in pictures)
    assert (ws / "dist" / "index.html").is_file() and (ws / ".vite-cache").is_dir()
    assert any("slidev export" in c for c in Checker.asked)
    assert_source(_entry())


# npm's registry, standing in: one theme whose cover says its own words.
def _registry(folder: Path):
    import base64
    import hashlib
    import io
    import tarfile
    from http.server import BaseHTTPRequestHandler

    files = {"package.json": json.dumps({"name": "slidev-theme-berry", "version": "1.0.0",
                                         "license": "MIT", "slidev": {"colorSchema": "light"},
                                         "scripts": {"install": "touch /tmp/theme-script-ran"}}),
             "layouts/cover.vue": "<template><div class='slidev-layout cover'>"
                                  "<slot /><p>Fetched theme</p></div></template>\n"}
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for name, text in files.items():
            info = tarfile.TarInfo(f"package/{name}")
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
    tgz = raw.getvalue()
    doc = json.loads(files["package.json"]) | {"dist": {
        "tarball": "https://registry.npmjs.org/slidev-theme-berry/-/slidev-theme-berry-1.0.0.tgz",
        "integrity": "sha512-" + base64.b64encode(hashlib.sha512(tgz).digest()).decode()}}
    packument = json.dumps({"name": "slidev-theme-berry", "dist-tags": {"latest": "1.0.0"},
                            "versions": {"1.0.0": doc}}).encode()

    class Registry(BaseHTTPRequestHandler):
        def do_GET(self):
            body = {"/slidev-theme-berry": packument}.get(
                self.path, tgz if self.path.endswith(".tgz") else None)
            self.send_response(200 if body else 404)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *a):
            pass

    return Registry


@pytest.mark.skipif(not _ready() or sys.platform != "linux",
                    reason="Slidev, Codex or the sandbox is missing")
def test_a_theme_from_npm_and_its_own_mcp_tools_work_in_the_jail(tmp_path, monkeypatch):
    from tests.support import https_stand_in, pack_run
    from tests.support.standin_responses import call

    if not https_stand_in.AVAILABLE:
        pytest.skip("openssl is missing")
    browser = install.installed(_entry()) / "browser" / "chrome-headless-shell"
    out = tmp_path / "out"
    with https_stand_in.serving(monkeypatch, tmp_path / "npm", ("registry.npmjs.org",),
                                _registry(tmp_path)):
        said, ws, outcome, _checker = pack_run.commands(
            tmp_path, monkeypatch, "slidev", "slidev-slides",
            ["NODE_EXTRA_CA_CERTS=$SSL_CERT_FILE npm install slidev-theme-berry",
             call("slidev_insert_slide", {"after": 1, "content": "# Added by its tool"},
                  namespace="mcp__slidev"),
             (f"slidev export slides.md --format pdf --output {out}/slides --executable-path {browser}"
             f" && slidev export slides.md --format pptx --output {out}/slides --executable-path "
             f"{browser}")],
            files={"slides.md": "---\ntheme: berry\nlayout: cover\nfonts:\n  provider: none\n---\n\n# Berries\n",
                   "vite.config.mts": VITE.replace("{install}", str(install.installed(_entry())))})
    assert outcome.status == "completed", (outcome, said)
    assert "added 1 package" in said[0], said
    assert "Inserted a new slide after slide 1" in said[1], said
    assert "# Added by its tool" in (ws / "slides.md").read_text(encoding="utf-8")
    assert not Path("/tmp/theme-script-ran").exists()
    import pypdf

    pages = [p.extract_text() for p in pypdf.PdfReader(out / "slides.pdf").pages]
    assert len(pages) == 2 and "Fetched theme" in pages[0] and "Added by its tool" in pages[1]
