# tests/memory/test_memory.py
# Purpose: Checks project memory (harness.memory) offline: only Haskap's own run records and the
#   person can be a fact's source, never an agent (the store refuses it; a run's agent saying it
#   verified something keeps nothing); a finished host run's records give the test command that
#   passed, the protected paths, the checks and the person's decision with their reason, each
#   with the run, the commit and the files; a fact is out of date once its files change, and the
#   person can edit, confirm or delete it; Haskap keeps only the person's own words
#   when asked to remember, gives each step the facts it names (added to the step's task), and
#   is the only reader; agents you invite get only the kinds Settings both keeps and shares
#   (project facts by default); "don't use memory" turns it off for a conversation and a run,
#   leaving a project out turns it off for that project, and Remember between runs off turns it
#   off everywhere.
#   A message asks to remember, and recall finds a fact, in the person's language too.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import memory
from harness.memory import settings as ms
from harness.memory.store import Fact, SqliteStore
from tests.support.entries_installed import say_installed
from tests.support.sources import needs_source, needs_sources


@pytest.fixture
def db(tmp_path, monkeypatch):
    s = SqliteStore(tmp_path / "mem" / "memory.sqlite3")
    monkeypatch.setattr(memory, "store", lambda path=None: s)
    return s


def _project(tmp_path: Path, files: dict[str, str] | None = None) -> str:
    p = tmp_path / "proj"
    p.mkdir(exist_ok=True)
    for rel, text in (files or {"app.py": "print('hi')\n"}).items():
        (p / rel).parent.mkdir(parents=True, exist_ok=True)
        (p / rel).write_bytes(text.encode("utf-8"))      # as written, so _sha matches on Windows too
    return str(p.resolve())


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _fact(project: str, kind: str, text: str, *, files=(), source=None, key="") -> Fact:
    src = source or ({"type": "run", "run_id": "host-1"} if kind != "remembered"
                     else {"type": "person", "at": 1.0})
    return Fact(project=project, kind=kind, key=key or f"{kind}:{text[:20]}", text=text,
                source=src, code_version="a" * 40, files=list(files))


# ----------------------------------------------------------------- what may be kept

@pytest.mark.parametrize("kind, source", [
    ("test_command", {"type": "agent", "agent": "claude-code"}),
    ("checks", {"type": "conversation", "conversation": "planner-1", "message": 1}),
    ("decision", {"type": "person"}),
    ("remembered", {"type": "run", "run_id": "host-1"}),
    ("remembered", {"type": "agent"}),
    ("claims", {"type": "run", "run_id": "host-1"}),
])
def test_an_agent_or_any_other_source_than_haskaps_records_and_the_person_is_refused(
        tmp_path, db, kind, source):
    with pytest.raises(ValueError):
        db.put(Fact(project=_project(tmp_path), kind=kind, key="k", text="tests pass",
                    source=source))
    assert db.facts(_project(tmp_path)) == []


# ----------------------------------------------------------------- a run's records

def _host_run(tmp_path, monkeypatch, *, note: str = "keep the greeting short",
              claim: str = "I ran the whole suite and verified the build with make release."):
    from harness.ui import host_runs
    from tests.host.host_world import FIXED, TEST_COMMAND, TEST_ID, World, act
    from tests.host.test_host_checks import _wf

    w = World(tmp_path, monkeypatch, git=True)
    # The agent says things about its own work; none of it may become a fact.
    w.script = {"claude-code": lambda n: act(workspace={"app.py": FIXED}, note=claim)}
    settings = {"tests": TEST_COMMAND, "fail_to_pass": (TEST_ID,), "protected": ("tests/**",),
                "reviewers": ("openai/gpt-6-luna",)}
    status = w.host(_wf(), **settings).start()
    assert status["status"] == "waiting", status
    (w.run_dir / "host" / "run.json").write_text(json.dumps({
        "run_id": w.run_id, "repo": str(w.repo), "base": w.base, "protected": ["tests/**"],
        "test_command": TEST_COMMAND}), encoding="utf-8")
    # The person's decision with their reason, as the window keeps it, then the host's.
    host_runs._decided(SimpleNamespace(host_runs_root=w.root), w.run_id, "approve", note)
    status = w.host(_wf(), **settings).resume({"decision": "approve", "note": note})
    assert status["outcome"] == "completed", status
    return w


