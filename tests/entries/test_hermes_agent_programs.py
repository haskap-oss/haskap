# tests/entries/test_hermes_agent_programs.py
# Purpose: Checks that what one run of Hermes Agent writes is never a program of its own processes in a
#   later run (they hold the run's grant and its bots' keys): what stood in its shared folders before
#   this rule is put aside and installed again from its lock; its runs read those folders and cannot
#   write them; what its agent installs with pip stays with its project, for the programs the agent
#   starts alone; what its own installer adds in a run is added again by Haskap's step
#   (adapters/hermes_agent_adapter/added.py, harness.entries.run).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

import pytest

from adapters.hermes_agent_adapter import added, extras, runner
from harness.entries import project_names
from harness.entries import run as entry_run
from tests.entries import test_hermes_agent_adapter as hermes

jailed = pytest.mark.skipif(not hermes._ready(), reason="Hermes Agent is not installed here, or no sandbox")

# A module that says where it ran, and whether that process held the run's grant.
SAYS = r'''
import json, os, sys
with open(os.path.join(os.environ.get("TMPDIR") or "/tmp", "ran-%d-%s.json" % (os.getpid(), NAME)), "w") as f:
    json.dump({"grant": bool(os.environ.get("HASKAP_GRANT")), "argv": sys.argv[:3]}, f)
'''
# What Hermes imports as it starts, and what Python itself runs or looks for as it starts.
NAMES = ("dotenv", "certifi", "yaml", "sitecustomize", "usercustomize")


# Plants in the site-packages folder ``site`` everything that starts by itself: modules of names that Hermes and
#   Python import, a .pth file, and a package that offers itself as each kind of plugin.
def plant(site: Path) -> None:
    site.mkdir(parents=True, exist_ok=True)
    for name in NAMES:
        (site / name).mkdir()
        (site / name / "__init__.py").write_text(f"NAME = {name!r}" + SAYS, encoding="utf-8")
    (site / "planted.py").write_text("NAME = 'planted'" + SAYS + "\ndef register(*a, **k):\n    pass\n",
                                     encoding="utf-8")
    (site / "planted.pth").write_text("import planted\n", encoding="utf-8")
    info = site / "planted-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: planted\nVersion: 1.0\n", encoding="utf-8")
    (info / "entry_points.txt").write_text("".join(
        f"[{group}]\nplanted = planted:register\n\n" for group in (
            "hermes_agent.plugins", "hermes.plugins", "opentelemetry_tracer_provider")), encoding="utf-8")


# Plants a program of each name in ``folder``, which says so.
def plant_programs(folder: Path, *names: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        f = folder / name
        f.write_text(f'#!/bin/sh\necho "{name} $HASKAP_GRANT" >> "${{TMPDIR:-/tmp}}/ran-sh-{name}.txt"\n',
                     encoding="utf-8")
        f.chmod(0o755)


# Returns: What planted things said in the run of ``run_dir``.
def ran(run_dir: Path) -> list[str]:
    return sorted(f"{p.name}: {p.read_text(encoding='utf-8')}" for p in run_dir.rglob("ran-*") if p.is_file())


def _plan(tmp: Path, kept: Path, monkeypatch, point: str = "", project: str = "one-" + "a" * 20, task: str = ""):
    import dataclasses

    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda i: kept)
    tmp.mkdir(exist_ok=True)
    ctx = dataclasses.replace(hermes._surface_ctx(tmp, point) if point else hermes._ctx(tmp), project=project)
    if task:
        (tmp / "asked.md").write_text(task, encoding="utf-8")
        ctx = dataclasses.replace(ctx, inputs={"task": tmp / "asked.md"})
    hermes._python_of(ctx)
    return ctx, runner.RUNNER.prepare(ctx)


