# tests/entries/test_gascity_city.py
# Purpose: Gas City's own offers beyond one task split in two, through its adapter: what a task's
#   first lines set (beads, polecats, crew, variables, the project's own pack:
#   adapters/gascity_adapter/runner.py settings_of); what of a project's pack is taken and what is
#   refused by name (own_pack.py), each command line of it through Haskap's checked shell; the city
#   it makes with them (shim/haskap_gascity_collaborate.py); the beads and mail kept between a
#   project's cities; and, where Gas City and Claude Code are installed, a real city opened in the
#   run's terminal with a stand-in for its agents: the Mayor's session, Gas City's commands, its
#   dashboard, the full crew, an agent and orders of the project's own pack (one refused, none
#   that finds the grant), the merged work in the working copy, and its beads there the next time.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where Gas City,
#   Claude Code or ttyd is not installed or no sandbox can start.

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import homes, registry
from harness.entries import run as entry_run
from harness.runtime import toolchains
from tests.entries.test_bernstein_orchestrate import PROBE
from tests.entries.test_gascity_adapter import STANDIN, _ready, _shim
from tests.entries.test_ralph_orchestrator_adapter import Checker

linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
opens = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not _ready("claude-code") or toolchains.ttyd() is None,
    reason="Gas City, Claude Code or ttyd is not installed, or no sandbox")


def _runner():
    from adapters.gascity_adapter import runner

    return runner


def test_a_tasks_first_lines_set_the_city():
    s = _runner().settings_of
    assert s("Add a page")["beads"] == 2 and s("Add a page")["polecats"] == 2
    got = s("beads: any\npolecats: 9\ncrew: full\nvar: lint_command=ruff check .\n"
            "var: base_branch=dev\npack: ops/pack\n\nAdd a page\nbeads: 3")
    assert (got["beads"], got["polecats"], got["full"], got["pack"]) == (0, 9, True, "ops/pack")
    assert got["vars"] == {"lint_command": "ruff check .", "base_branch": "dev"}
    # What follows the first other line is the task's, whatever it looks like.
    assert got["task"] == "Add a page\nbeads: 3"
    assert s("beads: 7\nx")["polecats"] == 7
    # In the city the person opens, the pack's own number of polecats, and the Mayor's to split.
    assert s("", "city")["polecats"] == 0 and s("beads: 3\nx", "city")["task"] == "beads: 3\nx"
    for bad in ("beads: 0\nx", "polecats: many\nx", "crew: some\nx", "var: lint_command\nx",
                "var: run_tests=true\nx", "var: target_branch=dev\nx"):
        with pytest.raises(ValueError):
            s(bad)


def test_each_agents_folder_is_known():
    r = _runner()
    city = Path("/c")
    few = [str(d) for d in r.workdirs(city)]
    assert len(few) == 8 and "/c/.gc/worktrees/work/polecats/gastown.capable" in few
    full = {str(d) for d in r.workdirs(city, 52, True)}
    assert {"/c/.gc/agents/deacon", "/c/.gc/agents/boot", "/c/.gc/agents/dogs/gastown.dog-3",
            "/c/.gc/agents/bd.dog-2", "/c/.gc/worktrees/work/polecats/gastown.salvage",
            "/c/.gc/worktrees/work/polecats/gastown.polecat-52"} <= full
    assert len(full) == 8 + 47 + 7