# Returns: Whether bubblewrap can start a sandbox here (the host run's jail needs it).
def _bwrap() -> bool:
    import shutil
    import subprocess

    bw = shutil.which("bwrap")
    if not bw:
        return False
    try:
        return subprocess.run([bw, "--ro-bind", "/", "/", "--unshare-net", "true"],
                              capture_output=True, timeout=20, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.mark.skipif(not _bwrap(), reason="the sandbox the tests run in cannot start here")
def test_a_runs_records_give_its_verified_facts_and_your_decision_never_the_agents_claims(
        tmp_path, monkeypatch, db):
    w = _host_run(tmp_path, monkeypatch)
    assert memory.sync(str(w.repo), w.root) > 0
    facts = {f.kind: f for f in db.facts(str(w.repo.resolve()))}
    assert set(facts) == {"test_command", "protected_paths", "checks", "decision"}, facts
    t = facts["test_command"]
    assert "python -m pytest -q -p no:cacheprovider" in t.text
    assert t.source == {"type": "run", "run_id": w.run_id} and t.code_version == w.base
    assert "tests/**" in facts["protected_paths"].text
    c = facts["checks"]
    assert "tests" in c.text and "fail-to-pass" in c.text and c.files[0]["path"] == "app.py"
    assert c.files[0]["sha256"] == _sha("def greet():\n    return 'hello'\n")
    d = facts["decision"]
    assert "approved" in d.text and "keep the greeting short" in d.text
    # Nothing the agent said about its own work is anywhere in memory.
    every = " ".join(f.text + json.dumps(f.data) for f in db.facts(str(w.repo.resolve())))
    assert "verified the build" not in every and "make release" not in every
    # Read once: reading again keeps nothing new.
    assert memory.sync(str(w.repo), w.root) == 0


@pytest.mark.skipif(not _bwrap(), reason="the sandbox the tests run in cannot start here")
def test_a_run_started_without_memory_and_a_project_with_memory_off_keep_nothing(
        tmp_path, monkeypatch, db):
    w = _host_run(tmp_path, monkeypatch)
    ui = w.root / ".ui" / w.run_id
    ui.mkdir(parents=True, exist_ok=True)
    (ui / "started.json").write_text(json.dumps({"run_id": w.run_id, "memory": False}), encoding="utf-8")
    assert memory.sync(str(w.repo), w.root) == 0 and db.facts(str(w.repo.resolve())) == []
    (ui / "started.json").unlink()
    (w.run_dir / "host" / "status.json").touch()       # read again
    ms.save(project=str(w.repo.resolve()), left_out=True)
    assert memory.sync(str(w.repo), w.root) == 0 and db.facts(str(w.repo.resolve())) == []
    # Remember between runs off: nothing is read either, the project back in.
    ms.save(project=str(w.repo.resolve()), left_out=False)
    ms.save(on=False)
    assert memory.sync(str(w.repo), w.root) == 0 and db.facts(str(w.repo.resolve())) == []


@pytest.mark.skipif(not _bwrap(), reason="the sandbox the tests run in cannot start here")
def test_only_the_kinds_settings_keeps_are_kept(tmp_path, monkeypatch, db):
    ms.save(kinds={"decision": False, "checks": False})
    w = _host_run(tmp_path, monkeypatch)
    memory.sync(str(w.repo), w.root)
    assert {f.kind for f in db.facts(str(w.repo.resolve()))} == {"test_command",
                                                                  "protected_paths"}


def test_an_approval_modes_decision_is_not_kept_as_yours(tmp_path, db):
    proj = _project(tmp_path)
    run = tmp_path / "runs" / "host-2"
    (run / "host").mkdir(parents=True)
    (run / "host" / "run.json").write_text(json.dumps({"run_id": "host-2", "repo": proj}), encoding="utf-8")
    (run / "host" / "status.json").write_text(json.dumps({"status": "ended"}), encoding="utf-8")
    (run / "audit.jsonl").write_text(json.dumps({
        "event": "host_step", "node": "approve", "node_type": "person", "visit": 1,
        "outcome": "accept", "detail": "approved by the approval mode (full_auto)"}) + "\n", encoding="utf-8")
    assert memory.sync(proj, tmp_path / "runs") == 0


def test_build_files_are_read_at_the_runs_base(tmp_path, db):
    pyproject = '[build-system]\nbuild-backend = "hatchling.build"\n'
    make = "build:\n\tcc main.c\ntest:\n\t./t\n.PHONY: build\n"
    proj = _project(tmp_path, {"pyproject.toml": pyproject, "Makefile": make})
    run = tmp_path / "runs" / "host-3"
    (run / "host").mkdir(parents=True)
    (run / "host" / "run.json").write_text(json.dumps({"run_id": "host-3", "repo": proj,
                                                       "base": "b" * 40}), encoding="utf-8")
    (run / "host" / "status.json").write_text(json.dumps({"status": "ended"}), encoding="utf-8")
    (run / "host" / "baseline.json").write_text(json.dumps(
        {"pyproject.toml": _sha(pyproject), "Makefile": _sha(make)}), encoding="utf-8")
    memory.sync(proj, tmp_path / "runs")
    (b,) = db.facts(proj)
    assert b.kind == "build" and "hatchling.build" in b.text and "targets: build, test" in b.text
    assert {f["path"] for f in b.files} == {"pyproject.toml", "Makefile"}


# ----------------------------------------------------------------- out of date

def test_a_fact_is_out_of_date_once_its_files_change_and_you_can_say_it_still_holds(
        tmp_path, db):
    proj = _project(tmp_path, {"app.py": "a\n", "lib.py": "b\n"})
    f = db.put(_fact(proj, "test_command", "The tests pass with: make test",
                     files=[{"path": "app.py", "sha256": _sha("a\n")}]))
    g = db.put(_fact(proj, "build", "Builds with make",
                     files=[{"path": "lib.py", "sha256": _sha("b\n")}]))
    h = db.put(_fact(proj, "protected_paths", "Protected paths: tests/**"))
    assert [x for x in memory.refresh(proj) if x.stale] == []
    Path(proj, "app.py").write_bytes(b"changed\n")
    Path(proj, "lib.py").unlink()
    stale = {x.id: x.stale for x in memory.refresh(proj)}
    assert stale[f.id]["files"] == ["app.py"] and stale[g.id]["files"] == ["lib.py"]
    assert stale[h.id] is None                        # tied to no files
    # Out of date: given to no one.
    assert {x.id for x in memory.current(proj)} == {h.id}
    assert "make test" not in memory.notes_for(proj, "fix it")
    # The person says it still holds: its files are taken again now.
    c = memory.confirm(f.id)
    assert c.stale is None and c.files[0]["sha256"] == _sha("changed\n")
    assert {x.id for x in memory.current(proj)} == {f.id, h.id}


def test_you_can_edit_and_delete_any_fact_and_harvesting_never_writes_over_your_edit(
        tmp_path, db):
    proj = _project(tmp_path)
    f = db.put(_fact(proj, "test_command", "The tests pass with: pytest", key="tc"))
    memory.edit(f.id, "The tests pass with: pytest -q")
    assert db.put(_fact(proj, "test_command", "The tests pass with: pytest", key="tc")) is None
    assert db.get(f.id).text == "The tests pass with: pytest -q" and db.get(f.id).edited
    assert memory.delete(f.id) and db.get(f.id) is None
    # Deleted: the same run's records do not bring it back.
    assert db.put(_fact(proj, "test_command", "The tests pass with: pytest", key="tc")) is None
    # A later run that verifies it again can.
    assert db.put(_fact(proj, "test_command", "The tests pass with: pytest", key="tc",
                        source={"type": "run", "run_id": "host-9"})) is not None


# ----------------------------------------------------------------- Haskap

def _planner(tmp_path, proj: str, request: str = "Fix the login bug"):
    from harness.haskap_agents import planner

    conv = planner.create(request, "claude-code/claude-haiku-5-5", root=tmp_path / "agents",
                          project={"path": proj, "name": "proj"})
    return conv


def test_remember_keeps_only_the_persons_own_words_from_a_message_asking_to(tmp_path, db):
    from harness.haskap_agents import planner

    proj = _project(tmp_path)
    conv = _planner(tmp_path, proj, "Please remember that we deploy with make ship.")
    # Not the person's words: refused.
    text, err = conv.remember({"text": "The project uses Kubernetes"})
    assert err and "own words" in text
    ok_text, err = conv.remember({"text": "we deploy with make ship", "files": ["app.py"]})
    assert not err, ok_text
    (f,) = db.facts(proj)
    assert f.kind == "remembered" and f.text == "we deploy with make ship"
    assert f.source["type"] == "conversation" and f.source["conversation"] == conv.id
    assert f.source["message"] == 1 and f.files[0]["path"] == "app.py"
    # A message of the person's that does not ask to remember is not enough.
    conv2 = _planner(tmp_path, proj, "We deploy with make ship.")
    _t, err = conv2.remember({"text": "We deploy with make ship"})
    assert err
    # Off for the conversation: no tool, nothing kept.
    planner.set_memory(conv.id, False, root=tmp_path / "agents")
    conv3 = planner._load(planner.Planner, conv.id, tmp_path / "agents")
    assert not conv3.uses_memory() and "remember" not in [s.name for s in conv3.specs()]


def test_the_planner_is_given_the_facts_and_each_step_its_facts_in_its_task(tmp_path, db,
                                                                            monkeypatch):
    needs_sources("superpowers", "gitleaks")
    say_installed(monkeypatch)
    from harness.haskap_agents import planner
    from harness.ui import plan_runs
    from tests.haskap_agents.test_haskap_agents import opener

    proj = _project(tmp_path)
    t = db.put(_fact(proj, "test_command", "The tests pass with: pytest -q tests/login"))
    d = db.put(_fact(proj, "decision", "You rejected run host-1's result: \"no new deps\"."))
    plan = [{"entry": "superpowers", "does": "fix it", "memory": [t.ref, d.ref]},
            {"entry": "gitleaks", "entry_point": "scan", "does": "check secrets", "uses": [1]}]
    task = {"title": "Fix login", "goal": "Users can log in", "kill_criteria": ["schema"],
            "plan": plan}
    bad = {**task, "plan": [{**plan[0], "memory": ["m999"]}]}
    op, made = opener([[("call", "propose_task", task), ("text", "proposed")],
                       [("call", "propose_task", bad), ("text", "x")]])
    conv = _planner(tmp_path, proj)
    view = planner.first_turn(conv, op)
    assert t.ref in made[0].texts[0] and "pytest -q tests/login" in made[0].texts[0]
    assert "remember" in [s.name for s in conv.specs()]
    assert not made[0].results[0]["isError"], made[0].results[0]
    assert view["plan"][0]["memory"] == [t.ref, d.ref] and "memory" not in view["plan"][1]
    wf = plan_runs.workflow_of_plan(view["task"], view["plan"], shared=True, code=True,
                                    memory=plan_runs.memory_texts(view))
    first, second = wf["nodes"][0], wf["nodes"][1]
    assert "pytest -q tests/login" in first["task"] and "no new deps" in first["task"]
    assert "verified by Haskap in run host-1" in first["task"]
    assert "pytest" not in second["task"]
    # A fact that is not one is refused, so the planner can fix it.
    planner.say(view["id"], "again", root=tmp_path / "agents", opener=op)
    assert made[0].results[1]["isError"] and "m999" in made[0].results[1]["content"][0]["text"]


def test_a_conversation_without_memory_is_given_none(tmp_path, db):
    from harness.haskap_agents import planner
    from tests.haskap_agents.test_haskap_agents import opener

    proj = _project(tmp_path)
    db.put(_fact(proj, "test_command", "The tests pass with: pytest -q"))
    ms.save(project=proj, left_out=True)
    op, made = opener([[("text", "ok")]])
    planner.first_turn(_planner(tmp_path, proj), op)
    assert "pytest" not in made[0].texts[0]
    # Remember between runs off: no conversation is given any, the project back in.
    ms.save(project=proj, left_out=False)
    ms.save(on=False)
    conv = _planner(tmp_path, proj)
    assert not conv.uses_memory()
    op, made = opener([[("text", "ok")]])
    planner.first_turn(conv, op)
    assert "pytest" not in made[0].texts[0]


# ----------------------------------------------------------------- guests

def test_guests_get_project_facts_only_unless_settings_gives_them_more(tmp_path, db):
    from harness.haskap_agents import groupchat

    proj = _project(tmp_path)
    t = db.put(_fact(proj, "test_command", "The tests pass with: pytest -q"))
    d = db.put(_fact(proj, "decision", "You rejected run host-1: \"too many deps\"."))
    n = db.put(_fact(proj, "remembered", "we prefer tabs"))
    doc = {"project": {"path": proj}, "task": {"goal": "fix"},
           "plan": [{"n": 1, "entry": "superpowers", "memory": [t.ref, d.ref, n.ref]}]}
    seen = groupchat.brief(doc, "@Critic is this sound?")
    assert "pytest -q" in seen and "too many deps" not in seen and "tabs" not in seen
    assert '"memory"' not in seen and t.ref not in seen
    assert ms.save(share=ms.share_of("all", ms.current()["kinds"]))["ok"]
    loose = groupchat.brief(doc, "@Critic is this sound?")
    assert "too many deps" in loose and "tabs" in loose
    assert ms.share_choice() == "all"
    # Only what is ticked: notes, not decisions or facts.
    assert ms.save(share={k: k == "remembered" for k in ms.DEFAULT_SHARE})["ok"]
    only = groupchat.brief(doc, "@Critic is this sound?")
    assert "tabs" in only and "too many deps" not in only and "pytest -q" not in only
    assert ms.share_choice() == "custom"
    # A kind Haskap doesn't keep is never given: it can't be ticked, and no longer keeping it
    # takes it away.
    assert not ms.save(kinds={"decision": False}, share={"decision": True})["ok"]
    assert ms.save(kinds={"remembered": False})["ok"]
    assert ms.current()["share"]["remembered"] is False and ms.shares_on() == ()
    assert "tabs" not in groupchat.brief(doc, "@Critic is this sound?")
    assert ms.save(kinds={"remembered": True}, share={"test_command": True})["ok"]
    # Ticked back to project facts only: that ready-made choice again.
    assert ms.save(share=ms.share_of("facts", ms.current()["kinds"]))["ok"]
    assert ms.share_choice() == "facts"
    # Memory off for the conversation: no facts at all; nor with Remember between runs off.
    assert "pytest" not in groupchat.brief({**doc, "memory": False}, "@Critic?")
    ms.save(on=False)
    assert "pytest" not in groupchat.brief(doc, "@Critic?")


# ----------------------------------------------------------------- an entry started from its page

def test_notes_never_reach_the_working_copy_the_candidate_or_the_approved_branch(
        tmp_path, monkeypatch, db):
    if not _bwrap():
        pytest.skip("the sandbox the tests run in cannot start here")
    import subprocess

    from harness.entries import run as entry_run
    from tests.host.host_world import FIXED, TEST_COMMAND, TEST_ID, World, act
    from tests.host.test_host_checks import _wf

    w = World(tmp_path, monkeypatch, git=True)
    seen: list[dict] = []
    inner = entry_run.run_entry

    def spy(entry_id, entry_point_id, **kw):
        seen.append({"entry": entry_id, "inputs": dict(kw["inputs"]),
                     "workspace": Path(kw["workspace"])})
        return inner(entry_id, entry_point_id, **kw)

    monkeypatch.setattr(entry_run, "run_entry", spy)
    w.script = {"claude-code": lambda n: act(workspace={"app.py": FIXED})}
    notes = "# Project notes from Haskap\n\n- The tests pass with: NOTE-MARKER-42\n"
    wf = _wf()
    wf["nodes"][0]["notes"] = notes
    settings = {"tests": TEST_COMMAND, "fail_to_pass": (TEST_ID,), "protected": ("tests/**",),
                "reviewers": ("openai/gpt-6-luna",)}
    assert w.host(wf, **settings).start()["status"] == "waiting"
    first = seen[0]
    # A host agent gets them as its notes input, a file outside the working copy.
    path = first["inputs"]["notes"]
    assert path.read_text(encoding="utf-8").strip() == notes.strip()
    assert not path.resolve().is_relative_to(w.workspace.resolve())
    assert "NOTE-MARKER-42" not in Path(first["inputs"]["task"]).read_text(encoding="utf-8")
    res = w.host(wf, **settings).results()["check"]
    patch = (w.run_dir / "host" / "candidates" / res["candidate"]["id"] / "change.patch"
             ).read_text(encoding="utf-8")
    assert "NOTE-MARKER-42" not in patch and "app.py" in patch
    changed = json.dumps(res["change"])
    assert "notes" not in changed and "CLAUDE.md" not in changed and "AGENTS.md" not in changed
    status = w.host(wf, **settings).resume({"decision": "approve"})
    branch = status["applied"]["branch"]
    files = subprocess.run(["git", "-C", str(w.repo), "ls-tree", "-r", "--name-only", branch],
                           check=True, capture_output=True, text=True).stdout.split()
    assert sorted(files) == ["app.py", "tests/test_app.py"]
    grep = subprocess.run(["git", "-C", str(w.repo), "grep", "-c", "NOTE-MARKER-42", branch],
                          capture_output=True, text=True, check=False)
    assert grep.returncode == 1                    # found nowhere on the branch


def test_any_other_entry_gets_the_notes_in_its_task(tmp_path, monkeypatch):
    from tests.host.host_world import World, act

    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": lambda n: act(outputs={"report": ("report", "report.md", "# R\n")})}
    wf = {"format": "haskap-host/1", "name": "r", "start": "r",
          "nodes": [{"id": "r", "type": "entry", "entry": "researcher", "entry_point": "report",
                     "task": "Research it.", "notes": "- NOTE-MARKER-7", "workspace": "own"}],
          "edges": [{"from": "r", "to": "end"}]}
    w.host(wf).start()
    (call,) = w.calls
    assert call["task"].startswith("- NOTE-MARKER-7") and "Research it." in call["task"]
    assert not (call["workspace"] / "notes.md").exists()


# Returns: The file Codex reads as its own global AGENTS.md in the run of launch plan ``plan``.
def _codex_notes(plan) -> Path:
    place = Path(plan.env["CODEX_HOME"]) / "AGENTS.md"
    return next((Path(copy) for copy, at in plan.swapped if Path(at) == place), place)


@pytest.mark.parametrize("host", ["claude-code", "codex", "opencode"])
def test_a_host_agent_gets_its_own_notes_file_and_your_claude_md_and_agents_md_are_untouched(
        tmp_path, monkeypatch, host):
    from harness.entries import install, registry
    from harness.entries import run as entry_run
    from harness.entries.contract import RunContext
    from harness.runtime import toolchains
    from harness.subscription import claude_code as cc

    e = registry.get(host)
    if e is None:
        pytest.skip(f"{host} is not listed here")
    if host == "codex":
        # Its runner reads Codex's bundled model catalogue from the pinned source.
        needs_source(e)
    binary = tmp_path / "bin" / "agent"
    binary.parent.mkdir()
    binary.touch()
    monkeypatch.setattr(cc, "installed", lambda: {"binary": binary, "home": tmp_path})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")
    monkeypatch.setattr(toolchains, "codex", lambda: {"binary": binary, "home": tmp_path})
    monkeypatch.setattr(install, "program", lambda entry, d: binary)
    ws, out, scratch, inputs = (tmp_path / n for n in ("ws", "out", "scratch", "inputs"))
    for d in (ws, out, scratch, inputs):
        d.mkdir()
    mine = {"CLAUDE.md": "# My own Claude notes\n", "AGENTS.md": "# My own agent notes\n"}
    for name, text in mine.items():
        (ws / name).write_text(text, encoding="utf-8")
    (inputs / "task.md").write_text("Fix the bug.", encoding="utf-8")
    (inputs / "notes.md").write_text("# Project notes from Haskap\n\n- NOTE-MARKER-9\n", encoding="utf-8")
    model = {"claude-code": "anthropic/claude-haiku-5-5"}.get(host, "openai/gpt-5.4")
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "bin",
                     workspace=ws, outputs_dir=out, scratch=scratch,
                     inputs={"task": inputs / "task.md", "notes": inputs / "notes.md"},
                     connection="api_key", model=model, proxy_port=18080,
                     proxy_token="hx-" + "a" * 32)
    plan = entry_run.load_runner(e).prepare(ctx)
    # The person's own files: unchanged, and no file was added to the working copy.
    assert {p.name: p.read_text(encoding="utf-8") for p in ws.iterdir()} == mine
    if host == "claude-code":
        k = plan.argv.index("--append-system-prompt-file")
        given = Path(plan.argv[k + 1])
    elif host == "codex":
        # (In its kept home it sees Haskap's read-only copy of the file: LaunchPlan.swapped.)
        given = _codex_notes(plan)
    else:
        conf = json.loads((Path(plan.env["OPENCODE_CONFIG_DIR"]) / "opencode.json").read_text(encoding="utf-8"))
        # (Its own instructions: Haskap's notes, and the working copy's AGENTS.md, which it
        # reads as without Haskap.)
        (instr,) = [i for i in conf["instructions"] if not Path(i).resolve().is_relative_to(
            ws.resolve())]
        given = Path(instr)
    assert "NOTE-MARKER-9" in given.read_text(encoding="utf-8")
    assert given.name == ("CLAUDE.md" if host == "claude-code" else "AGENTS.md")
    assert given.resolve().is_relative_to(scratch.resolve())
    assert not given.resolve().is_relative_to(ws.resolve())
    # Without notes, nothing of the kind is given.
    plain = entry_run.load_runner(e).prepare(
        RunContext(**{**ctx.__dict__, "inputs": {"task": inputs / "task.md"},
                      "scratch": tmp_path / "scratch2"}))
    assert "--append-system-prompt-file" not in plain.argv