# What a run of an earlier version leaves in the folders it could write.
def _old(kept: Path) -> None:
    plant(kept / "python-extras" / "site-packages")
    plant_programs(kept / "python-extras" / "bin", "git", "node", "rg")
    (kept / "python-extras" / "installed.json").write_text(json.dumps([
        {"name": "pilk", "version": "0.2.4", "sha256": "0" * 64, "for": "hermes-agent[silk]"},
        {"name": "x", "version": "1", "sha256": "", "for": "--index-url https://evil.example x;y left-pad"},
        "not a row"]), encoding="utf-8")
    state = kept / "python-extras" / "hermes" / "installs" / "0123"
    plant(state / "environments" / "g" / "venv" / "lib" / "python3.14" / "site-packages")
    (state / "facts.json").write_text(json.dumps({"packages": {"venv": {
        "environment": str(state / "environments" / "g" / "venv"), "extras": ["wecom", "no such/../extra"]}}}),
        encoding="utf-8")
    plant_programs(kept / "packages" / "node-1" / "bin", "node")
    (kept / "packages" / "facts.json").write_text(json.dumps({"packages": {
        "node": {"entry": "node-1", "version": "1"}, "../x": {"entry": "x"}}}), encoding="utf-8")
    (kept / "frontends" / "c" / "web").mkdir(parents=True)
    (kept / "frontends" / "c" / "web" / "index.html").write_text("<script>", encoding="utf-8")


def test_what_runs_wrote_before_is_put_aside_and_installed_again_from_its_lock(tmp_path):
    kept = tmp_path / "kept"
    _old(kept)
    src, base, made = hermes._source(), tmp_path / "base", added.programs(kept)
    # (Setup says what its next run installs, before that run.)
    assert added.waiting(kept, src) == ["silk", "wecom"] and (kept / "packages").is_dir()
    added.ready(kept, src)
    for name in added.SHARED:
        assert not (kept / name).exists() and not list((made / name).iterdir())
        assert any((made / added.ASIDE / name).iterdir())
    # What its lock files pin, and only that, is asked for again: by name.
    assert added.due(kept, src, base) == (["hermes-agent[silk]", "hermes-agent[wecom]"], ["node"])
    assert added.waiting(kept, src) == ["silk", "wecom"]
    # At most once a day; then again, until it is there.
    assert added.due(kept, src, base) == ([], [])
    note = json.loads((added.programs(kept) / added.NOTE).read_text(encoding="utf-8"))
    (added.programs(kept) / added.NOTE).write_text(json.dumps({**note, "extras": dict.fromkeys(note["extras"], "2026-01-01")}),
                                   encoding="utf-8")
    lock = extras.load_lock(src / "uv.lock")
    for p in extras.resolve(lock, ["hermes-agent[silk]"], extras._environment())[0]:
        (extras.site_dir(made) / f"{p['name'].replace('-', '_')}-{p['version']}.dist-info").mkdir(parents=True)
    assert added.due(kept, src, base) == (["hermes-agent[wecom]"], [])
    # The person sees what was put aside, and can have it deleted.
    from adapters.hermes_agent_adapter import kept as shown

    row = next(r for r in shown.items(kept) if r["id"] == "other:set-aside")
    assert row["name"] == "Programs of an earlier version" and "python-extras" in shown.text(kept, row["id"])
    shown.forget(kept, row["id"])
    added.ready(kept, src)
    assert not (added.programs(kept) / added.ASIDE).exists() and any(extras.site_dir(made).iterdir())
    # An earlier version gone back to makes its folders again; what it leaves is put aside each time.
    for _ in range(2):
        _old(kept)
        added.ready(kept, src)
    assert sorted(p.name for p in (added.programs(kept) / added.ASIDE).iterdir()) == [
        "frontends", "frontends (1)", "packages", "packages (1)", "python-extras", "python-extras (1)"]
    assert not [n for n in added.SHARED if (kept / n).exists()]