def test_the_city_is_made_as_asked():
    s = _shim()
    small = tomllib.loads("[workspace]\n" + s.city_settings("claude", "m"))
    full = tomllib.loads("[workspace]\n" + s.city_settings("claude", "m", True, "./packs/own"))
    assert small["orders"]["skip"] and "orders" not in full
    assert not any(p.get("suspended") for p in full["patches"]["agent"])
    assert full["defaults"]["rig"]["imports"]["own"] == {"source": "./packs/own"}
    rig = tomllib.loads('[[rigs]]\nname = "work"\n' + s.rig_settings(
        "work", 0, "", {"lint_command": 'ruff "a"'}))
    assert rig["patches"]["rigs"][0]["formula_vars"]["lint_command"] == 'ruff "a"'
    assert not any("max_active_sessions" in p for p in rig["rigs"][0]["patches"])
    brief = s.mayor_brief("Add a page", 0, "work", "ci-1")
    assert "as many beads as its parts need" in brief and "at most" not in brief
    assert "seven" not in s.not_here(["session", "list"]) and s.not_here(["session", "list"]) == ""
    assert "exit" in s.not_here(["stop"]) and "live preview" in s.not_here(["dashboard", "--open"])
    # A Kimi CLI city whose sessions a person opens has them in panes.
    kimi = tomllib.loads(s.with_provider(
        '[workspace]\nprovider = "kimi"\n[providers.kimi]\nbase = "builtin:kimi"\n', "kimi", True))
    assert kimi["providers"]["kimi"]["supports_acp"] is False


def test_a_projects_beads_and_mail_are_kept(tmp_path, monkeypatch):
    s = _shim()
    rows = [{"_type": "issue", "id": "w-1", "issue_type": "task", "title": "a"},
            {"_type": "issue", "id": "w-2", "issue_type": "message", "title": "mail"},
            {"_type": "issue", "id": "w-3", "issue_type": "session", "title": "old session"},
            {"_type": "issue", "id": "w-4", "issue_type": "task", "labels": ["gc:order"]},
            {"_type": "memory", "key": "k", "value": "v"}]
    ran: list = []

    def run(argv, **k):
        ran.append(argv)
        return SimpleNamespace(returncode=0, stderr="",
                               stdout="".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(s, "run", run)
    s.keep_beads(tmp_path, "work", tmp_path / "kept")
    kept = (tmp_path / "kept" / "rig-beads.jsonl").read_text(encoding="utf-8")
    assert [json.loads(ln).get("id") for ln in kept.splitlines()] == ["w-1", "w-2", None]
    assert s.bring_beads(tmp_path, "work", tmp_path / "kept") == (6, 0)
    assert ran[-2][:4] == ["gc", "bd", "--rig", "work"] and ran[-1][:3] == ["gc", "bd", "import"]
    assert json.loads((tmp_path / "kept" / s.TAKEN).read_text(encoding="utf-8")) == {"rig": [], "city": []}
    # A city that has none left says so; one whose beads cannot be had leaves the file as it was.
    rows.clear()
    s.keep_beads(tmp_path, "work", tmp_path / "kept")
    assert (tmp_path / "kept" / "rig-beads.jsonl").read_bytes() == b""
    (tmp_path / "kept" / "rig-beads.jsonl").write_text("as it was", encoding="utf-8")
    monkeypatch.setattr(s, "run", lambda argv, **k: SimpleNamespace(returncode=1, stderr="", stdout=""))
    s.keep_beads(tmp_path, "work", tmp_path / "kept")
    assert (tmp_path / "kept" / "rig-beads.jsonl").read_text(encoding="utf-8") == "as it was"


# What a city's outcome counts: not what earlier ones closed, however many, nor what the person deleted; nothing where that
# is not known.
def test_a_citys_beads_are_counted_without_those_of_before(tmp_path, monkeypatch):
    s, r = _shim(), _runner()
    rows = {f"w-{i}": {"id": f"w-{i}", "title": "t", "issue_type": "task", "status": "closed"} for i in range(300)}
    rows |= {f"w-{i}": {**rows["w-0"], "id": f"w-{i}", "status": "open"} for i in (300, 301, 302)}
    broken: list = []

    def run(argv, **k):
        if broken:
            return SimpleNamespace(returncode=broken.pop(), stdout="", stderr="")
        most = int(argv[argv.index("--limit") + 1]) or None
        return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps(list(rows.values())[:most]))

    def said() -> str:
        monkeypatch.setattr(r, "not_given", lambda scratch: "")
        monkeypatch.setattr(r.host_agents, "not_given_said", lambda *a, **k: "")
        ctx = SimpleNamespace(scratch=tmp_path, workspace=tmp_path)
        return r._city_outcome(ctx, {**record, "ok": True}, 0, [], []).detail

    monkeypatch.setattr(s, "run", run)
    record: dict = {"agents": {}, "beads": []}
    broken[:] = [1]
    hands = s.Hands(tmp_path, "work", record)
    hands.look()
    assert "0 of 3 beads done" in said()
    rows["w-300"]["status"] = "closed"
    del rows["w-301"]
    hands.look()
    assert "1 of 2 beads done" in said()
    broken[:] = [1]
    hands.look()
    assert "1 of 2 beads done" in said()
    broken[:] = [1, 1, 1]
    s.Hands(tmp_path, "work", record).look()
    assert "how many beads were done is not known" in said() and " of " not in said()


