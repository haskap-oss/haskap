# tests/entries/test_godot_ai_setup.py
# Purpose: Checks what Godot AI does to the person's own computer through Haskap
#   (adapters/godot_ai_adapter/{sender,upgrade}.py, shim/haskap_setup_mcp.py, shim/haskap_clients.gd):
#   the tools in the jail only say what is wanted; the change shown is exactly what is written,
#   with the old file kept beside it; a file changed meanwhile is worked out again, and written
#   only when the change is still the approved one; for real through the broker, the pinned
#   Godot runs Godot AI's own set-up on copies, for apps with JSON, TOML and YAML settings, takes
#   it out again, leaves Zed to the person, and tells the agent nothing without a yes; its update
#   is planned from a release's own source and installed as this computer's own pin; end to
#   end, the pinned Codex's client_manage call in the pack's run.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from harness.entries import (
    ask_person,
    broker,
    install,
    local_pins,
    packs,
    registry,
    senders,
    upstream,
)
from harness.runtime import winsock_unix
from tests.entries.test_senders import _person, _say

UVX = "#!/bin/sh\nexit 0\n"


def _entry() -> registry.Entry:
    e = registry.get("godot-ai")
    assert e is not None
    return e


def _sender():
    import importlib.util

    spec = importlib.util.spec_from_file_location("haskap_test_godot_sender",
                                                  _entry().adapter_dir / senders.FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ the tools in the jail

@pytest.mark.skipif(sys.platform == "win32", reason="starts it with this computer's Python")
def test_its_tools_only_say_what_is_wanted_and_answer_haskaps_words(tmp_path):
    asked: list[dict] = []
    sock = tmp_path / "ask.sock"
    srv = winsock_unix.unix_listen(str(sock), 4)

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                asked.append(json.loads(conn.makefile("rb").readline()))
                conn.sendall(b'{"sent": true, "text": "Cursor is set up."}\n')

    threading.Thread(target=serve, daemon=True).start()
    shim = _entry().adapter_dir / "shim" / "haskap_setup_mcp.py"
    proc = subprocess.Popen([sys.executable, "-I", "-B", str(shim)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True,
                            env={**os.environ, ask_person.SOCKET_ENV: str(sock)})

    def rpc(n: int, method: str, params: dict) -> dict:
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": method,
                                     "params": params}) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())["result"]

    try:
        assert rpc(1, "initialize", {})["serverInfo"]["name"] == "haskap-godot-ai-setup"
        tools = {t["name"]: t for t in rpc(2, "tools/list", {})["tools"]}
        offered = _entry().manifest.pack.mcp["godot-setup"].tools
        assert set(tools) == set(offered) == {"client_manage", "update_godot_ai"}
        assert tools["client_manage"]["inputSchema"]["properties"]["op"]["enum"] == [
            "status", "configure", "remove"]
        got = rpc(3, "tools/call", {"name": "client_manage", "arguments": {
            "op": "configure", "params": {"client": "cursor"}}})
        assert got == {"content": [{"type": "text", "text": "Cursor is set up."}], "isError": False}
        rpc(4, "tools/call", {"name": "update_godot_ai", "arguments": {}})
        # A call that names no app, or an op it has not, is answered without asking Haskap.
        assert rpc(5, "tools/call", {"name": "client_manage", "arguments": {"op": "remove"}})["isError"]
        assert rpc(6, "tools/call", {"name": "client_manage", "arguments": {"op": "wipe"}})["isError"]
    finally:
        proc.kill()
        proc.wait()
        srv.close()
    assert asked == [{"op": "send", "sender": "godot-ai-clients", "do": "configure",
                      "client": "cursor"}, {"op": "send", "sender": "godot-ai-update"}]


def test_its_server_waits_for_the_person_and_the_editors_own_has_no_client_tool():
    mcp = _entry().manifest.pack.mcp
    assert mcp["godot-setup"].asks and not mcp["godot"].asks
    assert "client_manage" not in mcp["godot"].tools and not mcp["godot"].ops
    assert packs.problems(_entry()) == []


# ------------------------------------------------------------------ what is shown and written

