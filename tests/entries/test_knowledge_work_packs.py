# tests/entries/test_knowledge_work_packs.py
# Purpose: Checks Knowledge Work, the one entry of anthropics/knowledge-work-plugins: every plugin
#   the repository holds (finance among them) pinned at one commit with the licence, each offered
#   whole under its own name (pack.plugins), every skill of each offered under its SKILL.md's name
#   (or "<plugin>-<name>" where two plugins name a skill alike, or its folder's), its sub-agents
#   and commands given where it has them, every connector of every plugin's .mcp.json given on the
#   person's own account (pack.remote_mcp): the account declared, said what it is for, signing in
#   to that very server (or, public, given on every run), so nothing of any plugin is left out for
#   want of an account; the data and bio-research plugins' Python, Nextflow and Java, and PDF
#   Viewer's own stdio MCP server pinned. Legal and Finance are its features, never entries.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import re
import sys
from collections import Counter

from harness.entries import (
    accounts,
    areas,
    manifest,
    packs,
    registry,
    support,
    upstream,
)
from tests.support.sources import assert_source

ID = "knowledge-work"
REPO = "https://github.com/anthropics/knowledge-work-plugins"
COMMIT = "ac1fedc80c3113d3e2dee55b7c5a17ff887d0c25"
# Every plugin folder of the repository at its pin (the marketplace's other plugins are other
# projects' repositories), each with its .claude-plugin/plugin.json.
PLUGINS = ("bio-research", "cowork-plugin-management", "customer-support", "data", "design",
           "engineering", "enterprise-search", "finance", "human-resources", "legal",
           "marketing", "operations", "pdf-viewer", "product-management", "productivity",
           "sales", "small-business", "partner-built/apollo", "partner-built/brand-voice",
           "partner-built/common-room", "partner-built/slack", "partner-built/zoom-plugin")
# Offered under its folder's name, as Claude Code offers it: Zoom's ui-toolkit, whose SKILL.md
# names it "ui-toolkit/web", which is no plain skill name.
FOLDER_NAMED = {"ui-toolkit"}
# Accounts whose one sign-in serves several addresses of the same service.
SHARED = {"zoom", "similarweb-mcp"}
# A server name two plugins' .mcp.json give to different servers: kept apart by its account.
RENAMED = {("small-business", "atlassian"): "atlassian-v2"}


def _name(skill_md) -> str:
    m = re.match(r"---\n(.*?)\n---", skill_md.read_text(encoding="utf-8"), re.DOTALL)
    n = re.search(r"^name:\s*(.+?)\s*$", m.group(1), re.MULTILINE) if m else None
    return n.group(1).strip("'\"") if n else ""


def _plugin_name(e, plugin: str) -> str:
    return json.loads((e.source_dir / plugin / ".claude-plugin" / "plugin.json")
                      .read_text(encoding="utf-8"))["name"]


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")


def test_one_entry_for_the_whole_repository():
    listed = set(registry.listed())
    assert ID in listed
    # No other listed entry is of this repository, and no plugin of it is an entry of its own:
    # Legal and Finance above all are features of this one.
    same = [i for i in listed if registry.load_one(i).manifest.upstream.repo.removesuffix(".git")
            == REPO]
    assert same == [ID]
    assert not {i for i in listed if i.startswith("knowledge-work-")}