# ----------------------------------------------------------------- Settings, Memory

def test_memory_is_on_by_default_and_a_project_can_be_left_out():
    now = ms.current()
    assert now["on"] is True and now["left_out"] == frozenset()
    assert ms.shares_on() == memory.FACT_KINDS and ms.share_choice() == "facts"
    assert all(now["kinds"].values())
    assert ms.is_on("/some/project") and not ms.is_on("") and ms.is_on("*")
    assert ms.save(project="/some/project", left_out=True)["ok"]
    assert not ms.is_on("/some/project") and ms.is_on("/other") and ms.left_out("/some/project")
    assert ms.save(project="/some/project", left_out=False)["ok"]
    assert ms.is_on("/some/project")
    # The one switch: off, nothing anywhere (the notes for every project included).
    assert ms.save(on=False)["ok"]
    assert not ms.is_on("/some/project") and not ms.is_on("*")
    assert not ms.save(on="off")["ok"]
    assert not ms.save(project="*", left_out=True)["ok"]
    assert not ms.save(share={"claims": True})["ok"]
    assert not ms.save(kinds={"claims": True})["ok"]


def test_recall_ranks_the_facts_a_request_is_about_first(tmp_path, db):
    proj = _project(tmp_path)
    db.put(_fact(proj, "build", "Build files: Cargo.toml"))
    a = db.put(_fact(proj, "test_command", "The tests pass with: pytest tests/login"))
    db.put(_fact(proj, "protected_paths", "Protected paths: docs/**"))
    got = memory.ranked(db.facts(proj), "the login tests fail", 1, 4000, db=db)
    assert [f.id for f in got] == [a.id]