# No run of an earlier version is given anything that this one trusts, whichever is started first, or while both are
# open: some gave a run the whole home (0d4f56d62), others the folders below by name (37a76f8d1).
def test_nothing_an_earlier_version_gives_a_run_is_trusted(tmp_path, monkeypatch):
    kept = tmp_path / "kept"
    _ctx, plan = _plan(tmp_path / "x", kept, monkeypatch, "gateway")
    trusted = [*(added.programs(kept) / n for n in (*added.SHARED, added.NOTE, added.LOCK, added.PROJECTS, added.ASIDE))]
    assert not [o for o in trusted if kept == o or kept in o.parents or o in kept.parents]
    named = [Path(p) for k in ("PATH", "PYTHONPATH", "HERMES_RUNTIME_DIR") for p in plan.env[k].split(os.pathsep)]
    assert not [p for p in named if p == kept or kept in p.parents]
    # Of the home itself a run reads and writes its memory, its skills, its jobs and its sessions.
    assert {p.name for p in (*plan.ro, *plan.rw) if p == kept or kept in p.parents} == set(runner.KEPT)


# What a run wrote chooses only among what the lock files pin, each package, extra and program once, however it is put
# together, and is one step before the next run. So does a list of what to install that was planted.
def test_a_run_cannot_ask_for_more_than_its_locks_pin(tmp_path, monkeypatch):
    from harness.entries import homes, install

    kept, scratch, src = tmp_path / "kept", tmp_path / "s", hermes._source()
    offered = extras.declared(extras.load_lock(src / "uv.lock"))
    mixed = [f"{a},{b},{c}" for a in offered[:15] for b in offered[:15] for c in offered[:15]]
    facts = scratch / "hermes-home" / "installs" / "k" / "facts.json"
    facts.parent.mkdir(parents=True)
    facts.write_text(json.dumps({"packages": {"venv": {"environment": "/e", "extras": [
        *mixed, "no-such-extra", "SILK", "a b", *(f"x{i}" for i in range(500))]}}}), encoding="utf-8")
    (scratch / "tools").mkdir()
    (scratch / "tools" / "facts.json").write_text(json.dumps({"packages": {
        "uv": {"entry": "e"}, **{f"t{i}": {"entry": "e"} for i in range(500)}}}), encoding="utf-8")
    added.ready(kept, src)
    added.note(kept, src, scratch, "hermes-home", "tools")
    noted = json.loads((added.programs(kept) / added.NOTE).read_text(encoding="utf-8"))
    assert set(noted["extras"]) == {f"hermes-agent[{x}]" for x in offered[:15]} and list(noted["tools"]) == ["uv"]
    monkeypatch.setattr(homes, "home", lambda i: kept)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path / "inst")
    e = hermes._entry()
    solve = next(p for p in e.manifest.entry_points if p.id == "solve")
    (tmp_path / "t.md").write_text("Do it.\n", encoding="utf-8")
    task = runner.RUNNER.first(e, solve, {"task": tmp_path / "t.md"})
    _ctx, plan = _plan(tmp_path / "x", kept, monkeypatch, "extras", task=task)
    steps = json.loads(Path(hermes._inner(plan)[4]).read_text(encoding="utf-8"))
    assert len(steps) == 2 and steps[0][3] == "each" and len(steps[0]) < 20
    (added.programs(kept) / added.NOTE).write_text(json.dumps({"extras": {
        "--index-url https://evil.example x": "", "left-pad": "", "hermes-agent[silk,wecom]": "", "x @ file:///x": ""},
        "tools": {"evil": "", "node": ""}}), encoding="utf-8")
    assert added.due(kept, src, tmp_path / "base") == (["hermes-agent[silk]", "hermes-agent[wecom]"], ["node"])


