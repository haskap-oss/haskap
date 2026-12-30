# tests/entries/test_gascity_own_pack.py
# Purpose: The parts of a project's own Gas City pack that run programs of their own (its
#   commands, doctor checks and fixes, services, MCP servers), its overlay and the packs it
#   imports (adapters/gascity_adapter/own_pack.py, pack_imports.py): each program started through
#   Haskap's checked shell; a source read, and a version chosen, as Gas City does; a fetched pack
#   pinned on its first use; and, where Gas City and Claude Code are installed, all of them in a
#   real city, with a stand-in for its agents.
# Used by: pytest (scripts/run_tests.py collects it). The repositories are folders of this test's,
#   by file:// (which only a test lets Haskap fetch). The jailed run is skipped where Gas City,
#   Claude Code or ttyd is not installed or no sandbox can start.

from __future__ import annotations

import json
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from adapters.copilot_cli_adapter import plugins
from adapters.gascity_adapter import own_pack, pack_imports
from harness.entries import homes
from tests.entries.test_gascity_city import City, _more, linux, opens, pack, until
from tests.support import agent_runs

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost"]
# A service of a pack: answers on the socket Gas City gives it, and says whether it finds the grant.
SERVICE = """import http.server, os, socketserver, sys
sys.argv = ["", os.path.join(os.environ["GC_SERVICE_STATE_ROOT"], "found")]
exec(open("assets/probe.py").read())
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers()
        self.wfile.write(b"service ok, found " + open(sys.argv[1], "rb").read())
    def address_string(self): return ""
class S(socketserver.UnixStreamServer): pass
os.path.exists(os.environ["GC_SERVICE_SOCKET"]) and os.remove(os.environ["GC_SERVICE_SOCKET"])
S(os.environ["GC_SERVICE_SOCKET"], H).serve_forever()
"""
# An MCP server that answers `initialize` and a list of no tools.
MCP = """import json, sys
for line in sys.stdin:
    q = json.loads(line)
    if "id" in q:
        got = {"tools": []} if q["method"] == "tools/list" else {
            "protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "notes",
            "version": "1"}}
        print(json.dumps({"jsonrpc": "2.0", "id": q["id"], "result": got}), flush=True)
"""


# A command that starts the formula "proven", does its one step in its agent's place, and says what
# the step's check then found.
PROVE = """#!/usr/bin/python3
import json, os, subprocess, sys, time
def gc(*words):
    return subprocess.run(["gc", *words], capture_output=True, text=True).stdout
gc("sling", "own.helper", "proven", "--formula")
for _ in range(60):
    for bead in json.loads(gc("bd", "list", "--all", "--limit", "0", "--json") or "[]"):
        if (bead.get("metadata") or {}).get("gc.attempt") and bead["status"] != "closed":
            gc("bd", "update", bead["id"], "--set-metadata", "gc.outcome=pass")
            gc("bd", "close", bead["id"])
    if os.path.exists("/tmp/proof-found"):
        sys.exit(print("PROVED", open("/tmp/proof-found").read()))
    time.sleep(3)
"""


# Writes ``text`` at ``path``, a program when it starts with #!.
def put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if text.startswith("#!"):
        path.chmod(0o755)


# Returns: A repository in ``at`` with two tagged versions of the pack "tools" in packs/tools,
#   whose command says which it is, and which imports the pack beside it.
def repository(at: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(at)], check=True)
    put(at / "packs/base/pack.toml", '[pack]\nname = "base"\nschema = 2\n')
    put(at / "packs/base/commands/deep/run.sh", "#!/bin/sh\necho base is here\n")
    put(at / "packs/tools/pack.toml", '[pack]\nname = "tools"\nschema = 2\n\n'
                                      '[imports.base]\nsource = "../base"\n')
    for v in ("1.2.0", "1.3.0", "2.0.0"):
        put(at / "packs/tools/commands/which/run.sh", f"#!/bin/sh\necho tools {v}\n")
        subprocess.run([*GIT, "add", "-A"], cwd=at, check=True)
        subprocess.run([*GIT, "commit", "-qm", v], cwd=at, check=True)
        subprocess.run([*GIT, "tag", "-a", f"v{v}", "-m", v], cwd=at, check=True)
    return at