def test_its_pin_its_plugins_and_every_skill_of_each():
    e = registry.load_one(ID)
    m = e.manifest
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag) == (REPO, COMMIT, "")
    assert m.upstream.licence == "Apache-2.0" and areas.area(m) == areas.MAIN
    assert_source(e)
    assert packs.problems(e) == []
    assert sorted(upstream.read_record(e.source_dir)["paths"]) == sorted(
        ["LICENSE", "partner-built", *(p for p in PLUGINS if "/" not in p)])
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    for f in m.upstream.licence_files:
        assert (e.source_dir / f).is_file(), f
    # Every plugin of the repository, whole, under its own name.
    assert m.pack.plugins == PLUGINS
    assert {p.name for p in packs.pack_plugins(e)} == {_plugin_name(e, p) for p in PLUGINS}
    # Every skill of every plugin, under its SKILL.md's name, but those two plugins name alike,
    # under "<plugin>-<name>", and ui-toolkit, under its folder's.
    folders = {p: sorted(f.parent for f in (e.source_dir / p / "skills").glob("*/SKILL.md"))
               for p in PLUGINS}
    shared = Counter(_name(f / "SKILL.md") for fs in folders.values() for f in fs)
    want = {}
    for p, fs in folders.items():
        for f in fs:
            given = _name(f / "SKILL.md")
            name = (f.name if f.name in FOLDER_NAMED
                    else f"{_plugin_name(e, p)}-{given}" if shared[given] > 1 else given)
            want[name] = f"{p}/skills/{f.name}"
    assert {s.name: s.path for s in m.pack.skills} == want
    assert len(want) == 229 and {n for n, c in shared.items() if c > 1} == {
        "start", "call-prep", "account-research", "competitive-brief", "lead-triage", "prospect"}
    assert {"finance-close-management", "close-management"} & set(want) == {"close-management"}
    assert {s.path.split("/skills/")[0] for s in m.pack.skills} == set(PLUGINS)
    # Its brief asks the person through Haskap's ask_person tool, never says nobody is there.
    brief = (e.adapter_dir / m.pack.brief).read_text(encoding="utf-8")
    assert "mcp__haskap-ask__ask_person" in brief and "nobody is there" not in brief.lower()
    assert all(p.split("/")[-1] in brief for p in PLUGINS)
    assert m.risk.tier >= m.pack.tier and m.risk.reasons
    for name in FOLDER_NAMED:
        # Its own name is no plain skill name; the folder's is, and nothing says it is missing.
        folder = e.source_dir / "partner-built/zoom-plugin/skills" / name
        assert not packs.PLAIN_SKILL_NAME.fullmatch(_name(folder / "SKILL.md"))
        assert packs.folder_named(_name(folder / "SKILL.md"), name, folder)
        assert not any(name in n for n in m.notices)


def test_a_skill_two_plugins_share_is_each_plugins_own_on_claude_code(tmp_path):
    from adapters._shared import skills

    e = registry.load_one(ID)
    made = skills.make_pack_plugins(ID, packs.skills(e), tmp_path, tmp_path)
    # Linked into its plugin under its own folder's name: sales:call-prep, common-room:call-prep
    # (on Windows, which makes no link without a privilege, a directory junction).
    def linked(p):
        return p.is_symlink() or (sys.platform == "win32" and p.is_junction())

    for plugin in ("sales", "common-room"):
        link = tmp_path / plugin / "skills" / "call-prep"
        assert linked(link) and _name(link / "SKILL.md") == "call-prep"
        assert not (tmp_path / plugin / "skills" / f"{plugin}-call-prep").exists()
    assert linked(tmp_path / "legal" / "skills" / "review-contract")
    assert len(made.folders) == len(PLUGINS) and made.rest == ()
    assert packs.qualified("call-prep", "sales-call-prep", "sales")
    assert not packs.qualified("call-prep", "sales-call-prep", "")


def test_every_connector_of_every_plugin_is_given_on_your_own_account():
    e = registry.load_one(ID)
    m = e.manifest
    remote = m.pack.remote_mcp
    given: set[str] = set()
    for plugin in PLUGINS:
        f = e.source_dir / plugin / ".mcp.json"
        servers = json.loads(f.read_text())["mcpServers"] if f.is_file() else {}
        for name, server in servers.items():
            key = RENAMED.get((plugin, _key(name)), _key(name))
            if "command" in server:
                # A local stdio server: the pack's own, from its installation.
                assert key in m.pack.mcp, name
                continue
            given.add(key)
            r = remote[key]
            assert r.account in m.accounts and m.account_use[r.account].why
            a = accounts.ACCOUNTS[r.account]
            if server.get("url"):
                # Its address, or, for Similarweb, whose root marketing names, the one its
                # sign-in and the other plugins name.
                assert r.url == server["url"] or (key == "similarweb"
                                                  and r.url == server["url"] + "/mcp"), name
            else:
                # Named with no address: the person's own (a tenant's) or the one Google
                # publishes.
                assert r.url_env or r.url.endswith(".googleapis.com/mcp/v1"), name
            if a.oauth is not None:
                # It signs in to that server itself (one sign-in serves Zoom's four servers and
                # Similarweb's two addresses).
                assert a.oauth.token_env == r.token_env
                assert a.oauth.resource == r.url or r.account in SHARED or r.url_env, name
            else:
                # Or with a token of its own (an API key, a personal access token) the person
                # fills in, or with none for a public one.
                assert r.token_optional or r.token_env in {f.env for f in a.fields}, name
    # The data plugin's "custom": a server of the person's own, as its CONNECTORS.md allows.
    assert set(remote) == given | {"custom"}
    assert remote["custom"].account == "remote-mcp"
    assert set(m.accounts) == {r.account for r in remote.values()}
    assert remote["atlassian"].account == "atlassian" and remote["atlassian-v2"].account == \
        "atlassian-v2"