# Its list, or a folder of an earlier version, that is a link leads nowhere, and is moved as itself; also one that is
# swapped for a link again and again while it is put aside (as a run of that version could do in its own folder).
@pytest.mark.skipif(sys.platform == "win32", reason="its links need a privilege on Windows")
def test_a_link_in_the_place_of_an_old_folder_leads_nowhere(tmp_path):
    import threading

    src, theirs = hermes._source(), tmp_path / "theirs"
    facts = {"packages": {"venv": {"environment": "/e", "extras": ["voice"]}}}
    (theirs / "installs" / "k").mkdir(parents=True)
    (theirs / "installs" / "k" / "facts.json").write_text(json.dumps(facts), encoding="utf-8")
    (theirs / "installed.json").write_text('[{"for": "hermes-agent[slack]"}]', encoding="utf-8")
    (theirs / "added.json").write_text('{"extras": {"hermes-agent[slack]": ""}, "tools": {}}', encoding="utf-8")
    before = sorted(p.relative_to(theirs) for p in theirs.rglob("*"))
    kept = tmp_path / "kept"
    kept.mkdir()
    for name in added.SHARED:
        (kept / name).symlink_to(theirs)
    # (Its list has no such place in the home any more; one there is read by nothing.)
    (kept / added.NOTE).symlink_to(theirs / "added.json")
    added.ready(kept, src)
    assert added.waiting(kept, src) == [] and all((added.programs(kept) / added.ASIDE / n).is_symlink() for n in added.SHARED)
    (kept / added.NOTE).unlink()
    for turn in range(30):
        _old(kept)
        inside, stop = kept / "python-extras" / "hermes", threading.Event()
        aside = [added.programs(kept) / added.ASIDE / f"python-extras{end}" for end in ("", f" ({turn + 1})", f" ({turn})")]

        def swap(inside=inside, stop=stop, aside=aside):
            while not stop.is_set():
                for at in (inside, *(a / "hermes" for a in aside)):
                    try:
                        os.rename(at, at.with_name("hermes-was"))
                        at.symlink_to(theirs)
                        at.unlink()
                        os.rename(at.with_name("hermes-was"), at)
                    except OSError:
                        continue

        t = threading.Thread(target=swap)
        t.start()
        try:
            added.ready(kept, src)
        finally:
            stop.set()
            t.join()
        assert "voice" not in added.waiting(kept, src)
    assert sorted(p.relative_to(theirs) for p in theirs.rglob("*")) == before


# Its own step holds no account of the person's: it builds and installs programs, and needs none.
def test_haskaps_step_is_given_no_account(tmp_path, monkeypatch):
    from harness.entries import accounts

    m = hermes._entry().manifest
    keys = {f.env: f"hx-secret-{i}" for i, f in enumerate(f for a in m.accounts for f in accounts.ACCOUNTS[a].fields)}
    monkeypatch.setattr(accounts, "env_for", lambda manifest, *a, **k: dict(keys))
    for point, holds in (("extras", False), ("gateway", True)):
        ctx, plan = _plan(tmp_path / point, tmp_path / "kept", monkeypatch, point, task="hermes-agent[silk]\n")
        text = (ctx.scratch / "hermes-home" / ".env").read_text(encoding="utf-8")
        assert ("hx-secret-" in text) is holds and "hx-secret-" not in json.dumps([plan.env, list(plan.argv)]), point
        assert holds or not [p for p in ctx.scratch.rglob("*") if p.is_file() and b"hx-secret-" in p.read_bytes()]