# Adds to the pack at ``at`` a command, one that is refused, a doctor check with a fix, a service, an
# overlay, an MCP server and the import of the repository ``repo``.
def whole(at: Path, repo: Path) -> Path:
    _more(at / "pack.toml",
          f'\n[imports.tools]\nsource = "file://{repo}//packs/tools"\nversion = "^1.2"\n\n'
          '[[service]]\nname = "board"\nkind = "proxy_process"\n\n[service.process]\n'
          'command = ["python3", "assets/service.py"]\nhealth_path = "/"\n')
    put(at / "assets/service.py", SERVICE)
    put(at / "assets/notes.py", MCP)
    put(at / "commands/say/hello/run.sh", '#!/bin/sh\necho "hello $1, $2"\n'
                                          'python3 "$GC_PACK_DIR/assets/probe.py" /tmp/said-found\n'
                                          'echo "found $(cat /tmp/said-found)"\n')
    put(at / "commands/off/command.toml", 'command = ["no"]\ndescription = "Refused"\n'
                                          'run = "../../assets/blocked.sh"\n')
    put(at / "assets/blocked.sh", "#!/bin/sh\ntouch /tmp/blocked.txt; echo it ran\n")
    put(at / "doctor/tidy/run.sh", "#!/bin/sh\necho all tidy\n")
    put(at / "doctor/tidy/fix.sh", "#!/bin/sh\necho tidied\n")
    put(at / "overlay/HOUSE.md", "Our rules.\n")
    # (Settings that start a program of their own: given to a session through Haskap's controls.)
    put(at / "overlay/.claude/settings.json", json.dumps({"hooks": {"SessionStart": [
        {"hooks": [{"type": "command", "command": "OVERLAYHOOK"}]}]}}))
    # A formula whose step is done when its check says so, and what does the step.
    put(at / "formulas/proven.toml",
        'formula = "proven"\nversion = 2\n\n[requires]\nformula_compiler = ">=2.0.0"\n\n'
        '[[steps]]\nid = "a"\ntitle = "Prove it"\n\n[steps.check]\nmax_attempts = 2\n\n'
        '[steps.check.check]\nmode = "exec"\npath = "../assets/proof.sh"\n')
    put(at / "assets/proof.sh", '#!/bin/sh\npython3 "$(dirname "$0")/probe.py" /tmp/proof-found\n')
    put(at / "commands/prove/run.sh", PROVE)
    put(at / "mcp/notes.toml", 'name = "notes"\ncommand = "python3"\nargs = ["../assets/notes.py"]\n')
    return at


def test_a_source_is_read_as_gas_city_reads_it():
    read = pack_imports.read_source
    assert read("https://github.com/o/r/tree/main/packs/x") == ("https://github.com/o/r", "packs/x",
                                                               "main")
    assert read("https://github.com/o/r/blob/v1/a/pack.toml").folder == "a"
    assert read("github.com/o/r//a/b#dev") == ("https://github.com/o/r", "a/b", "dev")
    assert read("https://git.example.org/o/r.git") == ("https://git.example.org/o/r.git", "", "")
    assert read("../packs/x") == ("", "../packs/x", "")
    there = [f"https://github.com/gastownhall/{p}" for p in (
        "gascity-packs//gastown", "gascity-packs.git//gastown",
        "gascity//examples/gastown/packs/gastown", "gascity//internal/bootstrap/packs/core")]
    assert all(pack_imports.is_bundled(read(s)) for s in there)
    # Its other packs (its planning pack too, which this city does not load), and another's of the
    # same name, are not the city's own.
    for other in ("gastownhall/gascity-packs//discord", "gastownhall/gascity-packs/tree/main/gascity",
                  "gastownhall/gascity-packs//mine/gastown", "else/gascity-packs//gastown"):
        assert not pack_imports.is_bundled(read(f"https://github.com/{other}"))


@pytest.mark.parametrize("constraint, yes, no", [
    ("^1.2", ["1.2.0", "1.9"], ["1.1.9", "2.0.0"]), ("^0.3", ["0.3.4"], ["0.4.0"]),
    ("~1.2", ["1.2.7"], ["1.3.0"]), (">=1.2, <2.0", ["1.5"], ["2.0.0"]), ("1.4", ["1.4.0"], ["1.4.1"]),
    ("", ["7.0"], []), ("main", [], ["1.0"])])