def test_a_server_that_registers_no_client_takes_your_own_oauth_app():
    for i in ("slack-mcp", "asana-mcp", "box", "hubspot", "zoom", "docusign", "xero"):
        o = accounts.ACCOUNTS[i].oauth
        assert o.client_id_env and o.client_secret_env, i
    for i in ("gmail", "google-calendar", "google-drive"):
        o = accounts.ACCOUNTS[i].oauth
        assert o.client_id_env and o.scope.startswith("https://www.googleapis.com/auth/"), i
    for i in ("notion", "linear-mcp", "figma", "sentry", "atlassian-v2"):
        assert not accounts.ACCOUNTS[i].oauth.client_id_env, i


def test_pdf_viewers_own_server_is_pinned():
    e = registry.load_one(ID)
    m = e.manifest
    lock = json.loads((e.adapter_dir / m.install.node_packages).read_text())
    assert lock["packages"]["node_modules/@modelcontextprotocol/server-pdf"]["version"] == "2.0.4"
    pdf = m.pack.mcp["pdf"]
    assert pdf.args[-1] == "--stdio" and "server-pdf/dist/index.js" in pdf.args[0]
    assert set(pdf.tools) == {"list_pdfs", "read_pdf_bytes", "display_pdf", "interact",
                              "poll_pdf_commands", "save_pdf"}
    # Its Node on every computer the entry installs on, at node/.
    # (Each platform's on its host's PATH too: node.exe on Windows.)
    assert pdf.command == "node/bin/node" and not m.pack.tools
    assert all(t["node"] == "node/bin/node" + (".exe" if p.startswith("windows") else "")
               for p, t in m.pack.platform_tools.items())
    assert set(m.install.extra) == set(m.install.release)
    # (On Windows its node.exe at node/bin, where node/bin/node names it.)
    assert all(x[0].to == ("node/bin" if p.startswith("windows") else "node")
               and "node-v26.13.1" in x[0].url for p, x in m.install.extra.items())
    assert set(m.network.hosts) == {"arxiv.org", "www.arxiv.org"}
    assert any("MCP App" in n for n in m.notices)


def test_its_python_has_what_the_data_and_bio_research_scripts_run_on():
    e = registry.load_one(ID)
    m = e.manifest
    text = (e.adapter_dir / m.install.lockfile).read_text().replace("\\\n", " ")
    reqs = [r for r in text.splitlines() if r.strip() and not r.lstrip().startswith("#")]
    assert reqs and all("==" in r and "--hash=sha256:" in r for r in reqs)
    pinned = {r.split("==")[0].strip().lower() for r in reqs}
    # The data plugin's skills' packages, nothing that reaches a hosted service or starts a
    # browser.
    assert {"pandas", "numpy", "scipy", "statsmodels", "matplotlib", "seaborn", "plotly",
            "duckdb", "openpyxl", "pyarrow"} <= pinned
    assert not pinned & {"requests", "httpx", "kaleido", "openai", "anthropic"}
    # Bio-research's scripts: instrument-data-to-allotrope's pins exactly, scanpy, PyYAML, the
    # AWS CLI.
    for pin in ("allotropy==0.1.55", "openpyxl==3.1.2", "pdfplumber==0.9.0", "scanpy==1.12.4",
                "pyyaml==", "awscli=="):
        assert pin in text, pin
    assert m.pack.python == "venv" and m.install.python == "3.12"
    # scvi-tools a layer on Linux, its source-only packages built there, PyTorch on the CPU;
    # nothing the main environment pins pinned again in it.
    scvi = m.install.environments["scvi"]
    assert scvi.layered and scvi.platforms == ("linux-x64", "linux-arm64", "windows-x64")
    builds = (e.adapter_dir / scvi.builds).read_text()
    assert "docrep-0.3.2.tar.gz" in builds and "loompy-3.0.8.tar.gz" in builds
    layer = (e.adapter_dir / scvi.lockfile).read_text()
    assert "scvi-tools==1.5.1" in layer and "torch-2.9.0%2Bcpu" in layer and "nvidia" not in layer
    again = {ln.split("==")[0].lower() for ln in layer.splitlines()
             if re.match(r"^[A-Za-z0-9]", ln) and "==" in ln} & pinned
    assert not again, again
    # Nextflow on Java 17, the container daemon where this computer gives one, the public web.
    # (Not Nextflow on Windows: its launcher is a bash script, and Nextflow asks for WSL there.)
    for plat, tools in m.pack.platform_tools.items():
        assert "java" in tools and ("nextflow" in tools) != plat.startswith("windows"), plat
    assert m.pack.env["JAVA_HOME"] == "{install}/jdk"
    assert set(m.install.release) == {"linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64",
                                      "windows-x64"}
    assert "nextflow-26.04.6-dist" in m.install.data[0].url
    assert m.sandbox.optional_needs == ("container-daemon",) and m.network.web == "public"
    # Only scvi-tools' Python on a Mac stays out.
    assert [n for n in m.notices if "Mac" in n and "scvi" in n]