# bd takes all beads of a file or none: the one it does not take is left out, and where it takes none, that is said.
def test_one_bead_that_bd_does_not_take_keeps_no_other_out(tmp_path, monkeypatch):
    s = _shim()
    beads = [{"_type": "issue", "id": f"w-{i}", "title": "a\u2028b"} for i in range(9)] + [{"_type": "memory", "key": "k"}]
    (tmp_path / "rig-beads.jsonl").write_text("".join(json.dumps(b, ensure_ascii=False) + "\n" for b in beads), encoding="utf-8")
    there: set = set()

    def run(argv, **k):
        ids = {b.get("id", "k") for b in map(json.loads, filter(None, Path(argv[-1]).read_bytes().split(b"\n")))}
        code = 124 if late else 1 if ids & bad else 0
        there.update(ids if not code else ())
        return SimpleNamespace(returncode=code, stdout="", stderr="")

    def came(n: int, left: int, taken: dict) -> None:
        there.clear()
        assert s.bring_beads(tmp_path, "work", tmp_path) == (n, left)
        assert json.loads((tmp_path / s.TAKEN).read_text(encoding="utf-8")) == {"city": [], **taken}

    monkeypatch.setattr(s, "run", run)
    bad, late = {"w-3", "k"}, False
    came(8, 2, {"rig": ["bead:w-3", "memory:k"]})
    assert there == {f"w-{i}" for i in range(9)} - bad and not (tmp_path / "rig-part.jsonl").exists()
    bad = {"k", *(f"w-{i}" for i in range(9))}
    came(0, 10, {})
    late = True
    came(0, 10, {})


# Returns: A pack of a project's own in ``at``: an agent always at work, two orders and a formula
# with a check script.
def pack(at: Path) -> Path:
    for d in ("agents/helper", "orders", "formulas", "assets"):
        (at / d).mkdir(parents=True)
    (at / "pack.toml").write_text(
        '[pack]\nname = "ops"\nschema = 2\n\n[imports.gastown]\n'
        'source = "https://github.com/gastownhall/gascity-packs//gastown"\n\n'
        '[[named_session]]\ntemplate = "helper"\nscope = "city"\nmode = "always"\n',
        encoding="utf-8")
    (at / "agents" / "helper" / "agent.toml").write_text(
        'scope = "city"\nwork_dir = ".gc/agents/helper"\nmax_active_sessions = 1\n',
        encoding="utf-8")
    (at / "agents" / "helper" / "prompt.template.md").write_text("Help.\n", encoding="utf-8")
    (at / "assets" / "probe.py").write_text(PROBE, encoding="utf-8")
    for name, line in (("look", 'cd "$PACK_DIR" && python3 assets/probe.py order.found'),
                       ("refused", 'cd "$PACK_DIR" && touch blocked.txt')):
        (at / "orders" / f"{name}.toml").write_text(
            f'[order]\ndescription = "{name}"\ntrigger = "cooldown"\ninterval = "1h"\n'
            f"exec = '{line}'\n", encoding="utf-8")
    (at / "formulas" / "tidy.toml").write_text(
        'formula = "tidy"\nversion = 2\n\n[[steps]]\nid = "a"\ntitle = "A"\n\n[steps.check]\n'
        'max_attempts = 2\n\n[steps.check.check]\nmode = "exec"\npath = "assets/ok.sh"\n',
        encoding="utf-8")
    return at


