# tests/custom_entries/test_abilities.py
# Purpose: Checks that a custom entry can do what an entry of the catalog can, each by really running
#   one in its sandbox: an account of its own, an account Haskap knows, a server on this computer, a
#   program built from its source, a downloaded one, Node, and an MCP server for an agent.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import http.server
import os
import threading
from pathlib import Path

import pytest

from harness.custom_entries import checking, manifest, registry, store
from harness.custom_entries.refusals import CustomRefused
from harness.entries import accounts, broker, install
from harness.entries import run as entry_run
from tests.support import custom_entries_world as world

KEY = "crm-stand-in-0123456789"
SHELL = '["/bin/sh", ctx.entry.source_dir / "go.sh", ctx.outputs_dir / "out.txt"]'
OWN = {"id": "my-crm", "name": "My CRM", "what": "Reads its contacts.",
       "fields": [{"env": "CRM_TOKEN", "label": "API token"}], "hosts": ["api.crm.example"]}


# The text entry ``slug``'s run wrote, after it was approved, installed and run on ``jail``.
def ran(jail, slug: str, monkeypatch, **more) -> str:
    world.usable(slug)
    world.installed("custom-" + slug, monkeypatch)
    got = jail.run("custom-" + slug, "go", **more)
    assert got.status == "completed", got
    return (jail.dir / "out" / "out.txt").read_text(encoding="utf-8")


@world.needs_sandbox
def test_it_uses_an_account_of_its_own_the_person_connected_and_no_other(jail, monkeypatch):
    world.write("crm", {"accounts": [OWN, "github"]}, SHELL,
                {"tool/go.sh": 'env | grep -E "CRM_TOKEN|GITHUB|TAVILY" | sort > "$1"\n'})
    accounts.save("tavily", {"TAVILY_API_KEY": "tvly-not-its-own"})
    world.usable("crm")
    accounts.save("custom-crm.my-crm", {"CRM_TOKEN": "crm-stand-in"})
    said = ran(jail, "crm", monkeypatch)
    assert said == "CRM_TOKEN=crm-stand-in\n"           # (GitHub is not connected.)
    seen = manifest.access(store.view("crm").authored, [])["accounts"]
    assert [(a["id"], a["own"]) for a in seen] == [("my-crm", True), ("github", False)]
    # The key is in no file of the entry, and goes when the entry does.
    assert not [p for p in (store.folder.of("crm")).rglob("*")
                if p.is_file() and b"crm-stand-in" in p.read_bytes()]
    store.remove("crm")
    assert not accounts.store_path().read_text(encoding="utf-8").count("crm-stand-in")


@world.needs_sandbox
def test_it_reaches_the_server_on_this_computer_it_names_and_no_other(jail, monkeypatch):
    class Hello(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"hello from here")

        def log_message(self, *_a):
            pass

    servers = [http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hello) for _ in range(2)]
    for s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    mine, other = (s.server_address[1] for s in servers)
    code = ("import sys, urllib.request as u\nout = []\nfor p in sys.argv[2:]:\n"
            "    try:\n        out.append(u.urlopen("
            "f'http://127.0.0.1:{p}/', timeout=10).read().decode())\n"
            "    except OSError as e:\n"
            "        out.append(f'{type(e).__name__}: {getattr(e, \"reason\", e)!r}')\n"
            "open(sys.argv[1], 'w').write('|'.join(out))\n")
    world.write("asks", {"network": {"local_ports": [mine]}},
                f'["/usr/bin/python3", ctx.entry.source_dir / "go.py", ctx.outputs_dir / '
                f'"out.txt", {mine}, {other}]', {"tool/go.py": code})
    try:
        # (The error itself: a computer too busy to answer in time is not taken for a port that was refused.)
        assert ran(jail, "asks", monkeypatch) == "hello from here|HTTPError: 'Forbidden'"
    finally:
        for s in servers:
            s.shutdown()
    ways = manifest.access(store.view("asks").authored, [])["network"]
    assert ways == [{"what": "local_ports", "value": [str(mine)]}]


