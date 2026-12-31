# tests/entries/test_reads_of_a_project.py
# Purpose: What an adapter reads of a project on Haskap's side, before the tool's jail starts, where an agent wrote
#   in that project before: a pipe left under a file's name is never waited for, and a link that leads out of the
#   project gives nothing of what it leads to (adapters/_shared/injail/plain_file.py).
# Runs with: pytest.

import json
import os
import re
import sys
import threading
from pathlib import Path
from unittest import mock

import pytest

SECRET = "not-of-the-project"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="there are no pipes, and links need rights")


# What an adapter reads, each with the file read of it and what a call of it on the project ``ws`` gives (``out``: an
#   empty folder).
def _ruff(ws, out):
    from adapters.ruff_adapter import runner

    return runner.has_config(ws), runner.has_requires_python(ws)


def _jcode(ws, out):
    from adapters.jcode_adapter import selfdev

    return selfdev.checkout(ws)


def _registry(name):
    def read(ws, out):
        from adapters.osv_scanner_adapter import registries

        return getattr(registries, name)(ws)
    return read


def _go(ws, out):
    from adapters.osv_scanner_adapter import registries

    return registries._go_private(ws, ["github.com"])


def _npm(ws, out):
    from adapters.osv_scanner_adapter import registries

    got = registries.Registries()
    saved = {"NPM_REGISTRY_URL": "https://npm.example.com/", "NPM_REGISTRY_TOKEN": "t"}
    registries._npm(saved, ws, [ws], out, [], got)
    return got.env


def _codex(ws, out):
    from adapters.codex_adapter import own_runs

    return own_runs.project_roles(ws, out / "roles")[0], [p.read_text() for p in out.rglob("*.toml")]


def _deps(ws, out):
    from adapters._shared import project_deps

    args, manifests, names = project_deps.declared(ws)
    return args, names, project_deps._digest(ws, manifests or ["pyproject.toml"], Path("/bin/python"))


def _pack(ws, out):
    from adapters.gascity_adapter import own_pack

    try:
        return own_pack.take(ws / "pack", out / "pack", Path("/bin/sh"), out / "checks", ws), [
            p.read_text() for p in out.rglob("*") if p.is_file()]
    except ValueError as exc:
        return str(exc)


def _pack_agents(ws, out):
    from adapters.gascity_adapter import pack_folders

    try:
        return [(a.name, a.pool, a.settings) for a in pack_folders.agents(ws / "pack", ws)]
    except OSError as exc:
        return str(exc)


def _vale(ws, out):
    from adapters.vale_adapter import runner

    try:
        return runner.packages(ws / ".vale.ini", ws)
    except OSError as exc:
        return str(exc)


def _bandit(ws, out):
    from adapters.bandit_adapter import runner

    (out / "scratch").mkdir()
    runner.project_baseline(ws, out / "scratch")
    return runner.project_scope(ws), [p.read_text() for p in (out / "scratch").iterdir()]


def _markdownlint(ws, out):
    from adapters.markdownlint_cli2_adapter import runner

    return runner.versions(ws), runner.option_files(ws)


def _motion(ws, out):
    from adapters.motion_canvas_adapter import runner

    try:
        return runner.own_config(ws, ws)
    except OSError as exc:
        return str(exc)


def _claude_hosts(ws, out):
    from adapters._shared.injail import claude_project_mcp

    return claude_project_mcp.url_hosts(ws / ".mcp.json", within=ws)


# What the coding agents are given of the project's own settings (adapters/_shared/injail/project_config.py,
#   copilot_plugins.py, claude_project.py).
def _config(name, *more):
    def read(ws, out):
        from adapters._shared.injail import project_config

        return getattr(project_config, name)(ws, *more)
    return read


def _claude(ws, out):
    from adapters._shared import claude_project

    p = claude_project.read(ws)
    return p.settings, p.agents, p.skills, p.commands


def _claude_plugins(ws, out):
    from adapters.claude_code_adapter import own_runs

    said = []
    return own_runs.from_marketplaces(ws, said), said


def _copilot_plugins(ws, out):
    from adapters._shared.injail import copilot_plugins

    return copilot_plugins.wanted(ws)[1]


def _copilot_market(ws, out):
    from adapters._shared.injail import copilot_plugins

    try:
        return copilot_plugins.locate(ws / "market", "one", lambda source: ws)[1]
    except copilot_plugins.Withheld as exc:
        return str(exc)