def test_a_projects_pack_is_taken_with_its_commands_checked(tmp_path):
    from adapters.gascity_adapter import own_pack

    src = pack(tmp_path / "ops")
    said = own_pack.take(src, tmp_path / "out", Path("/s/bash"), tmp_path / "checks")
    assert said == ["its import gastown is the city's own already"]
    doc = tomllib.loads((tmp_path / "out" / "pack.toml").read_text(encoding="utf-8"))
    assert list(doc) == ["pack", "named_session"]
    path = tomllib.loads((tmp_path / "out" / "formulas" / "tidy.toml").read_text(
        encoding="utf-8"))["steps"][0]["check"]["check"]["path"]
    # (In the pack: Gas City starts no check from outside it, the city and the rig.)
    assert path == "../assets/haskap-checks/out-tidy-assets-ok-sh"
    text = (tmp_path / "out" / "formulas" / path).read_text(encoding="utf-8")
    assert "exec /s/bash -c assets/ok.sh" in text and '"$GC_STORE_PATH"/assets/ok.sh' in text
    # The shell its lines are run by is Haskap's checked one, a script's the real one.
    shell = own_pack.checked_sh(tmp_path / "sh", ("A_GRANT", "B"))
    text = (tmp_path / "sh" / "bin" / "sh").read_text(encoding="utf-8")
    assert f"exec {shell} " in text and 'exec /bin/sh "$@"' in text
    text = shell.read_text(encoding="utf-8")
    assert "HASKAP_CLIENT_ONLY=A_GRANT,B exec " in text and "/sh/checked/bash" in text


@pytest.mark.parametrize("change, why", [
    (lambda p: _more(p / "pack.toml", '[[doctor]]\nname = "x"\nscript = "x"\n'),
     "it has doctor: write each as doctor/<name>/run.sh"),
    (lambda p: _more(p / "agents/helper/agent.toml", 'overlay_dir = "../../.."\n'),
     "overlay_dir outside the pack"),
    (lambda p: _more(p / "pack.toml", '[providers.x]\ncommand = "x"\n'), "it has providers"),
    (lambda p: _more(p / "pack.toml", '[imports.far]\nsource = "git@github.com:a/b"\n'),
     "it imports far"),
    (lambda p: _more(p / "pack.toml", '[imports.far]\nsource = "../../elsewhere"\n'),
     "it imports far: there is no folder"),
    (lambda p: _more(p / "agents/helper/agent.toml", 'start_command = "x"\n'),
     "agent helper sets start_command"),
    (lambda p: _more(p / "agents/helper/agent.toml", '[env]\nLD_PRELOAD = "x"\n'),
     "env LD_PRELOAD"),
    (lambda p: _more(p / "agents/helper/agent.toml", '[env]\nHASKAP_HOST_GRANT = "x"\n'),
     "env HASKAP_HOST_GRANT"),
])
def test_what_of_a_pack_cannot_be_checked_is_refused_by_name(tmp_path, change, why):
    from adapters.gascity_adapter import own_pack

    src = pack(tmp_path / "ops")
    change(src)
    with pytest.raises(ValueError, match="cannot be used as it is") as exc:
        own_pack.take(src, tmp_path / "out", Path("/s/bash"), tmp_path / "checks")
    assert why in str(exc.value) and not (tmp_path / "out").exists()