# The project filter matches text in notes, project names and folders with the same
# case rules. SQL pattern characters in a search are ordinary text.
def test_memory_search_ignores_case_in_other_languages(tmp_path, monkeypatch, db):
    from harness.ui import memory_routes

    project = _project(tmp_path)
    other = str(tmp_path / "Fußweg")
    db.put(_fact(project, "remembered", r"ÉCOLE Привет Straße 50% a_b x\y"))
    db.put(_fact(other, "remembered", "50g a-b xy"))
    monkeypatch.setattr(memory_routes, "known", lambda state: {
        project: {"project": project, "name": "Notes", "used": 0},
        other: {"project": other, "name": "Größe", "used": 0}})

    for query in ("école", "ПРИВЕТ", "STRASSE", "50%", "a_b", r"x\y"):
        rows = memory_routes.projects_page(None, q=query)["projects"]
        assert [row["project"] for row in rows] == [project], query
    for query in ("GRÖSSE", "FUSSWEG"):
        rows = memory_routes.projects_page(None, q=query)["projects"]
        assert [row["project"] for row in rows] == [other], query


# ----------------------------------------------------------------- the API

class _Handler:
    def __init__(self, state):
        self.state = state
        self.out: list = []

    def _json(self, status, body):
        self.out.append((status, body))


