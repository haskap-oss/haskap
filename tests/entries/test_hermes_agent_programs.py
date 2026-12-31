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
from pathlib import Path

import pytest

from adapters.hermes_agent_adapter import added, extras, runner
from harness.entries import project_names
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


# What an earlier version left: a home every run could write.
def _old(kept: Path) -> None:
    plant(extras.site_dir(kept))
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
    added.ready(kept)
    for name in added.SHARED:
        assert list((kept / name).iterdir()) == []
        assert any((kept / added.ASIDE / name).iterdir())
    src, base = hermes._source(), tmp_path / "base"
    # What its lock files pin, and only that, is asked for again: by name.
    assert added.due(kept, src, base) == (["hermes-agent[silk]", "hermes-agent[wecom]"], ["node"])
    assert added.waiting(kept) == ["silk", "wecom"]
    # At most once a day; then again, until it is there.
    assert added.due(kept, src, base) == ([], [])
    note = json.loads((kept / added.NOTE).read_text(encoding="utf-8"))
    (kept / added.NOTE).write_text(json.dumps({**note, "extras": dict.fromkeys(note["extras"], "2026-01-01")}),
                                   encoding="utf-8")
    lock = extras.load_lock(src / "uv.lock")
    for p in extras.resolve(lock, ["hermes-agent[silk]"], extras._environment())[0]:
        (extras.site_dir(kept) / f"{p['name'].replace('-', '_')}-{p['version']}.dist-info").mkdir(parents=True)
    assert added.due(kept, src, base) == (["hermes-agent[wecom]"], [])
    # The person sees what was put aside, and can have it deleted; it is put aside once.
    from adapters.hermes_agent_adapter import kept as shown

    row = next(r for r in shown.items(kept) if r["id"] == "other:set-aside")
    assert row["name"] == "Programs of an earlier version" and "python-extras" in shown.text(kept, row["id"])
    shown.forget(kept, row["id"])
    added.ready(kept)
    assert not (kept / added.ASIDE).exists() and any(extras.site_dir(kept).iterdir())


def test_only_its_extras_entry_point_writes_the_programs_its_processes_run(tmp_path, monkeypatch):
    kept = tmp_path / "kept"
    shared = {kept / n for n in added.SHARED}
    own = kept / "projects" / ("one-" + "a" * 20) / "python-extras"
    for point in ("", "gateway", "cron", "terminal", "acp", "dashboard", "webapp"):
        ctx, plan = _plan(tmp_path / (point or "solve"), kept, monkeypatch, point)
        assert shared <= set(plan.ro) and not [
            w for w in plan.rw if w in shared or w in (kept, kept / "projects", own.parent)
            or any(w in s.parents or s in w.parents for s in shared)], point
        # Its project's packages: its runs', named to none of its own processes.
        assert own in plan.rw
        for name in ("PATH", "PYTHONPATH", "HERMES_RUNTIME_DIR", "ZIG_GLOBAL_CACHE_DIR"):
            assert str(kept / "projects") not in plan.env[name], (point, name)
        assert str(own) in (ctx.scratch / runner.CONFINED_SHELL_DIR / "bash").read_text(
            encoding="utf-8", errors="replace") or sys.platform == "win32"
    ctx, plan = _plan(tmp_path / "extras", kept, monkeypatch, "extras", task="hermes-agent[silk]\n")
    assert shared <= set(plan.rw) and own not in plan.rw and kept / "skills" not in plan.rw
    assert plan.chdir == ctx.scratch and str(kept / "projects") not in json.dumps(plan.env)
    assert plan.env["HERMES_RUNTIME_DIR"] == str(kept / "packages")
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
    assert [s[-1] for s in steps[:2]] == ["hermes-agent[silk]", "aiohttp-socks"]
    assert steps[2][1:] == [str(ctx.entry.source_dir / "hermes"), "pm", "install", "node"]
    assert steps[3][2:5] == ["build", "--products", "web,tui"]
    assert steps[3][steps[3].index("--cache") + 1] == str(runner.frontends(ctx.entry, kept))
    # One after the other, also after one that failed, which its status says.
    plan = tmp_path / "steps.json"
    plan.write_text(json.dumps([[sys.executable, "-c", "raise SystemExit(3)"],
                                [sys.executable, "-c", f"open({str(tmp_path / 'done')!r}, 'w')"]]), encoding="utf-8")
    assert extras.steps_main(str(plan)) == 3 and (tmp_path / "done").exists()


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
    added.note(kept, scratch, scratch / "hermes-home", scratch / "tools")
    assert first("solve", "Do it.\n") == "hermes-agent[wecom]\ntools: uv"
    assert first("solve", "Do it.\n") == ""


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
    plant_programs(kept / "packages" / "uv-1", "uv")
    (kept / "packages" / "facts.json").write_text('{"packages": {}}', encoding="utf-8")
    _ctx, _plan2 = _plan(tmp_path / "r", kept, monkeypatch, "dashboard")
    assert sorted(p.name for p in (s / runner.STORE).iterdir()) == ["facts.json", "uv-1"]
    assert not (s / "frontends").exists() and not (s / "hermes-home" / "installs").exists()
    # And it keeps none when it ends, nor is anything taken away through a link.
    runner.RUNNER.ended(ctx)
    assert not [r for r in runner.OF_THE_RUN if os.path.lexists(s / r)]
    assert (kept / "packages" / "uv-1" / "uv").is_file() and (kept / "skills" / "mine").is_dir()


