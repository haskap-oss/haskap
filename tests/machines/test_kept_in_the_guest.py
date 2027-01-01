# tests/machines/test_kept_in_the_guest.py
# Purpose: Checks that what an entry keeps for its project's next run is kept where the run was, in this computer's Linux VM
#   or on a saved machine (harness.machines.vm_session, vm_guest): its adapter there holds it while the run goes on, and
#   puts it in its place once the run is over, however it ended. The guest is a program of Haskap's own on this computer,
#   with a home of its own.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.entries import broker, homes, pack_kept, run
from harness.entries.contract import Outcome
from harness.machines import vm_session
from tests.entries import test_remote_entry as remote_world

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the guest is Linux")

# vm_guest with an entry of this test's in the place of a catalog one: each run works in a turn of its project's, and has
# a copy of the notes kept beside them, put back as it ends.
GUEST = r'''
import json, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, %(root)r)
from harness import paths
paths.data_dir = lambda: Path(%(home)r)
from adapters._shared import outputs, project_home
from harness.entries import install, run
from harness.entries.contract import LaunchPlan, Outcome
from harness.machines import vm_guest
install.install_at_need = lambda: None
outputs.collect = lambda ctx: ((), ())
KIND = project_home.Kind("state", lambda at: None, lambda at: project_home.Work(
    {p.name: p.stat().st_size for p in (at / "state").glob("*")}))
HAD = {}


class Runner:
    def prepare(self, ctx):
        if ctx.model == "refused":
            raise ValueError("it cannot run this")
        print("what an adapter prints", flush=True)
        print("x" * 200000, file=sys.stderr)
        place = project_home.folder(ctx, "turns")
        at, again = project_home.turn(ctx, place, KIND, resume=True, must=False)
        (at / "state").mkdir(exist_ok=True)
        notes = place.parent / "notes"
        HAD[1] = notes
        (ctx.scratch / "notes").write_text(notes.read_text() if notes.exists() else "")
        return LaunchPlan(argv=("x",), env={"TURN": str(at), "AGAIN": str(again)}, chdir=ctx.scratch, rw=(at,))

    def interpret(self, ctx, returncode, found, problems):
        if returncode:
            return Outcome(status="failed", detail=f"It exited with {returncode}.")
        project_home.completed(ctx)
        return Outcome(status="completed", detail="It is done. Its notes are kept.")

    def ended(self, ctx):
        notes = ctx.scratch / "notes"
        HAD.pop(1).write_text("" if notes.is_symlink() or not notes.exists() else notes.read_text())
        project_home.ended(ctx)

    def passed_on(self, ctx):
        return "It left something for your other projects."


class Plain:
    def prepare(self, ctx):
        return LaunchPlan(argv=("x",), env={}, chdir=ctx.scratch)


def context(data):
    keeps = data["entry"] != "plain"
    entry = SimpleNamespace(id=data["entry"], custom=False, manifest=SimpleNamespace(
        name="Test", pack=None, sandbox=SimpleNamespace(home=keeps)))
    return SimpleNamespace(entry=entry, pack="", project=data["project"], scratch=Path(data["scratch"]), model=data["model"],
                           outputs_dir=Path(data["outputs_dir"]), install_dir=Path("/x"))


vm_guest.context_from = context
run.load_runner = lambda entry: Plain() if entry.id == "plain" else Runner()
sys.exit(vm_guest.main(sys.argv[3:]))
'''