# Adds ``text`` to the file ``path``.
def _more(path: Path, text: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


@linux
def test_a_link_in_a_pack_or_to_one_is_refused(tmp_path):
    from adapters.gascity_adapter import own_pack

    src = pack(tmp_path / "ws" / "ops")
    (tmp_path / "ws" / "there").symlink_to(src)
    assert own_pack.inside(tmp_path / "ws", "ops")
    assert not own_pack.inside(tmp_path / "ws", "there")
    assert not own_pack.inside(tmp_path / "ws", "../ws/none") and not own_pack.inside(src, "../..")
    (src / "assets" / "far").symlink_to("/etc/passwd")
    with pytest.raises(ValueError, match="is a link"):
        own_pack.take(src, tmp_path / "out", Path("/s/bash"), tmp_path / "checks")


# The stand-in for its agents (test_gascity_adapter.STANDIN), its Mayor given the person's task as
# the open city gives it.
CITY_STANDIN = STANDIN.replace('"The task (quoted)" in t', '"task for the city" in t').replace(
    're.search(r"gc bd create --rig (\\S+)", text).group(1)', '"work"')


# Gas City's own runner, its agents' binary the stand-in, which leaves what it saw in ``log``.
class City:
    def __init__(self, tmp_path: Path, log: Path) -> None:
        self.real = entry_run.load_runner(registry.get("gascity"))
        self.log, self.claude = log, tmp_path / "standin" / "claude"
        log.mkdir(exist_ok=True)
        self.claude.parent.mkdir(exist_ok=True)
        self.claude.write_text(CITY_STANDIN, encoding="utf-8")
        self.claude.chmod(0o755)

    def prepare(self, ctx):
        from adapters._shared import host_agents
        from harness.subscription import claude_code as cc

        p = self.real.prepare(ctx)
        wrapper, binary = ctx.scratch / "bin" / "claude", str(cc.installed()["binary"])
        text = wrapper.read_text(encoding="utf-8")
        assert f"exec {binary} " in text
        host_agents.safe_write_program(wrapper, text.replace(binary, str(self.claude)))
        return dataclasses.replace(p, env={**p.env, "STANDIN_LOG": str(self.log)},
                                   ro=(*p.ro, self.claude.parent), rw=(*p.rw, self.log))

    def interpret(self, ctx, returncode, outputs, problems):
        return self.real.interpret(ctx, returncode, outputs, problems)

    def ended(self, ctx):
        self.real.ended(ctx)


# Waits up to ``s`` seconds for ``there()``. Returns: whether it came.
def until(there, s: float = 240) -> bool:
    end = time.monotonic() + s
    while time.monotonic() < end:
        if there():
            return True
        time.sleep(1)
    return False


@opens
def test_a_person_opens_their_city(tmp_path, monkeypatch):
    from adapters._shared import terminal
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws, log = tmp_path / "ws", tmp_path / "log"
    pack(ws / "ops")
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost"]
    for words in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "start"]):
        subprocess.run([*git, *words], cwd=ws, check=True)
    city = tmp_path / "scratch" / "gascity" / "city"
    found = city / "packs" / "own" / "order.found"
    how = {"checker": Checker(), "provider": "anthropic", "named": "anthropic/claude-haiku-4-5"}
    try:
        with preview_run.serving("gascity", "city", tmp_path,
                                 "agent: claude-code\ncrew: full\npack: ops\n- Add a.txt\n",
                                 terminal.PORT, runner=City(tmp_path, log), **how) as page:
            # The Mayor's own session first, then Gas City's commands. (Ctrl-b, then d, once tmux's
            # line is there: keys typed before, or within a millisecond, are pasted text to it.)
            talk(page, terminal.PORT, ((b"gastown.mayor 0:", b"\x02"), (b"", b"d"),
                                       (b"gc> ", b"")), wait=300)
            assert until(lambda: (ws / "furiosa.txt").is_file()), "nothing was merged"
            talk(page, terminal.PORT, ((b"gc> ", b"bd list --rig work --all\r"),
                                       (b"Add a.txt", b""), (b"gc> ", b"stop\r"),
                                       (b"exit ends the city", b"session list\r"),
                                       (b"gastown.deacon", b"")), wait=120)
            assert until(found.is_file), "its order did not run"
            assert b" 200 " in page.get(8372, "/").split(b"\r\n")[0]
            talk(page, terminal.PORT, ((b"", b"exit\r"),), wait=60)
            page.run.join(240)
            assert not page.run.is_alive()
        assert page.outcome.status == "completed", page.outcome
        assert (ws / "furiosa.txt").read_text(encoding="utf-8") == "from furiosa\n"
        assert found.read_text(encoding="utf-8") == "[]"
        assert not list(city.rglob("blocked.txt"))
        runs = [json.loads(p.read_text(encoding="utf-8")) for p in log.glob("*.json")]
        # The whole crew was at work, the pack's own agent too, each with Haskap's controls.
        roles = {r["role"] for r in runs}
        assert {"gastown.mayor", "gastown.deacon", "gastown.boot", "own.helper",
                "work/gastown.polecat"} <= roles, roles
        for r in runs:
            assert r["model"] == "claude-haiku-4-5" and r["hooks"]["PreToolUse"], r["role"]
        # Its beads are there the next time.
        for d in ("scratch", "out"):
            (tmp_path / d).rename(tmp_path / f"{d}-first")
        with preview_run.serving("gascity", "city", tmp_path, "agent: claude-code\n",
                                 terminal.PORT, runner=City(tmp_path, log), **how) as page:
            talk(page, terminal.PORT, ((b"gastown.mayor 0:", b"\x02"), (b"", b"d"),
                                       (b"gc> ", b"bd list --rig work --all\r"),
                                       (b"Add a.txt", b""), (b"gc> ", b"exit\r")), wait=300)
            page.run.join(240)
        assert page.outcome.status == "completed", page.outcome
    finally:
        for f in (tmp_path / "scratch" / "gascity").glob("*.log"):
            print(f"== {f.name}\n" + f.read_text(encoding="utf-8")[-6000:])
        print(page.outcome)