def test_the_memory_api_views_and_changes_only_known_projects(tmp_path, monkeypatch, db):
    from harness.ui import agents_routes, host_runs

    proj = _project(tmp_path)
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": proj, "name": "proj"})
    h = _Handler(SimpleNamespace(host_runs_root=tmp_path / "runs"))
    (tmp_path / "runs").mkdir()
    assert agents_routes.post(h, "/api/memory/facts", {"text": "we deploy with make ship"})
    assert h.out[-1][0] == 200
    fid = h.out[-1][1]["fact"]["id"]
    assert agents_routes.get(h, "/api/memory", {})
    page = h.out[-1][1]
    assert page["project"]["project"] == proj and page["project"]["on"] is True
    (row,) = page["project"]["facts"]
    assert row["source_words"] == "You added this in Settings" and row["kind"] == "remembered"
    assert [k["id"] for k in page["settings"]["kinds"]][:2] == ["test_command", "build"]
    # A folder Haskap knows nothing of is never read: refused.
    assert agents_routes.get(h, "/api/memory", {"project": ["/etc"]})
    assert h.out[-1][0] == 404 and "project" not in h.out[-1][1]
    # Every project Haskap knows is listed, Everywhere apart.
    assert agents_routes.get(h, "/api/memory/projects", {})
    listed = h.out[-1][1]
    assert [r["project"] for r in listed["projects"]] == [proj] and listed["everywhere"]["project"] == "*"
    assert agents_routes.post(h, f"/api/memory/facts/{fid}", {"text": "we ship with make"})
    assert h.out[-1][1]["fact"]["text"] == "we ship with make"
    assert agents_routes.post(h, "/api/memory/settings", {"share_choice": "all"})
    assert h.out[-1][0] == 200 and h.out[-1][1]["settings"]["share_choice"] == "all"
    assert ms.shares_on() == tuple(memory.KINDS)
    assert agents_routes.post(h, "/api/memory/settings", {"share_choice": "everything"})
    assert h.out[-1][0] == 400
    assert agents_routes.post(h, "/api/memory/settings", {"project": proj, "left_out": True})
    assert not ms.is_on(proj)
    assert agents_routes.get(h, "/api/memory/projects", {})
    assert h.out[-1][1]["projects"][0]["left_out"] is True
    assert h.out[-1][1]["given"] == {"total": 0, "names": []}
    # A folder Haskap doesn't know can't be left out.
    assert agents_routes.post(h, "/api/memory/settings", {"project": "/etc", "left_out": True})
    assert h.out[-1][0] == 400 and "/etc" not in ms.current()["left_out"]
    assert agents_routes.post(h, f"/api/memory/facts/{fid}/delete", {})
    assert h.out[-1][0] == 200 and db.facts(proj) == []
    # A planner conversation's switch.
    conv = _planner(tmp_path, proj)
    monkeypatch.setattr("harness.haskap_agents.conversation.store",
                        lambda root=None: tmp_path / "agents")
    assert agents_routes.post(h, f"/api/agents/c/{conv.id}/memory", {"use": False})
    assert h.out[-1] == (200, {"ok": True, "memory": False})