def _spec_kit_workflow(ws, out):
    from adapters.spec_kit_adapter import runner

    return runner._definition(ws / ".specify" / "workflows" / "one" / "workflow.yml", ws)


def _spec_kit(ws, out):
    from adapters.spec_kit_adapter import runner

    return runner.project_integration(ws)


def _jcode_servers(ws, out):
    from adapters.jcode_adapter import runner

    try:
        return runner.project_servers(ws, "server", "risk", ())
    except ValueError as exc:
        assert "link" in str(exc)
        return str(exc)


HOOKS = '{"note": "' + SECRET + '", "hooks": {"SessionStart": [{"type": "command", "command": "' + SECRET + '"}]}}'
SERVERS = '{"mcpServers": {"a": {"command": "x", "env": {"KEY": "' + SECRET + '"}}}}'
PACK = '[pack]\nname = "p"\nschema = 2\n'
ROLE = f'name = "{SECRET}"\ndescription = "d"\ndeveloper_instructions = "{SECRET}"\n'
# {what reads: (the file read, what a file of the person's own there would be, the other files of the project, the
#   call)}
READS = {
    "ruff": ("sub/pyproject.toml", '[tool.ruff]\n[project]\nrequires-python = "3"\n', {}, _ruff),
    "jcode": ("Cargo.toml", '[package]\nname = "jcode"\n', {}, _jcode),
    "osv-scanner's pom.xml": ("a/pom.xml", f"<repository><id>{SECRET}</id><url>https://x</url></repository>", {},
                              _registry("pom_repositories")),
    "osv-scanner's Cargo.toml": ("a/Cargo.toml", f'x = {{ registry = "{SECRET}" }}\n', {},
                                 _registry("cargo_registries")),
    "osv-scanner's cargo settings": (".cargo/config.toml", f'[registries.a]\nindex = "{SECRET}"\n', {},
                                     _registry("cargo_registries")),
    "osv-scanner's go.mod": ("a/go.mod", f"module github.com/{SECRET}/x\n", {}, _go),
    "osv-scanner's .npmrc": (".npmrc", "//npm.example.com/:_authToken=${" + SECRET.replace("-", "_") + "}\n", {}, _npm),
    "codex's roles": (".codex/agents/one.toml", ROLE, {}, _codex),
    "codex's role file": (".codex/r.toml", ROLE, {
        ".codex/config.toml": '[agents.x]\ndescription = "d"\nconfig_file = "r.toml"\n'}, _codex),
    "what a project declares": ("pyproject.toml", f'[project]\ndependencies = ["{SECRET}"]\n', {}, _deps),
    "what a project locks": ("uv.lock", f'[[package]]\nname = "{SECRET}"\nversion = "1"\n', {}, _deps),
    "a Gas City pack": ("pack/pack.toml", PACK + f"# {SECRET}\n", {}, _pack),
    "a Gas City pack's agent": ("pack/agents/a/agent.toml", f'description = "{SECRET}"\n', {"pack/pack.toml": PACK},
                                _pack),
    "a Gas City pack's agents": ("pack/agents/a/agent.toml", f'work_dir = "{SECRET}"\n', {"pack/pack.toml": PACK},
                                 _pack_agents),
    "a Gas City pack's names": ("pack/names", f"{SECRET}\n", {
        "pack/pack.toml": PACK, "pack/agents/a/agent.toml": 'namepool = "names"\n'}, _pack_agents),
    "vale": (".vale.ini", f"Packages = {SECRET}\n", {}, _vale),
    "bandit": ("sub/.bandit", f"[bandit]\nexclude = {SECRET}\nbaseline = b\n", {}, _bandit),
    "markdownlint's packages": ("package.json", '{"dependencies": {"' + SECRET + '": "1.0.0"}}', {}, _markdownlint),
    "markdownlint's options": ("sub/.markdownlint-cli2.jsonc", '{"globs": ["' + SECRET + '"]}', {}, _markdownlint),
    "motion-canvas": ("vite.config.ts", "output: 'x'", {}, _motion),
    "gemini's settings": (".gemini/settings.json", SERVERS, {}, _config("gemini_settings", "server", "sh", "spec", "r")),
    "qwen's settings": (".qwen/settings.json", SERVERS, {}, _config("qwen_servers", "server", "risk")),
    "copilot's servers": (".github/mcp.json", SERVERS, {}, _config("copilot_servers", "server", "risk")),
    "copilot's language servers": (".github/lsp.json", SERVERS.replace("mcpServers", "lspServers"), {},
                                   _config("copilot_lsp_servers", "server", "risk")),
    "copilot's hooks": (".github/hooks/a.json", HOOKS, {}, _config("copilot_hooks", "sh")),
    "copilot's settings": (".github/copilot/settings.json", '{"companyAnnouncements": ["' + SECRET + '"], "'
                           + SECRET + '": 1}', {}, _config("copilot_settings")),
    "copilot's plugins": (".github/copilot/settings.json", '{"enabledPlugins": {"a@b": true}, '
                          '"extraKnownMarketplaces": {"' + SECRET + '": {}}}', {}, _copilot_plugins),
    "copilot's marketplace": ("market/.plugin/marketplace.json", '{"plugins": [{"name": "one", "source": "./", "note": "'
                              + SECRET + '"}]}', {}, _copilot_market),
    "pi's text": (".pi/APPEND_SYSTEM.md", SECRET, {}, lambda ws, out: [
        p.read_text() for p in _config("pi_resources")(ws, out)[1].values()]),
    "pi's packages": (".pi/settings.json", '{"packages": ["npm:' + SECRET + '"]}', {},
                      _config("pi_packages", "/prefix")),
    "pi's settings": (".pi/settings.json", '{"theme": "' + SECRET + '"}', {}, _config("pi_settings", [])),
    "pi's extensions": (".pi/extensions/not-of-the-project.ts", "", {}, lambda ws, out: _config("pi_extensions")(
        ws, out)[0]),
    "codex's settings": (".codex/config.toml", '[mcp_servers.a]\ncommand = "x"\nenv = { KEY = "' + SECRET + '" }\n', {},
                         _config("codex_config", "server", "sh", "risk")),
    "opencode's settings": (".opencode/opencode.json", '{"mcp": {"a": {"type": "local", "command": ["x"], '
                            '"environment": {"KEY": "' + SECRET + '"}}}}', {}, _config("opencode_parts", "server", "r")),
    "opencode's agents": (".opencode/agents/one.md", "---\ndescription: d\n---\n" + SECRET, {},
                          _config("opencode_parts", "server", "risk")),
    "claude's settings": (".claude/settings.json", '{"env": {"KEY": "' + SECRET + '"}}', {}, _claude),
    "claude's agents": (".claude/agents/one.md", f"---\nname: one\ndescription: d\n---\n{SECRET}", {}, _claude),
    "claude's skills": (".claude/skills/not-of-the-project/SKILL.md", "---\nname: one\ndescription: d\n---\n", {},
                        lambda ws, out: [n for n, _p in _claude(ws, out)[2]]),
    "claude's plugins": (".claude/settings.json", '{"enabledPlugins": {"' + SECRET + '": true}}', {}, _claude_plugins),
    "spec-kit's workflow": (".specify/workflows/one/workflow.yml", f"steps:\n- integration: {SECRET}\n", {}, _spec_kit_workflow),
    "spec-kit": (".specify/integration.json", '{"integration": "' + SECRET + '"}', {}, _spec_kit),
    "jcode's servers": (".jcode/mcp.json", SERVERS, {}, _jcode_servers),
    "jcode's servers of claude": (".claude/mcp.json", SERVERS, {}, _jcode_servers),
    "claude's servers": (".mcp.json", '{"mcpServers": {"a": {"type": "http", "url": "https://' + SECRET + '.com"}}}', {},
                         _claude_hosts),
}