def test_the_change_shown_is_every_difference():
    m = _sender()
    old = '{"a": 1, "mcpServers": {"x": {"command": "x", "env": {"KEY": "secret"}}}}'
    new = json.dumps({"a": 1, "mcpServers": {"x": {"command": "x", "env": {"KEY": "secret"}},
                                             "godot-ai": {"command": "uvx"}}}, indent="\t")
    said, laid_out = m.change(old, new)
    assert said == 'Adds mcpServers > godot-ai:\n{\n  "command": "uvx"\n}' and laid_out
    assert "secret" not in said
    said, _ = m.change(new, old)
    assert said.startswith("Takes out mcpServers > godot-ai:")
    said, _ = m.change('{"a": 1, "b": true}', '{"a": 2, "b": 1}')
    assert said == "Changes a to:\n2\n\nChanges b to:\n1"
    # A new file; and one that is not JSON, by its lines.
    assert m.change("", '{"a": 1}') == ("Adds a:\n1", False)
    said, _ = m.change("# mine\nx = 1\n", "# mine\nx = 1\n\n[mcp_servers.\"godot-ai\"]\n")
    assert said == '+\n+[mcp_servers."godot-ai"]'


@pytest.mark.skipif(sys.platform == "win32", reason="permission bits and links are POSIX's")
def test_a_file_is_written_whole_through_its_link_with_the_old_one_kept(tmp_path):
    m = _sender()
    real = tmp_path / "dotfiles" / "mcp.json"
    real.parent.mkdir()
    real.write_text("old")
    real.chmod(0o640)
    link = tmp_path / "mcp.json"
    link.symlink_to(real)
    m.write(link, b"new", b"old")
    assert link.is_symlink() and real.read_text() == "new" and real.stat().st_mode & 0o777 == 0o640
    kept = real.with_name("mcp.json.backup")
    assert kept.read_text() == "old" and kept.stat().st_mode & 0o777 == 0o640
    with pytest.raises(ValueError, match="changed meanwhile"):
        m.write(link, b"newer", b"old")
    assert real.read_text() == "new"
    # A new file is the owner's alone.
    m.write(tmp_path / "new" / "x.json", b"{}", None)
    assert (tmp_path / "new" / "x.json").stat().st_mode & 0o777 == 0o600
    assert sorted(p.name for p in real.parent.iterdir()) == ["mcp.json", "mcp.json.backup"]


# ------------------------------------------------------------------ for real, in its jail

def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(_entry()) is not None and _bwrap_works()


real = pytest.mark.skipif(not _ready(), reason="Godot AI is not installed here")


# A person's home for a test, with uvx in it, as this process's own (HOME).
@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home" / "jo"
    (h / ".local" / "bin").mkdir(parents=True)
    (h / ".local" / "bin" / "uvx").write_text(UVX)
    (h / ".local" / "bin" / "uvx").chmod(0o755)
    monkeypatch.setenv("HOME", str(h))
    for var in ("XDG_CONFIG_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "OPENCODE_CONFIG",
                "DISABLE_TELEMETRY", "GODOT_AI_DISABLE_TELEMETRY"):
        monkeypatch.delenv(var, raising=False)
    return h


# Returns: (Haskap's answers to each of ``requests`` in turn, the questions asked), the person
#   answering ``choice`` to every one, through the run's ask socket and the real broker.
def _send(tmp_path: Path, *requests: dict, choice: int = 0, meanwhile=None):
    ptmp = Path(tempfile.mkdtemp(prefix="hxgds-", dir="/tmp"))
    n = len(list(tmp_path.glob("run-*")))
    run_dir = tmp_path / f"run-{n}"
    run_dir.mkdir()
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    asked: list[str] = []
    done = threading.Event()
    try:
        made = senders.for_run((_entry(),), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
                               folder=run_dir / "senders")
        if meanwhile:
            inner = made["godot-ai-clients"]
            made["godot-ai-clients"] = lambda req, ask: inner(
                req, lambda q, c: (meanwhile(), ask(q, c))[1])
        with ask_person.serve(run_dir, entry_id="godot-ai", parent=ptmp, senders=made) as svc:
            _person(run_dir, choice, asked, done)
            got = [_say(svc.path, {"op": "send", "sender": "godot-ai-clients", **r})
                   for r in requests]
    finally:
        done.set()
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    # (Nothing of the person's is left in the run's scratch: only what was asked and decided.)
    left = [p.name for p in (run_dir / "senders").rglob("*")] if (run_dir / "senders").exists() else []
    assert left in ([], ["clients.jsonl"])
    return got, asked