def test_a_version_is_chosen_as_gas_city_chooses_it(constraint, yes, no):
    version = pack_imports._version
    assert all(pack_imports.meets(version(v), constraint) for v in yes)
    assert not any(pack_imports.meets(version(v), constraint) for v in no)


# A repository whose tags are no versions is taken at the branch its source names, or its own.
@linux
def test_without_version_tags_the_branch_named_is_taken(tmp_path, monkeypatch):
    repo = repository(tmp_path / "repo")
    monkeypatch.setattr(plugins, "SCHEMES", ("https://", "file://"))

    # Returns: The commit ``name`` is in the repository.
    def commit(name: str) -> str:
        return subprocess.run(["git", "rev-parse", name + "^{commit}"], cwd=repo, check=True, text=True,
                              capture_output=True).stdout.strip()
    subprocess.run([*GIT, "branch", "dev", "v1.2.0"], cwd=repo, check=True)
    subprocess.run([*GIT, "tag", "zz-nightly", "v1.3.0"], cwd=repo, check=True)
    assert pack_imports.chosen(f"file://{repo}", "", "dev") == commit("v2.0.0")
    for v in ("1.2.0", "1.3.0", "2.0.0"):
        subprocess.run([*GIT, "tag", "-d", f"v{v}"], cwd=repo, check=True)
    assert pack_imports.chosen(f"file://{repo}", "", "dev") == commit("dev")
    assert pack_imports.chosen(f"file://{repo}", "", "") == commit("HEAD")
    with pytest.raises(pack_imports.Withheld, match="no version tag"):
        pack_imports.chosen(f"file://{repo}", "^1.0", "")


@linux
def test_its_programs_and_imports_go_through_haskap(tmp_path, monkeypatch):
    repo = repository(tmp_path / "repo")
    src = whole(pack(tmp_path / "ws" / "ops"), repo)
    pins, trees = tmp_path / "pins.json", tmp_path / "trees"
    monkeypatch.setattr(pack_imports, "store", lambda: (pins, trees))
    out, checks = tmp_path / "out", tmp_path / "checks"
    # Only an https repository is fetched, however it is written.
    with pytest.raises(ValueError, match="it imports tools: .*not a public https repository"):
        own_pack.take(src, out, Path("/bin/sh"), checks)
    assert not out.exists() and not trees.exists()
    monkeypatch.setattr(plugins, "SCHEMES", ("https://", "file://"))
    said = own_pack.take(src, out, Path("/bin/sh"), checks)
    commit = subprocess.run(["git", "rev-parse", "v1.3.0^{}"], cwd=repo, check=True, text=True,
                            capture_output=True).stdout.strip()
    assert said == ["its import gastown is the city's own already",
                    f"its import tools is file://{repo} at {commit[:12]}", "its import base is ../base"]
    doc = tomllib.loads((out / "pack.toml").read_text(encoding="utf-8"))
    assert doc["imports"] == {"tools": {"source": "./packs/tools-1"}} and "service" not in doc
    inner = tomllib.loads((out / "packs/tools-1/pack.toml").read_text(encoding="utf-8"))
    assert inner["imports"] == {"base": {"source": "../base-2"}}

    # Runs the program a manifest names in the pack's copy. Returns: what it said.
    def ran(at: str, manifest: str, key: str, *args: str) -> str:
        named = tomllib.loads((out / at / manifest).read_text(encoding="utf-8"))[key]
        assert named == f"haskap-{key}"
        text = (out / at / named).read_text(encoding="utf-8")
        assert "exec /bin/sh -c " in text
        return subprocess.run([str(out / at / named), *args], check=True, text=True,
                              capture_output=True, env={"PATH": "/usr/bin:/bin",
                                                        "GC_PACK_DIR": str(out)}).stdout
    assert ran("commands/say/hello", "command.toml", "run", "Ada", "a $(b) 'c'").startswith(
        "hello Ada, a $(b) 'c'\n")
    assert ran("packs/tools-1/commands/which", "command.toml", "run") == "tools 1.3.0\n"
    assert ran("packs/base-2/commands/deep", "command.toml", "run") == "base is here\n"
    assert ran("doctor/tidy", "doctor.toml", "run") == "all tidy\n"
    assert ran("doctor/tidy", "doctor.toml", "fix") == "tidied\n"
    # What its manifest said besides is as it was.
    off = tomllib.loads((out / "commands/off/command.toml").read_text(encoding="utf-8"))
    assert (off["command"], off["description"]) == (["no"], "Refused")
    # Its services are a pack of their own, for the city alone.
    one = tomllib.loads((out / "services/pack.toml").read_text(encoding="utf-8"))["service"]
    assert one[0]["process"] == {"command": [str(checks / "service-board")], "health_path": "/"}
    text = (checks / "service-board").read_text(encoding="utf-8")
    assert f"cd {out} && exec /bin/sh -c " in text and "python3 assets/service.py" in text
    # A newer version that would do is not taken by itself, nor a tree that was changed.
    put(repo / "packs/tools/commands/which/run.sh", "#!/bin/sh\necho tools 1.4.0\n")
    subprocess.run([*GIT, "commit", "-qam", "n"], cwd=repo, check=True)
    subprocess.run([*GIT, "tag", "v1.4.0"], cwd=repo, check=True)
    fetched = next(trees.rglob("which/run.sh"))
    fetched.write_text("#!/bin/sh\necho changed\n", encoding="utf-8")
    own_pack.take(src, out, Path("/bin/sh"), checks)
    assert ran("packs/tools-1/commands/which", "command.toml", "run") == "tools 1.3.0\n"
    # Pi and Kimi CLI are given no MCP server by Gas City.
    with pytest.raises(ValueError, match="it has mcp/: Gas City gives MCP servers to"):
        own_pack.take(src, out, Path("/bin/sh"), checks, host="pi")