@world.needs_sandbox
def test_a_program_is_built_from_its_own_source_in_a_sandbox(jail, monkeypatch):
    # (A build in a shell stands for a compiler's: the same steps, with no download.)
    build = {"name": "greet", "source": "tool", "makes": ["bin/greet"], "steps": [
        ["sh", "-c", ('mkdir -p "{install}/bin"; { echo "#!/bin/sh"; echo "echo built; '
                      'ls /home/*/* 2>/dev/null; true"; } > "{install}/bin/greet"; '
                      'chmod 755 "{install}/bin/greet"; ls "$HOME" > /dev/null')]]}
    world.write("built", {"install": {"method": "release", "program": "bin/greet",
                                      "builds": {install.platform_key(): [build]}}},
                '["/bin/sh", "-c", f"{ctx.install_dir}/bin/greet > {ctx.outputs_dir}/out.txt"]',
                {"tool/greet.txt": "the source\n"})
    assert ran(jail, "built", monkeypatch) == "built\n"
    # What its install reads is its own source, so a change of it is built again.
    e = registry.get("custom-built")
    assert install.install_dir(e).name.startswith(e.digest[:12])


@world.needs_sandbox
def test_a_downloaded_program_runs(jail, monkeypatch, tmp_path):
    import hashlib
    import io
    import tarfile

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as t:
        data = b"#!/bin/sh\necho downloaded $1 > $2\n"
        info = tarfile.TarInfo("hi-1.0/hi")
        info.size, info.mode = len(data), 0o755
        t.addfile(info, io.BytesIO(data))
    (tmp_path / "www").mkdir()
    (tmp_path / "www" / "hi.tar.gz").write_bytes(raw.getvalue())
    download = {"url": "https://example.com/hi.tar.gz", "unpack": "tar.gz", "strip": 1,
                "sha256": hashlib.sha256(raw.getvalue()).hexdigest()}
    world.write("hi", {"install": {"method": "release", "program": "hi",
                                   "release": {install.platform_key(): download}}},
                '[ctx.install_dir / "hi", "once", ctx.outputs_dir / "out.txt"]')

    class Files(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(tmp_path / "www"), **k)

        def log_message(self, *_a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        world.usable("hi")
        install.install(registry.get("custom-hi"),
                        index_url=f"http://127.0.0.1:{srv.server_address[1]}")
    finally:
        srv.shutdown()
    assert ran(jail, "hi", monkeypatch) == "downloaded once\n"
    assert manifest.locked(store.folder.of("hi")) == [
        ("https://example.com/hi.tar.gz", download["sha256"][:12])]


# A small MCP server with one tool, in Python's standard library.
MCP = '''import json, sys
for line in sys.stdin:
    q = json.loads(line)
    if "id" not in q:
        continue
    r = {"initialize": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                        "serverInfo": {"name": "t", "version": "1"}},
         "tools/list": {"tools": [{"name": "look", "description": "Looks.",
                                   "inputSchema": {"type": "object", "properties": {
                                       "at": {"type": "string"}}}}]}}.get(q["method"], {})
    if q["method"] == "tools/call":
        at = q["params"]["arguments"].get("at")
        r = {"content": [{"type": "text", "text": f"saw {at}" if at else "at what?"}],
             "isError": not at}
    print(json.dumps({"jsonrpc": "2.0", "id": q["id"], "result": r}), flush=True)
'''


# (Needs a folder with the pinned Node, $HASKAP_TEST_NODE, and the npm registry, so it is run by hand:
#   HASKAP_TOOLCHAINS=<folder> python -c "from harness.runtime import toolchain_install as t; t.install_node()")
@world.needs_sandbox
@pytest.mark.skipif(not os.environ.get("HASKAP_TEST_NODE"), reason="needs HASKAP_TEST_NODE")
def test_a_node_program_runs_with_its_packages(jail, home, monkeypatch):
    from harness.custom_entries import locks

    (home / "toolchains").mkdir(exist_ok=True)
    for p in Path(os.environ["HASKAP_TEST_NODE"]).glob("node-v*"):
        (home / "toolchains" / p.name).symlink_to(p)
    where = world.write("odd", {"install": {"method": "npm-ci"}},
                        '["node", ctx.install_dir / "go.mjs", ctx.outputs_dir / "out.txt"]',
                        {"adapter/package.json": '{"name": "odd", "version": "1.0.0", '
                                                 '"dependencies": {"is-odd": "3.0.1"}}',
                         "tool/go.mjs": 'import isOdd from "is-odd";\nimport fs from "node:fs";\n'
                                        'fs.writeFileSync(process.argv[2], `odd: ${isOdd(3)}`);\n'})
    assert locks.write(where) == ["adapter/package-lock.json"]
    assert ran(jail, "odd", monkeypatch) == "odd: true"
    seen = manifest.locked(where, store.view("odd").authored)
    assert sorted(seen) == [("is-number", "6.0.0"), ("is-odd", "3.0.1")]


def mcp_entry(slug: str = "looker", tools=("look",), files=None):
    return world.write(slug, {
        "pack": {"hosts": ["claude-code", "codex"],
                 "mcp": {"looker": {"command": "venv/bin/python",
                                    "args": ["{source}/server.py"], "tools": list(tools)}}},
        "entry_points": [{"id": "work", "summary": "An agent works with its tool.",
                          "uses": "pack", "argv": [],
                          "inputs": [{"name": "task", "kind": "task"}],
                          "outputs": [{"name": "result", "kind": "document", "glob": "*.md"}],
                          "timeout_s": 600}]},
        files={"tool/server.py": MCP, **(files or {})})


@world.needs_sandbox
def test_an_mcp_server_is_started_and_asked_for_its_tools(jail, monkeypatch):
    mcp_entry()
    v = store.view("looker")
    assert v.problem is None, v.problem
    world.usable("looker")
    world.installed("custom-looker", monkeypatch)
    monkeypatch.setattr(checking, "_broker", lambda: str(jail.tmp / broker.SOCKET_NAME))
    e = registry.get("custom-looker")
    wrong, tools = checking._servers(e, jail.dir / "servers")
    assert wrong == [] and [(t["name"], t["description"]) for t in tools] == [("look", "Looks.")]
    # The same tool with no agent, as a step of a plan or an agent's tool has it.
    task = jail.dir / "call.md"
    task.write_text('{"tool": "look", "arguments": {"at": "the sky"}}', encoding="utf-8")
    got = jail.run("custom-looker", "call", inputs={"task": task})
    assert got.status == "completed", got
    assert (jail.dir / "out" / "answer.md").read_text(encoding="utf-8") == "saw the sky"
    # (A plan's step has the goal and more around it.)
    task.write_text('Look up {the} sky.\n\nThis step: looks {"tool": "look", "arguments": '
                    '{"at": "a star"}}\n\nA finished result shows: {}', encoding="utf-8")
    assert jail.run("custom-looker", "call", inputs={"task": task}).status == "completed"
    assert (jail.dir / "out" / "answer.md").read_text(encoding="utf-8") == "saw a star"
    task.write_text('{"tool": "look", "arguments": {}}', encoding="utf-8")
    got = jail.run("custom-looker", "call", inputs={"task": task})
    assert got.status == "failed" and "at what?" in got.detail
    task.write_text('{"tool": "leap"}', encoding="utf-8")
    with pytest.raises(entry_run.EntryRefused, match="no tool"):
        jail.run("custom-looker", "call", inputs={"task": task})
    mcp_entry("missing", tools=("look", "leap"))
    world.usable("missing")
    world.installed("custom-missing", monkeypatch)
    said, _tools = checking._servers(registry.get("custom-missing"), jail.dir / "servers")
    assert [p["v"]["tool"] for p in said] == ["leap"]


def test_instructions_alone_are_no_entry(home):
    where = mcp_entry("words", files={"tool/skills/review/SKILL.md": "# Review\n"})
    world.change(where, "adapter/manifest.yaml", "mcp:", "x:")
    doc = (where / "adapter" / "manifest.yaml").read_text(encoding="utf-8")
    import yaml

    data = yaml.safe_load(doc)
    data["pack"] = {"hosts": ["claude-code"], "skills": [
        {"name": "review", "path": "skills/review", "risk": "R0"}]}
    with pytest.raises(CustomRefused, match="Save it as an agent instead"):
        manifest.parsed(data)


# A run's broker whose machine "m1" is this computer reached as a machine is (its own folder, its
#   own user's files, what is sent there checked by digest).
@pytest.fixture
def machine(jail, monkeypatch):
    import shutil
    import tempfile
    from pathlib import Path

    from tests.entries import test_remote_entry as stand_in

    stand_in._needs_the_stand_in()
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    there = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp"))
    transport = stand_in._Recording()
    b = broker.Broker(jail.tmp / "m1.sock", private_tmp=jail.tmp, writable=[jail.dir],
                      machines=lambda mid: transport, remote_root=str(there)).start()
    yield {"broker_path": str(jail.tmp / "m1.sock"), "machine": "m1"}, transport
    b.stop()
    shutil.rmtree(there, ignore_errors=True)


@world.needs_sandbox
def test_it_runs_on_a_machine_with_its_account_kept_here(jail, machine, monkeypatch):
    where, transport = machine
    world.write("far", {"accounts": [OWN], "network": {"hosts": ["api.crm.example"]}}, SHELL,
                {"tool/go.sh": 'echo "$CRM_TOKEN" > "$1"; uname -n >> "$1"\n'})
    world.usable("far")
    accounts.save("custom-far.my-crm", {"CRM_TOKEN": KEY})
    said = ran(jail, "far", monkeypatch, **where).splitlines()
    # (What the program has there stands for the key; the way out puts the key in, here.)
    assert said[0] and KEY not in said[0] and len(said) == 2
    assert not any(KEY.encode() in x for x in transport.sent)


@world.needs_sandbox
def test_haskap_in_a_linux_vm_runs_the_version_sent_to_it_and_nothing_else(home):
    # (The commands a Mac's or a Windows computer's Haskap has done in its Linux VM, in a process
    # of their own with none of the person's records, as there.)
    import json
    import os
    import subprocess
    import sys

    world.write("far", argv=SHELL, files={"tool/go.sh": 'echo there > "$1"\n'})
    v = world.usable("far")
    uv = install.toolchains.uv() or os.environ.get("HASKAP_TEST_UV")
    if not uv:
        pytest.skip("needs uv")
    (home / "bin").mkdir()
    (home / "bin" / "uv").symlink_to(uv)
    there = {**os.environ, "HOME": str(home / "vm"), "HASKAP_ROOTS_HOME": str(home / "vm"),
             "XDG_DATA_HOME": str(home / "vm" / "data"), "HASKAP_TOOLCHAINS": str(home / "vm" / "t"),
             "PATH": f"{home / 'bin'}:/usr/bin:/bin"}
    where = store.version_dir("far", v.digest)

    def guest(*args, given="", digest=v.digest):
        p = subprocess.run([sys.executable, "-m", "harness.machines.vm_guest", *args, "--custom",
                            "far", digest, str(where)], input=given, env=there, text=True,
                           capture_output=True, timeout=120, check=False)
        return p.returncode, (p.stdout.splitlines() or [""])[-1], p.stderr

    code, out, err = guest("installed", "custom-far", "--install")
    assert code == 0 and json.loads(out)["installed"].startswith(str(home / "vm")), err
    run = {n: str(home / "r" / n) for n in ("workspace", "outputs_dir", "scratch")}
    for p in run.values():
        os.makedirs(p)
    code, out, err = guest("prepare", given=json.dumps(
        {"entry": "custom-far", "entry_point": "go", "inputs": {}, "connection": "none",
         "model": "", "proxy_port": 0, **run}) + "\n")
    assert code == 0 and json.loads(out)["plan"]["argv"] == [
        "/bin/sh", str(where / "tool" / "go.sh"), run["outputs_dir"] + "/out.txt"], (out, err)
    assert guest("installed", "custom-far", digest="0" * 64)[0] != 0