# The project's beads as a real city has them: two that bd would not take keep no other out, and none of them is lost.
@opens
def test_a_city_takes_the_beads_that_can_be_taken(tmp_path, monkeypatch):
    from adapters._shared import terminal
    from adapters.gascity_adapter import kept_by_project as kept_of
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws, log = tmp_path / "ws", tmp_path / "log"
    ws.mkdir()
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    (ws / "data").symlink_to(log)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost"]
    for words in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "start"]):
        subprocess.run([*git, *words], cwd=ws, check=True)
    kept = tmp_path / "home" / "gascity" / "by-project" / "a-project-0123456789abcdef0123" / kept_of.CITY
    kept.mkdir(parents=True)

    def bead(name: str, **more) -> str:
        return json.dumps({"_type": "issue", "id": f"work-{name}", "title": f"Bead {name}", "issue_type": "task",
                           "status": "open", "priority": 2, "created_at": "2027-01-01T09:14:58Z",
                           "updated_at": "2027-01-01T09:14:58Z", **more}, ensure_ascii=False) + "\n"

    at = kept / kept_of.file_of("rig")
    # (One with a time that is none, and one that only bd itself finds wrong.)
    at.write_text(bead("aaa") + bead("bbb", description="é" * 1_900_000) + bead("ccc", created_at="nonsense")
                  + bead("ddd", assignee="a" * 300) + bead("eee")
                  + bead("fff", status="closed", closed_at="2027-01-01T10:00:00Z"), encoding="utf-8")
    how = {"checker": Checker(), "provider": "anthropic", "named": "anthropic/claude-haiku-4-5"}
    with preview_run.serving("gascity", "city", tmp_path, "agent: claude-code\n", terminal.PORT,
                             runner=City(tmp_path, log), **how) as page:
        talk(page, terminal.PORT, ((b"gastown.mayor 0:", b"\x02"), (b"", b"d"),
                                   (b"gc> ", b"bd list --rig work --all\r"), (b"Bead aaa", b""),
                                   (b"gc> ", b"bd close work-aaa --rig work\r"), (b"losed", b""),
                                   (b"gc> ", b"bd create --rig work One-more\r"), (b"reated", b""),
                                   (b"gc> ", b"exit\r")), wait=300)
        page.run.join(240)
    assert page.outcome.status == "completed", page.outcome
    # (A link of the project's own by a whole path is none of the city's to take away.)
    assert (ws / "data").readlink() == log
    rows = {r["title"]: r for r in map(json.loads, filter(None, at.read_text(encoding="utf-8").split("\n")))}
    assert set(rows) == {"Bead aaa", "Bead bbb", "Bead eee", "Bead fff", "One-more"}, page.outcome
    assert rows["Bead aaa"]["status"] == "closed" and len(rows["Bead bbb"]["description"]) == 1_900_000
    beside = (kept / kept_of.ASIDE.format(store="rig")).read_text(encoding="utf-8")
    assert [json.loads(x)["title"] for x in beside.splitlines()] == ["Bead ccc", "Bead ddd"]
    assert "2 of its beads and messages are of no use to another city" in page.outcome.detail
    # (What was done in an earlier city is not said to be done in this one.)
    assert "1 of 4 beads done" in page.outcome.detail