@pytest.fixture
def made(tmp_path):
    (tmp_path / "home").mkdir()
    guest = tmp_path / "guest.py"
    guest.write_text(GUEST % {"root": str(Path(run.__file__).parents[2]), "home": str(tmp_path / "home")}, encoding="utf-8")
    sessions, started = [], []

    def command(cmd: str) -> list[str]:
        return ["/bin/sh", "-c", f"exec {cmd}"]

    def popen(argv):
        started.append(subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        return started[-1]

    def run_there(cmd, *, stdin=None, stdout=None, timeout=0):
        return subprocess.run(command(cmd), input=stdin, capture_output=True, timeout=60, check=False)

    # Returns: (the session of run ``name``, its context).
    def session(name: str, entry: str = "agent", model: str = "m"):
        s = vm_session.Session(transport=SimpleNamespace(run=run_there), popen=popen,
                               guest=f"{shlex.quote(sys.executable)} {shlex.quote(str(guest))}",
                               backend=SimpleNamespace(name=lambda: "the test's VM", ssh_argv=lambda cmd, **_k: command(cmd)))
        s.push = s.pull = lambda _paths: None
        for folder in ("out", "scratch"):
            (tmp_path / name / folder).mkdir(parents=True)
        sessions.append(s)
        return s, SimpleNamespace(
            entry=SimpleNamespace(id=entry, manifest=SimpleNamespace(agents=())), entry_point=SimpleNamespace(id="run"),
            workspace=tmp_path / name, outputs_dir=tmp_path / name / "out", scratch=tmp_path / name / "scratch", inputs={},
            connection="api_key", model=model, proxy_port=1, proxy_token="", risk_socket="", skills=(), pack="", more=(),
            search_token="", search_refusal="", asks=False, request_limit="", capabilities=None, project="project-1")

    yield SimpleNamespace(session=session, started=started, tmp=tmp_path)
    for s in sessions:
        s._made, s.places = [], []
        s.close()
    assert all(p.poll() is not None for p in started)


# Two runs at once on a project have a folder each; a later one goes on in the one that was done last.
def test_a_runs_folder_is_its_own_until_it_is_over(made):
    one, ctx = made.session("one")
    first = one.prepare(ctx).env["TURN"]
    (Path(first) / "state" / "work").write_text("done")
    two, other = made.session("two")
    assert two.prepare(other).env["TURN"] != first
    two.places = []
    two.close()
    assert one.over(0)["status"] == "completed"
    one.places = []
    one.close()
    three, more = made.session("three")
    plan = three.prepare(more)
    assert (plan.env["TURN"], plan.env["AGAIN"]) == (first, "True")


# What its adapter takes from the run's own folder as the run ends is there for the next one, however it ended.
@pytest.mark.parametrize("how", ["completed", "failed", "stopped", "never told"])
def test_what_a_run_did_is_there_for_the_next(made, how):
    one, ctx = made.session("one")
    one.prepare(ctx)
    (ctx.scratch / "notes").write_text("what it did")
    if how != "never told":
        said = one.over({"completed": 0, "failed": 3, "stopped": None}[how])
        assert said.get("status") == {"completed": "completed", "failed": "failed", "stopped": None}[how]
        assert said["passed_on"] == "It left something for your other projects."
    one.places = []
    one.close()
    two, other = made.session("two")
    two.prepare(other)
    assert (other.scratch / "notes").read_text() == "what it did"


# A link its program left there leads its adapter nowhere.
def test_no_link_of_the_runs_is_followed_there(made):
    (made.tmp / "private").write_text("another project's")
    one, ctx = made.session("one")
    one.prepare(ctx)
    (ctx.scratch / "notes").unlink()
    (ctx.scratch / "notes").symlink_to(made.tmp / "private")
    one.over(0)
    assert not list(made.tmp.rglob("*.links.json"))
    assert not any("another project's" in p.read_text() for p in (made.tmp / "home").rglob("notes"))


def test_an_entry_that_keeps_nothing_waits_for_nothing(made):
    one, ctx = made.session("one", "plain")
    assert one.prepare(ctx).argv == ("x",)
    assert [p.poll() for p in made.started] == [0] and one.over(0) == {}


def test_a_refusal_is_said_and_one_that_went_away_too(made):
    one, ctx = made.session("one", model="refused")
    with pytest.raises(ValueError, match="it cannot run this"):
        one.prepare(ctx)
    two, other = made.session("two")
    two.prepare(other)
    made.started[-1].kill()
    assert "may not be kept" in two.over(0)["problem"]


def test_its_outcome_says_what_is_kept_there():
    here = Outcome(status="completed", detail="It is done.")
    assert run._as_there(here, {"status": "completed", "detail": "It is done. Kept as 7."}).detail == "It is done. Kept as 7."
    assert run._as_there(here, {"status": "failed", "detail": "It is done. Not."}) == here
    assert run._as_there(here, {"status": "completed", "detail": "Something else"}) == here
    assert run._as_there(here, {}) == here
    assert run._as_there(here, {"problem": "why"}).problems == ("why",)


# A skill pack's run there: of what its scripts keep, the file that Haskap itself reads goes there as it is here, what the
# run made of it comes back, its adapter looks at it here before and after, and what was said there is in the outcome.
def test_what_haskap_reads_of_what_a_pack_keeps_goes_there_and_back(tmp_path, monkeypatch):
    looked = []

    def look(mine, *_a):
        looked.append(json.loads((mine / ".cache/kp/table.json").read_text()))
        return [f"Looked {len(looked)}."]

    monkeypatch.setattr(pack_kept, "_all_rules", lambda _root: (SimpleNamespace(
        BY_PROJECT=(".cache/kp",), HERE=(".cache/kp/table.json",), first=lambda _home, _making: None,
        before=look, after=look),))
    monkeypatch.setattr(remote_world, "KEY_CHECK",
                        "import os, pathlib\npathlib.Path(os.environ['OUT'], 'report.md').write_text('done')\n")
    w, close = remote_world._world(tmp_path, monkeypatch, stand_in=False)
    remote_world._add_key_pack(w)
    at = w["co"] / "adapters/key_pack_adapter/manifest.yaml"
    m = yaml.safe_load(at.read_text())
    del m["pack"]["accounts_env"], m["accounts"]
    m["pack"]["keeps"], m["sandbox"] = [".cache/kp"], {"home": True}
    at.write_text(yaml.safe_dump(m))
    table = homes.home("key-pack") / "by-project/app-1/.cache/kp/table.json"
    table.parent.mkdir(parents=True)
    table.write_text('{"old": 1, "gone": 1}')
    given = []

    # (The guest is this computer.)
    class Guest:
        backend = None
        there = staticmethod(str)

        def pack_installed(self, _pack, _said=None):
            pass

        def optional(self, _pack, _name=""):
            return frozenset(), ""

        def pack(self, _pack, _point, *, here, kept, project, **_more):
            given.append((project, here))
            kept.append("Said as it was made ready there.")
            return "", None

        def installed(self, _entry, _said):
            return w["inst"]

        def prepare(self, ctx, extra=(), kept=None):
            return run.load_runner(ctx.entry).prepare(ctx)

        def broker(self, _request, tmp):
            return str(tmp / broker.SOCKET_NAME)

        def finish(self):
            table.write_text('{"old": 1, "gone": 1, "meanwhile": 1}')
            return ""

        def over(self, _returncode):
            return {"kept": ["Said as it ended there."], "here": {".cache/kp/table.json": {"old": 1, "new": 1}}}

    try:
        outcome = run.run_entry(
            "key-pack", "use", proxy_state=w["state"], proxy_port=w["port"], provider="openai", workspace=w["run"] / "ws",
            outputs_dir=w["run"] / "out", scratch=w["run"] / "scratch", inputs={"task": w["task"]}, connection="api_key",
            model="gpt-x", checker=remote_world._Checker(), broker_path=str(w["ptmp"] / broker.SOCKET_NAME), tmp=w["ptmp"],
            base=w["co"], project="app-1", _vm=Guest())
    finally:
        close()
    assert outcome.status == "completed", outcome
    assert given == [("app-1", {".cache/kp/table.json": {"old": 1, "gone": 1}})]
    assert looked == [{"old": 1, "gone": 1}, {"old": 1, "new": 1, "meanwhile": 1}]
    for said in ("Looked 1.", "Said as it was made ready there.", "Said as it ended there.", "Looked 2."):
        assert said in outcome.detail