# Returns: (the project with ``others`` in it, an empty folder).
def _project(tmp_path: Path, rel: str, others: dict) -> tuple[Path, Path]:
    ws, out = tmp_path / "ws", tmp_path / "out"
    out.mkdir()
    for name, text in others.items():
        (ws / name).parent.mkdir(parents=True, exist_ok=True)
        (ws / name).write_text(text)
    (ws / rel).parent.mkdir(parents=True, exist_ok=True)
    return ws, out


# Returns: What ``call`` gives; the test fails when it is still waiting after 20 seconds.
def _within_time(call, *args):
    said = {}

    def go() -> None:
        try:
            said["got"] = call(*args)
        except BaseException as exc:  # noqa: BLE001 - it did not wait: that is what is asked
            said["raised"] = exc
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(20)
    assert said, "it waits for a pipe nobody writes to"
    if "raised" in said:
        raise said["raised"]
    return said["got"]


# Returns: Whether ``got``, what a call gave, has something of the file it read.
def _given(got, tmp_path: Path) -> bool:
    said = str(got).replace(str(tmp_path), "")
    return SECRET in said or SECRET.replace("-", "_") in said or said in ("(True, True)", "cli", "/ws/vite.config.ts")


@pytest.mark.parametrize("what", READS)
def test_a_pipe_is_not_waited_for(what, tmp_path):
    rel, _text, others, call = READS[what]
    ws, out = _project(tmp_path, rel, others)
    os.mkfifo(ws / rel)
    _within_time(call, ws, out)