@real
def test_an_app_with_no_settings_yet_is_set_up_and_taken_out_again(tmp_path, home):
    (got,), (q,) = _send(tmp_path, {"do": "configure", "client": "cursor"})
    f = home / ".cursor" / "mcp.json"
    entry = json.loads(f.read_text())["mcpServers"]["godot-ai"]
    # Godot AI's own entry: its bridge, by the uvx that is on this computer, at its version.
    assert entry["command"] == str(home / ".local/bin/uvx") and entry["type"] == "stdio"
    assert "godot-ai==4.4.1" in entry["args"] and "attach" in entry["args"]
    assert "--disable-telemetry" not in entry["args"]
    # The question had the file and all of the entry; the agent is not told the home's name.
    assert str(f) in q and "A new file." in q and "usage statistics" in q
    assert json.dumps({"godot-ai": entry}, indent=2) in q
    assert got["sent"] and "~/.cursor/mcp.json" in got["text"] and "jo" not in got["text"]
    assert f.stat().st_mode & 0o777 == 0o600
    # Again: nothing to do, nothing asked. Then out again.
    (again, out), asked = _send(tmp_path, {"do": "configure", "client": "cursor"},
                                {"do": "remove", "client": "cursor"})
    assert not again["sent"] and "already" in again["text"]
    assert out["sent"] and len(asked) == 1 and "Takes out mcpServers > godot-ai" in asked[0]
    assert "godot-ai" not in json.loads(f.read_text()).get("mcpServers", {})


@real
def test_settings_the_person_has_are_kept_as_they_are(tmp_path, home):
    codex = home / ".codex" / "config.toml"
    codex.parent.mkdir()
    codex.write_text('# my notes\nmodel = "gpt-6"\n\n[mcp_servers.mine]\ncommand = "x"\n')
    claude = home / ".claude.json"
    claude.write_text(json.dumps({"oauthAccount": {"token": "hx-secret"}, "numStartups": 12,
                                  "mcpServers": {"mine": {"command": "y"}}}))
    claude.chmod(0o600)
    before = codex.read_text(), claude.read_text()
    (a, b), asked = _send(tmp_path, {"do": "configure", "client": "codex"},
                          {"do": "configure", "client": "claude_code"}, choice=1)
    assert a["sent"] and b["sent"], (a, b)
    assert codex.read_text().startswith(before[0].rstrip()) and "godot-ai" in codex.read_text()
    # (The second choice writes it with Godot AI's usage statistics off.)
    assert "--disable-telemetry" in codex.read_text()
    now = json.loads(claude.read_text())
    assert now.pop("mcpServers") == {"mine": {"command": "y"}, "godot-ai": now_entry(claude)}
    assert now == {"oauthAccount": {"token": "hx-secret"}, "numStartups": 12}
    assert '"numStartups": 12' in claude.read_text() and claude.stat().st_mode & 0o777 == 0o600
    # Nothing else of theirs is in the question; each old file is kept beside the new one.
    assert "hx-secret" not in asked[1] and "my notes" not in asked[0]
    assert (codex.with_name("config.toml.backup").read_text(),
            claude.with_name(".claude.json.backup").read_text()) == before
    # The agent asks which are set up: told on the person's yes.
    (got,), (q,) = _send(tmp_path, {"do": "status"})
    rows = {r["id"]: r for r in json.loads(got["text"])["clients"]}
    assert rows["codex"]["status"] == rows["claude_code"]["status"] == "configured"
    assert rows["cursor"]["status"] == "not_configured" and not rows["cursor"]["installed"]
    assert "Set up for Godot AI: Claude Code, Codex" in q
    (got,), _ = _send(tmp_path, {"do": "status"}, choice=1)
    assert not got["sent"] and "configured" not in got["text"]


def now_entry(claude: Path) -> dict:
    return json.loads(claude.read_text())["mcpServers"]["godot-ai"]