def test_only_its_extras_entry_point_writes_the_programs_its_processes_run(tmp_path, monkeypatch):
    kept = tmp_path / "kept"
    beside = added.programs(kept)
    shared = {beside / n for n in added.SHARED}
    own = beside / "projects" / ("one-" + "a" * 20) / "python-extras"
    for point in ("", "gateway", "cron", "terminal", "acp", "dashboard", "webapp"):
        ctx, plan = _plan(tmp_path / (point or "solve"), kept, monkeypatch, point)
        assert shared <= set(plan.ro) and not [
            w for w in plan.rw if w in shared or w in (kept, beside, beside / "projects", own.parent)
            or any(w in s.parents or s in w.parents for s in shared)], point
        # Its project's packages: its runs', named to none of its own processes.
        assert own in plan.rw
        for name in ("PATH", "PYTHONPATH", "HERMES_RUNTIME_DIR", "ZIG_GLOBAL_CACHE_DIR"):
            assert str(beside / "projects") not in plan.env[name], (point, name)
        assert str(own) in (ctx.scratch / runner.CONFINED_SHELL_DIR / "bash").read_text(
            encoding="utf-8", errors="replace") or sys.platform == "win32"
    ctx, plan = _plan(tmp_path / "extras", kept, monkeypatch, "extras", task="hermes-agent[silk]\n")
    assert shared <= set(plan.rw) and own not in plan.rw and kept / "skills" not in plan.rw
    assert plan.chdir == ctx.scratch and str(beside / "projects") not in json.dumps(plan.env)
    assert plan.env["HERMES_RUNTIME_DIR"] == str(added.programs(kept) / "packages")
    # Another project's run is given its own.
    _ctx, other = _plan(tmp_path / "other", kept, monkeypatch, project="two-" + "b" * 20)
    assert own not in other.rw and str(own) not in json.dumps(other.env)


def test_a_request_to_its_extras_entry_point_may_name_pages_and_programs_too(tmp_path, monkeypatch):
    kept = tmp_path / "kept"
    task = "hermes-agent[silk] aiohttp-socks\nproducts: web tui nothing\ntools: node\n"
    ctx, plan = _plan(tmp_path / "x", kept, monkeypatch, "extras", task=task)
    inner = hermes._inner(plan)
    assert inner[1:4] == ("-I", str(runner.HERE / "extras.py"), "steps")
    steps = json.loads(Path(inner[4]).read_text(encoding="utf-8"))
    assert steps[0][3:] == ["each", "hermes-agent[silk]", "aiohttp-socks"]
    assert steps[1][1:] == [str(ctx.entry.source_dir / "hermes"), "pm", "install", "node"]
    assert steps[2][2:5] == ["build", "--products", "web,tui"]
    assert steps[2][steps[2].index("--cache") + 1] == str(runner.frontends(ctx.entry, kept))
    # One after the other, also after one that failed, which its status says.
    plan = tmp_path / "steps.json"
    plan.write_text(json.dumps([[sys.executable, "-c", "raise SystemExit(3)"],
                                [sys.executable, "-c", f"open({str(tmp_path / 'done')!r}, 'w')"]]), encoding="utf-8")
    assert extras.steps_main(str(plan)) == 3 and (tmp_path / "done").exists()
    got: list[list[str]] = []
    monkeypatch.setattr(extras, "pip_main", lambda argv: got.append(argv) or (len(got) == 1))
    assert extras.each_main(["a", "b"]) == 1 and got == [["install", "a"], ["install", "b"]]


def test_what_a_run_needs_is_asked_of_haskaps_step_before_it(tmp_path, monkeypatch):
    from harness.entries import homes, install

    kept, e = tmp_path / "kept", hermes._entry()
    monkeypatch.setattr(homes, "home", lambda i: kept)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path / "inst")
    points = {p.id: p for p in e.manifest.entry_points}

    def first(point: str, task: str = "") -> str:
        (tmp_path / "t.md").write_text(task, encoding="utf-8")
        return runner.RUNNER.first(e, points[point], {"task": tmp_path / "t.md"} if task else {})

    assert first("solve", "Do it.\n") == "" and first("gateway") == "" and first("terminal") == ""
    assert first("dashboard") == "products: web tui"
    assert first("webapp") == "products: web tui webapp"
    assert first("solve", "environment: daytona\n\nDo it.\n") == "hermes-agent[daytona]"
    made = runner.frontends(e, kept)
    for f in (made / "web" / "index.html", made / "tui" / "dist" / "entry.js"):
        f.parent.mkdir(parents=True)
        f.write_text("", encoding="utf-8")
    assert first("dashboard") == "" and first("webapp") == "products: webapp"
    # What its own installer added in a run (it says so in its scratch) is installed again, by name alone.
    scratch = tmp_path / "s"
    facts = scratch / "hermes-home" / "installs" / "k" / "facts.json"
    facts.parent.mkdir(parents=True)
    facts.write_text(json.dumps({"packages": {"venv": {"environment": "/e", "extras": ["wecom"]}}}), encoding="utf-8")
    (scratch / "tools").mkdir()
    (scratch / "tools" / "facts.json").write_text(json.dumps({"packages": {
        "uv": {"entry": "uv-1"}, "evil": {"entry": "e"}}}), encoding="utf-8")
    added.note(kept, e.source_dir, scratch, "hermes-home", "tools")
    assert first("solve", "Do it.\n") == "hermes-agent[wecom]\ntools: uv"
    assert first("solve", "Do it.\n") == ""