def test_it_works_on_every_connection_with_both_its_ways():
    m = registry.load_one(ID).manifest
    refused = {c: support.adapter_refusal(m, c, "local") for c in manifest.CONNECTIONS}
    assert {c: w for c, w in refused.items() if w} == {} and not m.exceptions
    assert {p.id for p in m.entry_points} == {"work", "analyse"}
    assert all(p.uses == "change" for p in m.entry_points)
    assert m.graph.flow("analyse") is not m.graph.flow("work")


def _installed():
    from harness.entries import install
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get(ID)
    if e is None or not _bwrap_works():
        return None
    return install.installed(e)


# Returns: The POSIX shell a host runs a command line with: the jail's /bin/sh; on Windows the
#   pinned BusyBox's sh, copied into ``into`` (a folder the jail may use).
def _shell(into):
    import shutil
    import sys

    import pytest

    if sys.platform != "win32":
        return ["/bin/sh", "-c"]
    from harness.runtime import toolchains

    busybox = toolchains.busybox()
    if busybox is None:
        pytest.skip("BusyBox, the shell of commands on Windows, is not installed")
    return [str(shutil.copy2(busybox, into / busybox.name)), "sh", "-c"]


# Its host's jail, as the broker makes it for a run of the pack (on Windows its AppContainer):
# the data plugin's Python and bio-research's scvi-tools layer import, Java 17 starts, and PDF
# Viewer's own MCP server answers an MCP initialize on its pinned Node.
def test_jailed_its_python_java_and_pdf_server_run(tmp_path):
    import subprocess
    import sys

    import pytest

    from harness.entries import broker
    from harness.runtime import winsock_unix
    from harness.runtime.run_env import subprocess_env

    dest = _installed()
    if dest is None:
        pytest.skip("Knowledge Work is not installed here, or no sandbox")
    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    server = (dest / "node-packages" / "node_modules" / "@modelcontextprotocol" / "server-pdf"
              / "dist" / "index.js").as_posix()
    init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"}}})
    scvi = "import scvi; " if (dest / "envs" / "scvi").is_dir() else ""
    py = ("import pandas, scanpy, duckdb, statsmodels; " + scvi
          + "print('py-ok', pandas.__version__)")
    # (The MCP server waits for more after its answer: it is given 60 seconds, then ended.)
    cmd_line = (f"python -c \"{py}\" && java -version 2>&1 | head -1 && "
                f"{{ echo '{init}'; sleep 60; }} | timeout 90 node {server} --stdio > mcp.out "
                "2>&1; head -c 600 mcp.out; echo")
    req = {"entry": "claude-code", "pack": ID, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [*_shell(run), cmd_line],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws)},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    cmd, env, tok = b.command(req)
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=600, check=False)
    finally:
        relay.close()
    out = proc.stdout
    assert proc.returncode == 0 and "py-ok" in out, (out, proc.stderr[-2000:])
    assert 'version "17.0.21' in out, out
    assert '"serverInfo"' in out and '"id":1' in out, out
    if sys.platform == "win32":
        assert scvi, "scvi-tools' layer is installed on Windows too"