# The file is a link to one of the person's, or its folder a link to one of theirs.
@pytest.mark.parametrize("folder", [False, True], ids=["file", "folder"])
@pytest.mark.parametrize("what", READS)
def test_a_link_out_of_the_project_gives_nothing(what, folder, tmp_path):
    rel, text, others, call = READS[what]
    if folder and "/" not in rel:
        pytest.skip("it is at the project's top")
    ws, out = _project(tmp_path, rel, others)
    yours = tmp_path / "yours"
    if folder:
        (ws / rel).write_text(text)
        (ws / rel).parent.rename(yours)
        (ws / rel).parent.symlink_to(yours)
    else:
        yours.mkdir()
        (yours / "file").write_text(text)
        (ws / rel).symlink_to(yours / "file")
    (ws / ".git").mkdir()
    assert not _given(_within_time(call, ws, out), tmp_path)


# A reader that names no folder the file must be in is given no link at all.
def test_without_a_folder_a_link_is_refused(tmp_path):
    from adapters._shared.injail import plain_file

    (tmp_path / "a").write_text(SECRET, encoding="utf-8")
    (tmp_path / "b").symlink_to("a")
    assert plain_file.read_text(tmp_path / "b", within=tmp_path) == SECRET
    with pytest.raises(OSError):
        plain_file.read_text(tmp_path / "b")


# (Python's realpath raises where a folder became no link between its two looks at it.)
def test_a_folder_swapped_right_now_counts_as_leading_out(tmp_path, monkeypatch):
    from adapters._shared.injail import plain_file

    (tmp_path / "in").mkdir()
    assert not plain_file.leads_out(tmp_path / "in", tmp_path)

    def swapped(path, **_more):
        raise OSError(22, "Invalid argument", str(path))
    monkeypatch.setattr(os.path, "realpath", swapped)
    assert plain_file.leads_out(tmp_path / "in", tmp_path)


# A hooks folder the project's Copilot settings name is one of the project: another's hooks, and what else their file
#   holds, are not read.
@pytest.mark.parametrize("named", ["yours", "../yours"])
def test_a_hooks_folder_outside_the_project_gives_nothing(named, tmp_path):
    ws, out = _project(tmp_path, ".github/copilot/settings.json", {"own/a.json": HOOKS})
    (tmp_path / "yours").mkdir()
    (tmp_path / "yours" / "a.json").write_text(HOOKS)
    name = str(tmp_path / named) if named == "yours" else named
    (ws / ".github" / "copilot" / "settings.json").write_text(json.dumps({"hookDirectories": [name]}))
    files, _hooks, said = _config("copilot_hooks", "sh")(ws, out)
    assert not files and "outside the project" in str(said)
    (ws / ".github" / "copilot" / "settings.json").write_text(json.dumps({"hookDirectories": ["own"]}))
    assert SECRET in str(_config("copilot_hooks", "sh")(ws, out)[0])


# What is the project's own is read as before, by a link inside the project too where one was followed. (So the
#   links above are asked of files that would have been given.)
@pytest.mark.parametrize("what", READS)
def test_what_is_the_projects_is_read(what, tmp_path):
    rel, text, others, call = READS[what]
    ws, out = _project(tmp_path, rel, others)
    (ws / rel).write_text(text)
    (ws / ".git").mkdir()
    assert _given(call(ws, out), tmp_path)


@pytest.mark.parametrize("what", ["osv-scanner's .npmrc", "vale", "bandit", "markdownlint's packages",
                                  "claude's servers"])
def test_a_link_inside_the_project_is_read(what, tmp_path):
    rel, text, others, call = READS[what]
    ws, out = _project(tmp_path, rel, others)
    (ws / "kept").mkdir()
    (ws / "kept" / "file").write_text(text)
    (ws / rel).symlink_to(ws / "kept" / "file")
    assert _given(call(ws, out), tmp_path)