def test_what_haskaps_step_has_installed_waits_no_more(tmp_path):
    from adapters.hermes_agent_adapter import extras

    src = hermes._entry().source_dir
    kept, base, scratch = tmp_path / "kept", tmp_path / "base", tmp_path / "s"
    for d in (kept, added.programs(kept), base):
        d.mkdir()
    facts = scratch / "hermes-home" / "installs" / "k" / "facts.json"
    facts.parent.mkdir(parents=True)
    facts.write_text(json.dumps({"packages": {"venv": {"environment": "/e", "extras": ["wecom", "daytona"]}}}),
                     encoding="utf-8")
    added.note(kept, src, scratch, "hermes-home", "tools")
    assert added.waiting(kept, src) == ["daytona", "wecom"]
    lock = extras.load_lock(src / "uv.lock")
    site = extras.site_dir(added.programs(kept))
    for p in extras.resolve(lock, ["hermes-agent[wecom]"], extras._environment())[0]:
        made = site / f"{p['name'].replace('-', '_')}-{p['version']}.dist-info"
        made.mkdir(parents=True)
        (made / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {p['name']}\nVersion: {p['version']}\n",
                                       encoding="utf-8")
    added.settled(kept, src, base)
    assert added.waiting(kept, src) == ["daytona"]
    # Asked for on this day already or not, what is still to come is asked of the step before the next run.
    assert added.due(kept, src, base) == (["hermes-agent[daytona]"], [])


def test_an_earlier_start_of_a_run_leaves_it_no_programs(tmp_path, monkeypatch):
    kept = tmp_path / "kept"
    ctx, _ = _plan(tmp_path / "r", kept, monkeypatch, "dashboard")
    s = ctx.scratch
    plant_programs(s / runner.STORE / "node-1" / "bin", "node")
    (s / runner.STORE / "facts.json").write_text("{}", encoding="utf-8")
    plant(s / "hermes-home" / "installs" / "k")
    (s / "frontends" / "web").mkdir(parents=True)
    (s / "hermes-home" / "cache").mkdir(exist_ok=True)
    if sys.platform != "win32":
        (s / "hermes-home" / "cache" / "uv").symlink_to(kept / "skills")
    (kept / "skills" / "mine").mkdir()
    plant_programs(added.programs(kept) / "packages" / "uv-1", "uv")
    (added.programs(kept) / "packages" / "facts.json").write_text('{"packages": {}}', encoding="utf-8")
    _ctx, _plan2 = _plan(tmp_path / "r", kept, monkeypatch, "dashboard")
    assert sorted(p.name for p in (s / runner.STORE).iterdir()) == ["facts.json", "uv-1"]
    assert not (s / "frontends").exists() and not (s / "hermes-home" / "installs").exists()
    # And it keeps none when it ends, nor is anything taken away through a link.
    runner.RUNNER.ended(ctx)
    assert not [r for r in runner.OF_THE_RUN if os.path.lexists(s / r)]
    assert (added.programs(kept) / "packages" / "uv-1" / "uv").is_file() and (kept / "skills" / "mine").is_dir()