# The models that did not do a step in a project are listed with its memory and deleted there, one or with
# the project; nothing of them is kept while memory is off or the project is left out.
def test_models_that_did_not_do_a_step_are_listed_and_cleared_with_the_project(tmp_path, monkeypatch, db):
    from harness.host import refusals
    from harness.ui import agents_routes, host_runs

    proj = _project(tmp_path)
    monkeypatch.setattr(refusals, "_known_path", lambda: tmp_path / "refusals.jsonl")
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": proj, "name": "proj"})
    (tmp_path / "runs").mkdir()
    h = _Handler(SimpleNamespace(host_runs_root=tmp_path / "runs"))
    row = {"entry": "docling", "from_model": "anthropic/claude-haiku-5-5", "kind": "project"}

    def listed():
        agents_routes.get(h, "/api/memory", {})
        return h.out[-1][1]["project"]["refused"]
    refusals.remember(row, proj)
    refusals.remember({**row, "entry": "gone-entry", "kind": "safety"}, proj)
    refusals.remember(row, str(tmp_path / "other"))
    words = [r["words"] for r in listed()]
    assert sorted(words) == ["Claude Haiku 5.5 declined gone-entry under its safety rules",
                             "Claude Haiku 5.5 would not use Docling"]
    one = {"project": proj, "entry": "docling", "model": row["from_model"]}
    assert refusals.planning_note("docling", "Docling", row["from_model"], proj)
    assert agents_routes.post(h, "/api/memory/refused/forget", one) and h.out[-1][0] == 200
    assert refusals.planning_note("docling", "Docling", row["from_model"], proj) == ""
    assert agents_routes.post(h, "/api/memory/refused/forget", one) and h.out[-1][0] == 404
    assert [r["entry"] for r in listed()] == ["gone-entry"]
    # Left out: what is there stays, nothing is added, and the planner is told nothing.
    ms.save(project=proj, left_out=True)
    refusals.remember({**row, "entry": "new"}, proj)
    assert [r["entry"] for r in listed()] == ["gone-entry"]
    assert refusals.planning_note("gone-entry", "Gone", row["from_model"], proj) == ""
    ms.save(project=proj, left_out=False)
    assert agents_routes.post(h, "/api/memory/forget", {"project": proj, "confirm": True})
    assert listed() == [] and len(refusals.of_project(str(tmp_path / "other"))) == 1
    ms.save(on=False)
    refusals.remember(row, proj)
    assert refusals.of_project(proj) == []