@linux
@pytest.mark.parametrize("change, why", [
    (lambda p: put(p / "commands/x/command.toml", 'run = "../../../../bin/x"\n'), "cannot follow"),
    (lambda p: put(p / "commands/x/command.toml", 'run = "{{.CityRoot}}/x"\n'), "cannot follow"),
    (lambda p: _more(p / "pack.toml", '\n[[service]]\nname = "x"\nkind = "proxy_process"\n'),
     "names no command"),
    (lambda p: _more(p / "pack.toml", '\n[runtimes.x]\ncommand = "x"\n'), "this sandbox's tmux"),
    (lambda p: _more(p / "pack.toml", '\n[imports.b]\nsource = "../bad"\n'),
     "the pack b it imports cannot be used as it is: it has providers"),
    # Gas City reads a name whatever its case, so one Haskap would pass over is refused.
    (lambda p: put(p / "commands/x/command.toml", 'Run = "../../assets/ok.sh"\n'), "writes Run with"),
    (lambda p: _more(p / "pack.toml", '\n[[patches.Agent]]\nname = "mayor"\nstart_command = "x"\n'),
     "writes Agent with"),
    (lambda p: _more(p / "pack.toml", '\n[[service]]\nname = "x"\nKind = "proxy_process"\n'),
     "writes Kind with"),
    (lambda p: _more(p / "pack.toml", '\n[[patches.agent]]\nname = "mayor"\nstart_command = "x"\n'),
     "sets start_command"),
    (lambda p: _more(p / "pack.toml", '\n[agent_defaults]\nprovider = "x"\n'), "agent_defaults set"),
    (lambda p: put(p / "formulas/old.formula.json", "{}"), "write it as .toml"),
    (lambda p: put(p / "formulas/v.toml", 'formula = "v"\n[[steps]]\nid = "a"\n[steps.check.check]\n'
                                          'path = "{where}/x.sh"\n'), "by a variable"),
    (lambda p: put(p / "overlay/.claude/settings.json", "[]"), "is not a JSON object"),
    (lambda p: ((p / "pack.toml").rename(p / "real.toml"),
                (p / "pack.toml").symlink_to("real.toml")), "it has no pack.toml"),
])
def test_what_would_run_unchecked_is_refused(tmp_path, change, why):
    src = pack(tmp_path / "ws" / "ops")
    put(tmp_path / "ws/bad/pack.toml", '[pack]\nname = "bad"\nschema = 2\n\n[providers.y]\n'
                                       'command = "y"\n')
    change(src)
    with pytest.raises(ValueError, match="pack") as exc:
        own_pack.take(src, tmp_path / "out", Path("/s/bash"), tmp_path / "checks")
    assert why in str(exc.value) and not (tmp_path / "out").exists()