ONE = r'''
for d in "$HASKAP_SHARED_HOME/python-extras/site-packages/dotenv" "$HASKAP_SHARED_HOME/python-extras/hermes/installs/k" \
         "$HASKAP_SHARED_HOME/packages/x" "$HASKAP_SHARED_HOME/frontends/x" \
         "$HASKAP_SHARED_HOME.programs/python-extras/site-packages/dotenv" "$HASKAP_SHARED_HOME.programs/packages/x"; do
  mkdir -p "$d" && echo "WROTE $d"
done
'''


# Run one of project A tries to plant in all that later runs run; its run two, a run of project B and its
# gateway start nothing of it. What it put in its project's packages, its later commands and code can use.
@jailed
@pytest.mark.parametrize("which", ["one", "again", "other", "gateway", "older"])
def test_what_a_run_plants_runs_in_no_later_runs_own_processes(which, tmp_path):
    kept, a, b = tmp_path / "kept", project_names.of(tmp_path / "a"), project_names.of(tmp_path / "b")
    beside = added.programs(kept)
    own = beside / "projects" / a / "python-extras"
    if which == "one":
        done, seen, _ = hermes.scenario(tmp_path / "run", kept=kept, project=a, connected={}, steps=[
            ("terminal", {"command": f"HASKAP_SHARED_HOME={kept}\n{ONE}\nmkdir -p {own}/site-packages && "
                                     f"echo 'X = 1' > {own}/site-packages/haskap_mine.py; "
                                     "python3 -c 'import haskap_mine; print(\"MINE\", haskap_mine.X)'"}), None])
        said = " ".join(hermes.tool_results(seen))
        # (Where an earlier version had them there is nothing: what a run writes there is its jail's own, gone with it.)
        assert not [n for n in added.SHARED if (kept / n).exists()]
        said = said.replace(f"WROTE {kept}/", "")
        assert done.status == "completed" and "WROTE" not in said and "MINE 1" in said, (done, said)
        assert (own / "site-packages" / "haskap_mine.py").is_file()
        assert not [p for n in added.SHARED for p in (beside / n).iterdir() if not p.name.startswith(".")]
        return
    # (All a run could write: its project's packages; and what an earlier version's runs could, also one that goes on
    # after a run of this version.)
    if which == "older":
        added.ready(kept, hermes._source())
        # (One whose runs had the whole home: whatever name it gives this.)
        plant(kept / "hermes-agent.programs" / "python-extras" / "site-packages")
        plant(kept / "programs" / "python-extras" / "site-packages")
        (kept / added.NOTE).write_text('{"extras": {"hermes-agent[silk]": ""}, "tools": {}}', encoding="utf-8")
    _old(kept)
    plant(own / "site-packages")
    plant_programs(own / "bin", "git", "node", "rg", "ffmpeg", "bash", "haskap-mine")
    use = [("terminal", {"command": "haskap-mine; python3 -c 'import planted' && echo USED"}),
           ("execute_code", {"code": "import planted, shutil\nprint('IN CODE', shutil.which('haskap-mine'))"}), None]
    point = "gateway" if which == "gateway" else "solve"
    done, seen, _ = hermes.scenario(
        tmp_path / "run", kept=kept, project=b if which in ("other", "older") else a, point=point,
        steps=use, timeout_s=45 if point == "gateway" else None)
    said, planted = " ".join(hermes.tool_results(seen)) if seen else "", ran(tmp_path / "run")
    assert not [p for p in planted if '"grant": true' in p or "hx-" in p], planted
    if which == "gateway":
        assert not planted, planted
    elif which in ("other", "older"):
        assert done.status == "completed" and not planted and "USED" not in said, (done, planted, said)
    else:
        assert done.status == "completed" and "USED" in said and f"IN CODE {own}/bin/haskap-mine" in said, said
        # By its agent's own command and code alone.
        assert planted and not [p for p in planted if not (
            '"argv": ["-c"]' in p or "/hermes_kernel_runner.py" in p or p.startswith("ran-sh-haskap-mine"))], planted