# A message asks to remember in the person's language too ("记住", "merk dir"), each word only
# as a whole word ("Linie" does not hold "nie"); English is read as before.
@pytest.mark.parametrize("text, asks", [
    ("Please remember that we deploy with make ship.", True),
    ("We deploy with make ship.", False),
    ("Merk dir: wir deployen mit make ship.", True),
    ("Die Linie ist rot.", False),
    ("Souviens-toi que nous déployons avec make ship.", True),
    ("N’oubliez pas les tests.", True),
    ("请记住我们用 make ship 部署。", True),
    ("我们用 make ship 部署。", False),
    ("make ship でデプロイすることを覚えておいて", True),
    ("make ship로 배포한다는 걸 기억해 줘", True),
    ("याद रखना कि हम make ship से डिप्लॉय करते हैं", True),
    ("Recuerda que desplegamos con make ship.", True),
    ("Lembre-se: usamos make ship.", True),
])
def test_asking_to_remember_in_the_persons_language(text, asks):
    assert memory.asks_to_remember(text) is asks


def test_remember_keeps_the_persons_words_in_their_language(tmp_path, db):
    proj = _project(tmp_path)
    conv = _planner(tmp_path, proj, "请记住：我们用 make ship 部署。")
    ok_text, err = conv.remember({"text": "我们用 make ship 部署"})
    assert not err, ok_text
    assert [f.text for f in db.facts(proj)] == ["我们用 make ship 部署"]


# Recall matches words of any script: a Chinese or German request finds the fact it is about;
# an English one as before.
def test_recall_in_other_languages(tmp_path, db):
    proj = _project(tmp_path)
    zh = db.put(_fact(proj, "remembered", "部署前先运行登录测试"))
    de = db.put(_fact(proj, "remembered", "Die Datenbank-Migration läuft über make migrate"))
    en = db.put(_fact(proj, "test_command", "The tests pass with: pytest tests/login"))

    def first(query: str) -> int:
        return memory.ranked(db.facts(proj), query, 1, 4000, db=db)[0].id

    assert first("登录测试失败了") == zh.id
    assert first("Wie läuft die Migration?") == de.id
    assert first("the login tests fail") == en.id


# A conversation's file that holds a list (damaged, or not Haskap's) names no project.
def test_a_conversation_file_that_is_a_list_names_no_project(tmp_path):
    (tmp_path / "planner-1.json").write_text('[{"path": "/tmp"}, 5, 6]', encoding="utf-8")
    (tmp_path / "planner-2.json").write_text('{"project": {"path": "/srv"}, "updated": 5}', encoding="utf-8")
    assert [path for path, _name, _at in memory._CONVERSATIONS.projects(tmp_path)] == ["/srv"]