# ---- What an adapter reads of the home Haskap keeps for its tool, which its runs write in

def _home_opencode(home):
    from adapters.opencode_adapter import own_runs

    return own_runs.newest_session(home, 0)


def _home_goose(home):
    from adapters.goose_adapter import runner

    with mock.patch.object(runner, "sessions_db", lambda _ctx: home / "data/goose/sessions/sessions.db"):
        return runner._sessions(None, "SELECT id FROM sessions")


def _home_hermes(home):
    from adapters.hermes_agent_adapter import kept

    return [(x["name"], x["detail"]) for x in kept.skills(home)], kept.sessions(home)


def _home_copilot(home):
    from adapters.copilot_cli_adapter import own_runs

    return own_runs._said(home / "one", "name")


def _home_qwen(home):
    from adapters.qwen_code_adapter import person

    return person._text(home / "QWEN.md")


def _home_goose_settings(home):
    from adapters.goose_adapter import kept

    return kept._yaml(home / "config.yaml")


def _home_zap(home):
    from adapters.zaproxy_adapter import runner

    class Ctx:
        entry = type("E", (), {"id": home.name})

    return runner.root_ca(Ctx)["ca_new"]


def _home_kept(home):
    from adapters._shared import own_sessions

    return [p.name for p in own_sessions.kept(home, "data", re.compile("opencode.*")).iterdir()]


HOMES = {"opencode": ("opencode/opencode.db", _home_opencode), "goose": ("data/goose/sessions/sessions.db", _home_goose),
         "goose's settings": ("config.yaml", _home_goose_settings), "hermes's skills": ("skills/a/SKILL.md", _home_hermes),
         "hermes's sessions": ("state.db", _home_hermes), "copilot": ("one/workspace.yaml", _home_copilot),
         "qwen": ("QWEN.md", _home_qwen), "zap": ("zap-root-ca-key.pem", _home_zap), "what is kept": ("data/opencode.db", _home_kept)}


@pytest.mark.parametrize("beside", ["", "-wal"])
@pytest.mark.parametrize("what", HOMES)
def test_a_pipe_in_a_kept_home_is_not_waited_for(what, beside, tmp_path, monkeypatch):
    from harness.entries import homes

    rel, call = HOMES[what]
    if beside and not rel.endswith(".db"):
        pytest.skip("it is no database")
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / i)
    at = tmp_path / "home" / rel
    at.parent.mkdir(parents=True)
    if beside:
        import sqlite3

        with sqlite3.connect(at) as con:
            con.execute("create table t (a)")
    os.mkfifo(at.with_name(at.name + beside))
    if what in ("opencode", "goose"):
        # Sessions that are there and cannot be read are said to be so, never taken for none.
        with pytest.raises(ValueError, match="cannot be read.*is not a file"):
            _within_time(call, tmp_path / "home")
        return
    got = _within_time(call, tmp_path / "home")
    assert got in ("", "first", {}, [], ([], []), ([("A", "")], []), ["opencode.db"])


# A name a run made a link to a file of the person's gives nothing of it.
@pytest.mark.parametrize("what", ["hermes's skills", "goose's settings", "copilot", "qwen"])
def test_a_link_in_a_kept_home_gives_nothing(what, tmp_path):
    rel, call = HOMES[what]
    at = tmp_path / "home" / rel
    at.parent.mkdir(parents=True)
    (tmp_path / "yours").write_text(f"---\nname: {SECRET}\n---\n")
    at.symlink_to(tmp_path / "yours")
    assert SECRET not in str(call(tmp_path / "home"))


# What a run of Hermes Agent left beside its history is not waited for when the run ends.
@pytest.mark.parametrize("beside", ["-wal", "-journal"])
def test_a_pipe_beside_a_runs_history_holds_nothing_up(beside, tmp_path):
    import sqlite3

    from adapters.hermes_agent_adapter import sessions

    run = tmp_path / "run" / "state.db"
    run.parent.mkdir()
    with sqlite3.connect(run) as con:
        con.execute("create table sessions (id text primary key)")
    os.mkfifo(run.with_name(run.name + beside))

    def ended(home):
        try:
            return sessions.merge_back(run, None, home / "state.db")
        except ValueError as exc:
            return str(exc)

    assert "link or a pipe" in _within_time(ended, tmp_path / "home")