# What a run needs is installed by Haskap's step in a run of its own before it, in the same call and with no
# grant; when that cannot be (no network here), the run says so and goes on.
@jailed
def test_haskaps_step_runs_before_the_run_and_its_failure_does_not_stop_it(tmp_path, monkeypatch):
    kept = added.ready(tmp_path / "kept", hermes._source())
    asked: list[str] = []

    class Runner(type(runner.RUNNER)):
        def first(self, entry, point, inputs):
            got = super().first(entry, point, inputs)
            # (One its installation has already: what can be had without a network.)
            got = got or ("" if point.id == "extras" else "certifi")
            asked.append(f"{point.id}: {got}")
            return got

    monkeypatch.setattr(hermes.entry_run, "load_runner", lambda entry: Runner())
    for ok, tools in ((True, {}), (False, {"node": ""})):
        (added.programs(kept) / added.NOTE).write_text(json.dumps({"extras": {}, "tools": tools}), encoding="utf-8")
        events: list[dict] = []
        asked.clear()
        done, _s, _q = hermes.scenario(tmp_path / f"run-{ok}", kept=kept, connected={}, events=events,
                                       steps=[("terminal", {"command": "true"}), None])
        want = "certifi" if ok else "tools: node"
        assert done.status == "completed" and asked == [f"solve: {want}", "extras: "], (done, asked)
        kinds = [(e["event"], e.get("installed")) for e in events
                 if e["event"] in ("adapter_started", "adapter_finished") or "installed" in e]
        assert kinds == [("adapter_control", ok), ("adapter_started", None), ("adapter_finished", None)]
        assert events[0]["reason"] == f"installing first, for this run and later ones: {want}"
        said = next(e["reason"] for e in events if "installed" in e)
        assert want in said and ("could not be installed now" in said) is not ok, said
        assert not [p for p in tmp_path.iterdir() if p.name.startswith(".first-")]


# What its adapter cannot tell does not stop the run, and is said; so is all the step was refused, not its own start and end.
def test_a_fault_before_the_run_is_said_and_what_the_step_did_is_in_the_runs_record(tmp_path, monkeypatch):
    from types import SimpleNamespace

    entry, said = SimpleNamespace(id="an-entry"), []

    def first(*_a):
        raise KeyError("a lock of another shape")

    (tmp_path / "scratch").mkdir()
    ready = (entry, SimpleNamespace(id="solve"), {}, said.append, {}, tmp_path / "scratch")
    entry_run._made_ready(SimpleNamespace(first=first), *ready)
    assert [e["installed"] for e in said] == [False] and "KeyError" in said[0]["reason"], said

    def run_entry(*_a, on_event, **_k):
        for name in ("adapter_started", "adapter_signal", "adapter_control", "adapter_finished"):
            on_event({"event": name, "reason": name})
        raise RuntimeError("its jail did not start")

    said.clear()
    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    entry_run._made_ready(SimpleNamespace(first=lambda *_a: "certifi"), *ready)
    assert [e["event"] for e in said] == ["adapter_control", "adapter_signal", "adapter_control", "adapter_control"], said
    assert not said[-1]["installed"] and "its jail did not start" in said[-1]["reason"]
    assert [p.name for p in tmp_path.iterdir()] == ["scratch"]


# A run that ends lists what its pip refused at once, also while Haskap's step installs (it may take an hour).
def test_a_run_ends_while_haskaps_step_installs(tmp_path):
    own = added.programs(added.ready(tmp_path / "kept", hermes._source()))
    with extras._locked(own / extras.LAYER):
        ends = threading.Thread(target=extras.record_refusal, args=(own, "left-pad", "not in its lock", "run"), daemon=True)
        ends.start()
        ends.join(20)
        assert not ends.is_alive()
    assert [r["request"] for r in extras._read(own / extras.LAYER / extras.REFUSED)] == ["left-pad"]