@real
def test_nothing_is_written_on_a_no_or_for_an_app_left_to_the_person(tmp_path, home):
    hermes = home / ".hermes" / "config.yaml"
    hermes.parent.mkdir()
    hermes.write_text("model: x\n")
    zed = home / ".config" / "zed" / "settings.json"
    zed.parent.mkdir(parents=True)
    zed.write_text('{\n  // mine\n  "theme": "One"\n}\n')
    (no, by_hand, unknown), asked = _send(
        tmp_path, {"do": "configure", "client": "hermes"}, {"do": "configure", "client": "zed"},
        {"do": "configure", "client": "notepad"}, choice=2)
    assert not no["sent"] and "chose not to" in no["text"] and hermes.read_text() == "model: x\n"
    assert not by_hand["sent"] and "add by hand" in by_hand["text"]
    assert "context_servers" in by_hand["text"] and "// mine" in zed.read_text()
    assert "Unknown client: notepad" in unknown["text"] and len(asked) == 1
    # And with no way to start Godot AI on this computer, its own words say what to install.
    (home / ".local" / "bin" / "uvx").unlink()
    os.environ["PATH"], kept = "/usr/bin:/bin", os.environ["PATH"]
    try:
        (got,), asked = _send(tmp_path, {"do": "configure", "client": "hermes"})
    finally:
        os.environ["PATH"] = kept
    if not shutil.which("uvx", path="/usr/bin:/bin:/usr/local/bin"):
        assert not got["sent"] and "Install uv" in got["text"] and asked == []


@real
def test_a_file_changed_while_the_person_decides_keeps_that_change(tmp_path, home):
    claude = home / ".claude.json"
    claude.write_text('{"numStartups": 1}')
    (got,), _ = _send(tmp_path, {"do": "configure", "client": "claude_code"},
                      meanwhile=lambda: claude.write_text('{"numStartups": 2}'))
    now = json.loads(claude.read_text())
    assert got["sent"] and now["numStartups"] == 2 and "godot-ai" in now["mcpServers"]
    # Where the change is no longer the approved one, nothing is written.
    theirs = '{"mcpServers": {"godot-ai": {"command": "other"}}}'
    claude.write_text('{"numStartups": 1}')
    (got,), _ = _send(tmp_path, {"do": "configure", "client": "claude_code"},
                      meanwhile=lambda: claude.write_text(theirs))
    assert not got["sent"] and "not the one they approved" in got["text"]
    assert claude.read_text() == theirs


# ------------------------------------------------------------------ its update

NEW = {"tag": "v4.6.6", "commit": "8232ba072fb1052e42479492d6d95ef970bb1dba"}


# A stand-in of a release at ``root``: the pinned source with one tool gone and two added.
def _release(root: Path) -> Path:
    src = _entry().source_dir
    for part in ("src/godot_ai/tools", "plugin/addons/godot_ai/clients"):
        shutil.copytree(src / part, root / part)
    for f in ("plugin/addons/godot_ai/plugin.cfg", "plugin/addons/godot_ai/client_configurator.gd",
              "pyproject.toml"):
        shutil.copyfile(src / f, root / f)
    tools = root / "src/godot_ai/tools"
    (tools / "csg.py").unlink()
    (tools / "extra.py").write_text(
        "def register(mcp):\n    @mcp.tool()\n    async def shader_run(ctx, code: str):\n"
        "        pass\n\n    register_manage_tool(mcp, tool_name=\"voxel_manage\", ops={})\n")
    return root


def test_its_update_takes_what_the_release_changes(tmp_path, monkeypatch):
    from adapters.godot_ai_adapter import upgrade

    e = _entry()
    shipped = e.manifest.pack.mcp["godot"]
    # Every tool the pinned release registers is offered (client_manage by Haskap's own server).
    assert set(upgrade.tools(e.source_dir)) == {*shipped.tools, "client_manage"}
    root = _release(tmp_path / "r")
    monkeypatch.setattr(upgrade, "lock", lambda source, python: f"# for {python}\n")
    p = upgrade.plan(e, root)
    assert p["locks"] == {"requirements.lock": "# for 3.12\n"}
    m = local_pins.patched(e.manifest, {k: v for k, v in p.items() if k != "locks"})
    server = m.pack.mcp["godot"]
    assert "csg_manage" not in server.tools and {"shader_run", "voxel_manage"} <= set(server.tools)
    # What Haskap has not reviewed is checked before every call; what it has stays as it was.
    assert server.code_tools["shader_run"] == "code" and server.code_tools["voxel_manage"] == "params"
    assert server.code_tools["script_create"] == "content"
    assert "client_manage" not in server.tools and m.pack.mcp["godot-setup"].asks
    assert upgrade.newer(NEW, {"tag": "v4.4.1"}) and not upgrade.newer({"tag": "v4.4.1"}, NEW)
    (root / "src/godot_ai/tools/editor.py").unlink()
    with pytest.raises(ValueError, match="editor_state"):
        upgrade.plan(e, root)