# Gas City's skills are there for the city's agents and nowhere after it: not in the project, which keeps its own files and
# links as they were, those an earlier city left too; of these the person is told.
@opens
def test_a_city_leaves_the_project_as_it_was(tmp_path, monkeypatch):
    from adapters._shared import terminal
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws, log, far = tmp_path / "ws", tmp_path / "log", tmp_path / "far"
    far.mkdir()
    pack(ws / "ops")
    (ws / "ops/agents/smith").mkdir()
    (ws / "ops/mcp").mkdir()
    (ws / "ops/agents/smith/agent.toml").write_text('scope = "rig"\nmax_active_sessions = 1\n', encoding="utf-8")
    (ws / "ops/agents/smith/prompt.template.md").write_text("Forge.\n", encoding="utf-8")
    (ws / "ops/mcp/notes.toml").write_text('name = "notes"\ncommand = "python3"\nargs = ["-V"]\n', encoding="utf-8")
    _more(ws / "ops/pack.toml", '\n[[named_session]]\ntemplate = "smith"\nscope = "rig"\nmode = "always"\n')
    skills = ws / ".claude/skills"
    for name in ("mine", "core.gc-mail"):
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Mine.\n---\nMine.\n", encoding="utf-8")
    (skills / "core.gc-work").symlink_to("../../../gc-home/cache/repos/" + "a" * 64 + "/core/skills/gc-work")
    (ws / "data").symlink_to(far)
    (ws / "readme").symlink_to(ws / "README.md")
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    (ws / ".mcp.json").write_text('{"mcpServers": {"own": {"command": "python3", "args": ["-V"]}}}\n', encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost"]
    for words in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "start"]):
        subprocess.run([*git, *words], cwd=ws, check=True)
    rig = tmp_path / "scratch" / "gascity" / "rig"
    how = {"checker": Checker(), "provider": "anthropic", "named": "anthropic/claude-haiku-4-5"}
    with preview_run.serving("gascity", "city", tmp_path, "agent: claude-code\npack: ops\n", terminal.PORT,
                             runner=City(tmp_path, log), **how) as page:
        talk(page, terminal.PORT, ((b"gastown.mayor 0:", b"\x02"), (b"", b"d"), (b"gc> ", b"")), wait=300)
        assert until(lambda: (rig / ".claude/skills/core.gc-work/SKILL.md").is_file()), "the skill is not there"
        assert until(lambda: "notes" in (rig / ".mcp.json").read_text(encoding="utf-8")), "nor the pack's MCP server"
        assert "Mine." in (rig / ".claude/skills/core.gc-mail/SKILL.md").read_text(encoding="utf-8")
        talk(page, terminal.PORT, ((b"", b"\r"), (b"gc> ", b"exit\r")), wait=120)
        page.run.join(240)
    assert page.outcome.status == "completed", page.outcome
    left = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=ws, capture_output=True, text=True, check=True).stdout
    assert left == "" and "0 files changed" in page.outcome.detail, (left, page.outcome)
    assert "left-by-agents" not in page.outcome.detail and not (tmp_path / "out/left-by-agents").exists(), page.outcome
    assert "An earlier city left 1 link to" in page.outcome.detail and ".claude/skills/core.gc-work." in page.outcome.detail