ONE = r'''
for d in "$HASKAP_SHARED_HOME/python-extras/site-packages/dotenv" "$HASKAP_SHARED_HOME/python-extras/hermes/installs/k" \
         "$HASKAP_SHARED_HOME/packages/x" "$HASKAP_SHARED_HOME/frontends/x"; do
  mkdir -p "$d" && echo "WROTE $d"
done
'''


# Run one of project A tries to plant in all that later runs run; its run two, a run of project B and its
# gateway start nothing of it. What it put in its project's packages, its later commands and code can use.
@jailed
@pytest.mark.parametrize("which", ["one", "again", "other", "gateway"])
def test_what_a_run_plants_runs_in_no_later_runs_own_processes(which, tmp_path):
    kept, a, b = tmp_path / "kept", project_names.of(tmp_path / "a"), project_names.of(tmp_path / "b")
    own = kept / "projects" / a / "python-extras"
    if which == "one":
        done, seen, _ = hermes.scenario(tmp_path / "run", kept=kept, project=a, connected={}, steps=[
            ("terminal", {"command": f"HASKAP_SHARED_HOME={kept}\n{ONE}\nmkdir -p {own}/site-packages && "
                                     f"echo 'X = 1' > {own}/site-packages/haskap_mine.py; "
                                     "python3 -c 'import haskap_mine; print(\"MINE\", haskap_mine.X)'"}), None])
        said = " ".join(hermes.tool_results(seen))
        assert done.status == "completed" and "WROTE" not in said and "MINE 1" in said, (done, said)
        assert (own / "site-packages" / "haskap_mine.py").is_file()
        assert not [p for n in added.SHARED for p in (kept / n).iterdir() if not p.name.startswith(".")]
        return
    # (All a run could write: its project's packages; and what an earlier version's runs could.)
    _old(kept)
    plant(own / "site-packages")
    plant_programs(own / "bin", "git", "node", "rg", "ffmpeg", "bash", "haskap-mine")
    use = [("terminal", {"command": "haskap-mine; python3 -c 'import planted' && echo USED"}),
           ("execute_code", {"code": "import planted, shutil\nprint('IN CODE', shutil.which('haskap-mine'))"}), None]
    point = "gateway" if which == "gateway" else "solve"
    done, seen, _ = hermes.scenario(
        tmp_path / "run", kept=kept, project=b if which == "other" else a, point=point,
        steps=use, timeout_s=45 if point == "gateway" else None)
    said, planted = " ".join(hermes.tool_results(seen)) if seen else "", ran(tmp_path / "run")
    assert not [p for p in planted if '"grant": true' in p or "hx-" in p], planted
    if which == "gateway":
        assert not planted, planted
    elif which == "other":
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
    kept = added.ready(tmp_path / "kept")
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
        (kept / added.NOTE).write_text(json.dumps({"extras": {}, "tools": tools}), encoding="utf-8")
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