# Approved, installed with its own lockfile and applied; going back drops it.
def test_an_approved_update_is_installed_with_its_own_lockfile(tmp_path, monkeypatch):
    from adapters.godot_ai_adapter import upgrade

    installed = []
    monkeypatch.setattr(upstream, "fetch", lambda repo, commit, work, *a, **k: _release(
        Path(work)) and "upstream")
    monkeypatch.setattr(upgrade, "lock", lambda source, python: "anyio==1 --hash=sha256:aa\n")
    monkeypatch.setattr(install, "install", lambda entry, **kw: installed.append(entry) or "ok")
    monkeypatch.setattr(upgrade, "starts", lambda entry: installed.append(entry))
    e = _entry()
    local_pins.approve(e, NEW)
    rec = local_pins.install_upgrade("godot-ai")
    try:
        assert rec["state"] == "ready", rec
        now = registry.get("godot-ai")
        assert now.manifest.upstream.tag == "v4.6.6" == installed[0].manifest.upstream.tag
        assert len(installed) == 2 and installed[0] is installed[1]  # installed, then started
        lock = install._lockfile(now, "requirements.lock")
        assert lock.read_text() == "anyio==1 --hash=sha256:aa\n" and lock.parent == now.lock_dir
        assert install.install_dir(now) != install.install_dir(e)
        assert "locks" not in local_pins.view(now)["local"]
        # A lockfile changed since is refused: the shipped pin is used.
        lock.write_text("anyio==2\n")
        local_pins._APPLIED.clear()
        assert registry.get("godot-ai").manifest.upstream.tag == "v4.4.1"
    finally:
        local_pins.forget("godot-ai")
    assert registry.get("godot-ai").lock_dir is None


class _Ctx:
    def __init__(self, choice):
        self.entry, self.asked, self.choice = _entry(), [], choice

    def ask(self, question, choices):
        self.asked.append((question, choices))
        return {"answered": self.choice is not None, "choice": self.choice}


def test_its_update_asks_the_person_first(monkeypatch):
    from adapters.godot_ai_adapter import upgrade

    m, started = _sender(), []
    monkeypatch.setattr(upgrade, "latest", lambda repo=upgrade.REPO: dict(NEW))
    monkeypatch.setattr(local_pins, "start", lambda i: started.append(i))
    no = _Ctx(1)
    assert not m.update({}, no)["sent"] and not started and local_pins.read("godot-ai") is None
    q, choices = no.asked[0]
    assert "from v4.4.1 to v4.6.6" in q and choices == ["Update", "Not now"]
    try:
        assert m.update({}, _Ctx(0))["sent"] and started == ["godot-ai"]
        assert local_pins.read("godot-ai")["state"] == "approved"
    finally:
        local_pins.forget("godot-ai")
    monkeypatch.setattr(upgrade, "latest", lambda repo=upgrade.REPO: {"tag": "v4.4.1",
                                                                      "commit": "0" * 40})
    same = _Ctx(0)
    assert "newest release" in m.update({}, same)["text"] and not same.asked


# ------------------------------------------------------------------ end to end, on Codex

@pytest.mark.skipif(not _ready() or sys.platform != "linux", reason="Godot AI is not installed here")
def test_codex_jailed_sets_up_an_app_on_the_persons_yes(tmp_path, home, monkeypatch):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, toolchains
    from tests.entries.test_browser_use_mcp_adapter import Checker
    from tests.support.standin_responses import Responses, call, text

    if toolchains.codex() is None:
        pytest.skip("Codex is missing")
    steps = [call("client_manage", {"op": "configure", "params": {"client": "kiro"}},
                  namespace="mcp__godot_setup"), text("Kiro is set up.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    record = tmp_path / "record"
    record.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Set up Kiro to use Godot AI.\n", encoding="utf-8")
    asked: list[str] = []
    done = threading.Event()
    _person(record, 0, asked, done)
    ptmp = Path(tempfile.mkdtemp(prefix="hxgde-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "godot-ai", "build-scene", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-5.4", checker=Checker(record),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, on_event=lambda e: None)
    finally:
        done.set()
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    said = json.dumps([i.get("output") for r in stand.responses()
                       for i in (r["body"].get("input") or [])
                       if isinstance(i, dict) and i.get("type") == "function_call_output"])
    f = home / ".kiro" / "settings" / "mcp.json"
    assert f.is_file(), (outcome.status, outcome.detail[:1500], said[-1500:])
    assert "godot-ai" in json.loads(f.read_text())["mcpServers"]
    assert len(asked) == 1 and str(f) in asked[0] and "Kiro is set up to use Godot AI" in said