# A project in which the person uses bd and a Gas City of their own opens a city like any other. Of what a polecat commits with
# `git add -A` its own work comes back, a line it added to .gitignore too, and nothing of Gas City's; what is the person's
# stays: the skills of their own city, their beads and their MCP servers.
@opens
def test_a_polecats_commit_brings_its_own_work_alone(tmp_path, monkeypatch):
    from adapters._shared import terminal
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    what = """git add {name}.txt\""""
    assert CITY_STANDIN.count(what) == 1
    monkeypatch.setitem(globals(), "CITY_STANDIN", CITY_STANDIN.replace(
        what, """mkdir -p sub .claude/commands && printf 'made' > sub/made.md && printf 'made' > .claude/commands/new.md && printf 'made' > .gc/noted.md && printf 'dist/\\n' >> .gitignore"
                  f" && git add -A\"""").replace("git checkout -q -B temp", "git checkout -q -f -B temp"))
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws, log, far = tmp_path / "ws", tmp_path / "log", "/home/person/mycity/packs/foo/skills/foo"
    pack(ws / "ops")
    (ws / "ops/agents/smith").mkdir()
    (ws / "ops/mcp").mkdir()
    (ws / "ops/agents/smith/agent.toml").write_text('scope = "rig"\nmax_active_sessions = 1\n', encoding="utf-8")
    (ws / "ops/agents/smith/prompt.template.md").write_text("Forge.\n", encoding="utf-8")
    (ws / "ops/mcp/notes.toml").write_text('name = "notes"\ncommand = "python3"\nargs = ["-V"]\n', encoding="utf-8")
    _more(ws / "ops/pack.toml", '\n[[named_session]]\ntemplate = "smith"\nscope = "rig"\nmode = "always"\n')
    skills = ws / ".claude/skills"
    skills.mkdir(parents=True)
    (skills / "foo").symlink_to(far)
    (skills / ".gc-skill-ownership.json").write_text(json.dumps({"targets": {"foo": far}}), encoding="utf-8")
    (ws / ".gitignore").write_text(".beads/dolt/\n", encoding="utf-8")
    (ws / ".mcp.json").write_text('{"mcpServers": {"own": {"command": "python3", "args": ["-V"]}}}\n', encoding="utf-8")
    (ws / ".beads/formulas").mkdir(parents=True)
    (ws / ".beads/formulas/mine.formula.toml").write_text(
        'formula = "mine"\nversion = 1\n\n[[steps]]\nid = "a"\ntitle = "A"\n', encoding="utf-8")
    (ws / ".beads/config.yaml").write_text("issue-prefix: wo\n", encoding="utf-8")
    (ws / ".beads/issues.jsonl").write_text('{"id":"wo-1","title":"mine","status":"open","issue_type":"task"}\n', encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost"]
    for words in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "start"]):
        subprocess.run([*git, *words], cwd=ws, check=True)
    rig = tmp_path / "scratch" / "gascity" / "rig"
    how = {"checker": Checker(), "provider": "anthropic", "named": "anthropic/claude-haiku-4-5"}
    with preview_run.serving("gascity", "city", tmp_path, "agent: claude-code\npack: ops\n- Add a1.txt\n", terminal.PORT,
                             runner=City(tmp_path, log), **how) as page:
        talk(page, terminal.PORT, ((b"gastown.mayor 0:", b"\x02"), (b"", b"d"), (b"gc> ", b"")), wait=300)
        assert until(lambda: list(ws.glob("*.txt"))), "no polecat's work was merged"
        assert until(lambda: "notes" in (rig / ".mcp.json").read_text(encoding="utf-8")), "the pack's MCP server is not there"
        assert (rig / ".beads/formulas/mine.formula.toml").is_file()
        talk(page, terminal.PORT, ((b"", b"\r"), (b"gc> ", b"exit\r")), wait=120)
        page.run.join(240)
    assert page.outcome.status == "completed", page.outcome
    left = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=ws, capture_output=True, text=True, check=True).stdout
    made = next(ws.glob("*.txt")).name
    assert sorted(left.splitlines()) == sorted([" M .gitignore", "?? sub/made.md", f"?? {made}"]), page.outcome
    assert (ws / ".gitignore").read_text(encoding="utf-8") == ".beads/dolt/\ndist/\n"
    assert "it was not given those in your project's .beads folder" in page.outcome.detail
    # (Gas City has git hide what an agent makes in .claude of its worktree.)
    assert "(.gc): merged/.gc/noted.md, polecats/gastown.furiosa/.claude/commands/new.md. They are in" in page.outcome.detail
    assert (tmp_path / "out/left-by-agents/polecats/gastown.furiosa/.claude/commands/new.md").read_text(encoding="utf-8") == "made"