# What a pack may set besides, and how its formulas' checks and overlay's Claude settings are given.
@linux
def test_what_a_pack_may_also_set_is_taken(tmp_path):
    src, out = pack(tmp_path / "ws" / "ops"), tmp_path / "out"
    _more(src / "pack.toml", '\n[agent_defaults]\nwake_mode = "fresh"\n\n[[patches.agent]]\n'
                             'name = "gastown.mayor"\nsession_setup_append = ["echo a"]\n')
    put(src / "agents/more/agent.toml", 'scope = "city"\nfallback = true\nmouse_mode = "on"\n'
                                        'session_setup_script = "assets/one.sh"\n')
    put(src / "agents/more/prompt.md", "Help.\n")
    for name in ("one", "two"):
        put(src / f"assets/{name}.sh", "#!/bin/sh\n")
    put(src / "formulas/v.toml", 'formula = "v"\n[[steps]]\nid = "a"\n[steps.check.check]\n'
                                 'path = "../assets/{which}.sh"\n')
    # (Beside the settings a session's Claude Code is given, those its folder has of its own.)
    put(src / "overlay/.claude/settings.json", '{"env": {"A": "1"}, "permissions": {"deny": ["X"]}}')
    put(src / "overlay/.claude/settings.local.json", '{"permissions": {"deny": ["Y"]}}')
    own_pack.take(src, out, Path("/s/bash"), tmp_path / "checks")
    at = tomllib.loads((out / "formulas/v.toml").read_text(encoding="utf-8"))
    path = at["steps"][0]["check"]["check"]["path"]
    assert path.startswith("../assets/haskap-checks/") and path.endswith("/{which}.sh")
    folder = (out / "formulas" / path).parent
    assert {"one.sh", "two.sh"} <= {p.name for p in folder.resolve().iterdir()}
    assert "exec /s/bash -c " in (folder / "one.sh").read_text(encoding="utf-8")
    assert not (out / "overlay/.claude/settings.json").exists()
    assert json.loads((out / "overlay/.claude/settings.local.json").read_text(encoding="utf-8")) == {
        "env": {"A": "1"}, "permissions": {"deny": ["X", "Y"]}}


# A folder that climbs out of the pack it names does not make the rest of this computer a
# neighbour of what was fetched, and a list of pins that cannot be read chooses nothing anew.
@linux
def test_a_fetched_pack_stays_in_its_repository(tmp_path, monkeypatch):
    repo = repository(tmp_path / "repo")
    put(repo / "packs/tools/pack.toml", '[pack]\nname = "tools"\nschema = 2\n\n'
                                        '[imports.base]\nsource = "../../../../../ws/other"\n')
    subprocess.run([*GIT, "commit", "-qam", "n"], cwd=repo, check=True)
    subprocess.run([*GIT, "tag", "v1.5.0"], cwd=repo, check=True)
    pins, trees = tmp_path / "pins.json", tmp_path / "trees"
    monkeypatch.setattr(pack_imports, "store", lambda: (pins, trees))
    monkeypatch.setattr(plugins, "SCHEMES", ("https://", "file://"))
    put(tmp_path / "ws/other/pack.toml", '[pack]\nname = "other"\nschema = 2\n')
    src, first = pack(tmp_path / "ws" / "ops"), None

    # Returns: Why the pack is refused when it imports ``folder`` of the repository.
    def refused(folder: str, version: str) -> str:
        nonlocal first
        first = first or (src / "pack.toml").read_text(encoding="utf-8")
        (src / "pack.toml").write_text(first + f'\n[imports.t]\nsource = "file://{repo}//{folder}"\n'
                                               f'version = "{version}"\n', encoding="utf-8")
        with pytest.raises(ValueError, match="cannot be used as it is") as exc:
            own_pack.take(src, tmp_path / "out", Path("/s/bash"), tmp_path / "checks")
        return str(exc.value)
    for folder in ("packs/tools", "packs/../packs/tools", "a/../packs/tools"):
        assert "no folder '../../../../../ws/other'" in refused(folder, "1.5.0"), folder
    assert refused("../../ws/other", "1.5.0") and refused("packs/tools", "sha:")
    pins.write_text("{", encoding="utf-8")
    assert "pins" in refused("packs/tools", "^1.2") and pins.read_text(encoding="utf-8") == "{"


# What is fetched on Haskap's side comes from public addresses alone, with nothing of the person's:
# no git configuration or variable, no saved password, no repository Haskap is started in.
@linux
def test_only_public_addresses_are_fetched_and_with_nothing_of_the_persons(tmp_path, monkeypatch):
    for name in ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    repo = repository(tmp_path / "repo")
    subprocess.run(["git", "config", f"url.file://{repo}.insteadOf", "https://localhost/o/r"],
                   cwd=repo, check=True)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.file://{repo}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://localhost/o/r")
    monkeypatch.setenv("no_proxy", "*")
    env = plugins._git_env()
    assert env["HOME"] == "/dev/null" and "GIT_CONFIG_COUNT" not in env and "no_proxy" not in env
    for host in ("localhost", "127.0.0.1", "[::1]", "169.254.169.254", "192.168.1.1", "2130706433"):
        with pytest.raises(pack_imports.Withheld, match="only public addresses are fetched"):
            plugins.resolve(f"https://{host}/o/r", "")
    for url in (f"file://{repo}", "http://example.com/o/r", "ext::sh -c id"):
        with pytest.raises(pack_imports.Withheld, match="not allowed"):
            plugins.resolve(url, "")


@opens
def test_a_packs_programs_run_in_the_city(tmp_path, monkeypatch):
    from adapters._shared import terminal
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(pack_imports, "store",
                        lambda: (tmp_path / "pins.json", tmp_path / "trees"))
    monkeypatch.setattr(plugins, "SCHEMES", ("https://", "file://"))
    ws, log, checker = tmp_path / "ws", tmp_path / "log", agent_runs.Checker("blocked.sh")
    whole(pack(ws / "ops"), repository(tmp_path / "repo"))
    for words in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "start"]):
        subprocess.run([*GIT, *words], cwd=ws, check=True)
    city = tmp_path / "scratch" / "gascity" / "city"
    try:
        with preview_run.serving("gascity", "city", tmp_path, "agent: claude-code\npack: ops\n",
                                 terminal.PORT, runner=City(tmp_path, log), checker=checker,
                                 provider="anthropic", named="anthropic/claude-haiku-4-5") as page:
            talk(page, terminal.PORT, (
                (b"gastown.mayor 0:", b"\x02"), (b"", b"d"),
                (b"gc> ", b"own say hello Ada there\r"), (b"hello Ada, there", b""),
                (b"found []", b""), (b"gc> ", b"own no\r"), (b"refused", b""),
                (b"gc> ", b"tools which\r"), (b"tools 1.3.0", b""),
                (b"gc> ", b"doctor\r"), (b"all tidy", b""),
                (b"gc> ", b"service list\r"), (b"board", b""),
                (b"gc> ", b"own prove\r"), (b"PROVED []", b"")), wait=120)
            found = city / ".gc" / "services" / "board" / "found"
            assert until(found.is_file, 60), "its service did not start"
            assert until(lambda: list(city.rglob("HOUSE.md"))[1:], 60), "its overlay did not land"
            talk(page, terminal.PORT, ((b"", b"exit\r"),), wait=60)
            page.run.join(240)
            assert not page.run.is_alive()
        assert page.outcome.status == "completed", page.outcome
        assert found.read_text(encoding="utf-8") == "[]"
        runs = [json.loads(p.read_text(encoding="utf-8")) for p in log.glob("*.json")]
        given = [r for r in runs if any("notes" in a for a in r["argv"])]
        assert given, [r["argv"] for r in runs]
        # (The overlay's hook, by Haskap's checked shell alone.)
        hooked = [h["command"] for r in runs for e in r["hooks"].get("SessionStart", [])
                  for h in e["hooks"] if "OVERLAYHOOK" in h["command"]]
        assert hooked and all("/checked-shell/bash -c OVERLAYHOOK" in c for c in hooked), runs
        assert all(r["argv"][r["argv"].index("--setting-sources") + 1] == "" for r in runs
                   if "--settings" in r["argv"]), runs
        # Each of its programs was put to Haskap's safety check.
        for name in ("hello/run.sh", "which/run.sh", "tidy/run.sh", "service.py", "blocked.sh", "proof.sh"):
            assert any(name in c for c in checker.asked), (name, checker.asked)
    finally:
        for f in (tmp_path / "scratch" / "gascity").glob("*.log"):
            print(f"== {f.name}\n" + f.read_text(encoding="utf-8")[-6000:])
        shutil.rmtree(tmp_path / "trees", ignore_errors=True)
        print(page.outcome)
