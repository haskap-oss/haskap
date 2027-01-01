# tests/machines/test_kept_in_the_guest.py
# Purpose: Checks that what an entry keeps for its project's next run is kept where the run was, in this computer's Linux VM
#   or on a saved machine (harness.machines.vm_session, vm_guest): its adapter there holds it while the run goes on, and
#   puts it in its place once the run is over, however it ended. The guest is a program of Haskap's own on this computer,
#   with a home of its own.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.entries import broker, homes, pack_kept, run
from harness.entries.contract import Outcome
from harness.machines import still_running, vm_session
from harness.runtime import sandbox
from tests.entries import test_remote_entry as remote_world

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the guest is Linux")

# vm_guest with an entry of this test's in the place of a catalog one: each run works in a turn of its project's, and has
# a copy of the notes kept beside them, put back as it ends.
GUEST = r'''
import json, os, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, %(root)r)
from harness import paths
paths.data_dir = lambda: Path(%(home)r)
from adapters._shared import outputs, project_home
from harness.entries import broker, install, run
from harness.entries.contract import LaunchPlan, Outcome
from harness.machines import vm_guest
try:
    from harness.machines import still_running
except ImportError:
    still_running = None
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
        print('{"its": "own", "refused": "x"}', flush=True)
        print("x" * 200000, file=sys.stderr)
        place = project_home.folder(ctx, "turns")
        at, again = project_home.turn(ctx, place, KIND, resume=True, must=False)
        (at / "state").mkdir(exist_ok=True)
        notes = place.parent / "notes"
        HAD[1] = notes
        if ctx.model == "cannot end":
            (notes / "a folder").mkdir(parents=True)
            notes.chmod(0)
        (ctx.scratch / "notes").write_text(notes.read_text() if notes.is_file() else "")
        return LaunchPlan(argv=("x",), env={"TURN": str(at), "AGAIN": str(again)}, chdir=ctx.scratch, rw=(at,))

    def interpret(self, ctx, returncode, found, problems):
        if returncode:
            return Outcome(status="failed", detail=f"It exited with {returncode}.")
        project_home.completed(ctx)
        return Outcome(status="completed", detail="It is done. Its notes are kept.")

    def ended(self, ctx):
        notes, beat = ctx.scratch / "notes", ctx.scratch / "beat"
        if beat.exists():
            before = beat.stat().st_size
            time.sleep(0.3)
            Path(%(home)r, "at work").write_text(str(beat.stat().st_size != before))
        HAD.pop(1).write_text("" if notes.is_symlink() or not notes.exists() else notes.read_text())
        project_home.ended(ctx)

    def passed_on(self, ctx):
        return "It left something for your other projects."


class Plain:
    def prepare(self, ctx):
        return LaunchPlan(argv=("x",), env={}, chdir=ctx.scratch)


# A broker whose run has one program in a sandbox, which goes on a while once it is asked to end.
class Broker:
    def __init__(self, path, *, private_tmp, writable, **_more):
        self.at = str(writable[2])

    def start(self):
        self.p = subprocess.Popen([*%(bwrap)r, "--unshare-pid", "--die-with-parent", "--ro-bind", "/", "/", "--proc", "/proc",
                                   "--bind", self.at, self.at, "--chdir", self.at, "/bin/sh", "-c",
                                   "while :; do echo x >>beat; sleep 0.01; [ -e stop ] && sleep 0.5 && "
                                   "echo last words >notes && exit; done"])
        return self

    def stop(self):
        time.sleep(0.5)
        Path(self.at, "stop").touch()
        self.p.wait()


broker.Broker = Broker


def context(data):
    keeps = data["entry"] != "plain"
    entry = SimpleNamespace(id=data["entry"], custom=False, manifest=SimpleNamespace(
        name="Test", pack=None, sandbox=SimpleNamespace(home=keeps)))
    return SimpleNamespace(entry=entry, pack="", project=data["project"], scratch=Path(data["scratch"]), model=data["model"],
                           outputs_dir=Path(data["outputs_dir"]), install_dir=Path("/x"))


vm_guest.context_from = context
if still_running:
    still_running.WAIT = float(os.environ.get("TEST_WAIT") or still_running.WAIT)
run.load_runner = lambda entry: Plain() if entry.id == "plain" else Runner()
sys.exit(vm_guest.main(sys.argv[3:]))
'''


@pytest.fixture
def made(tmp_path):
    (tmp_path / "home").mkdir()
    guest = tmp_path / "guest.py"
    guest.write_text(GUEST % {
        "root": str(Path(run.__file__).parents[2]), "home": str(tmp_path / "home"), "bwrap": [shutil.which("bwrap") or "bwrap"]}, encoding="utf-8")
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


# However Haskap goes away in the middle of a run, nothing of what the run left is looked at while its program is at work.
@pytest.mark.skipif(not sandbox.available()[0], reason="no sandbox can start here")
@pytest.mark.parametrize("how", ["an error here", "the connection breaks", "its broker is killed", "its broker hangs"])
def test_what_a_run_left_is_kept_once_its_program_has_ended(made, how, monkeypatch):
    monkeypatch.setenv("TEST_WAIT", "1" if how == "its broker hangs" else "60")
    one, ctx = made.session("one")
    one.prepare(ctx)
    tmp = made.tmp / "t"
    tmp.mkdir()
    one.broker({}, tmp)
    keeps, ssh = made.started
    until = time.monotonic() + 20
    while not (ctx.scratch / "beat").exists():
        assert time.monotonic() < until and ssh.poll() is None
        time.sleep(0.05)
    if how == "an error here":
        one._made, one.places = [], []
        one.close()
    else:
        if how == "its broker is killed":
            ssh.kill()
        elif how == "its broker hangs":
            ssh.send_signal(signal.SIGSTOP)
        keeps.stdin.close()
        ssh.stdin.close()
        assert keeps.wait(60) == 0
        ssh.send_signal(signal.SIGCONT)
        ssh.wait(60)
    assert (made.tmp / "home" / "at work").read_text() == "False"
    kept = next((made.tmp / "home").rglob("notes")).read_text()
    assert kept == ("last words\n" if how in ("an error here", "the connection breaks") else "")


# No broker of a run that is over starts any more.
def test_a_broker_that_comes_too_late_does_not_start(made):
    one, ctx = made.session("one")
    one.prepare(ctx)
    tmp = made.tmp / "t"
    tmp.mkdir()
    lock = made.tmp / "lock"
    with still_running.held(lock):
        one._own = lambda: str(made.tmp)
        with pytest.raises(vm_session.VmRefused, match="did not start"):
            one.broker({}, tmp)
    assert not (ctx.scratch / "beat").exists()


# What an adapter could not keep is said.
def test_what_could_not_be_kept_is_said(made):
    one, ctx = made.session("one", model="cannot end")
    one.prepare(ctx)
    got = one.over(0)
    assert got["status"] == "completed" and got["problem"].startswith("what this run left for the next one may not be kept: ")
    next((made.tmp / "home").rglob("notes")).chmod(0o700)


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
# run made of it comes back, its adapter looks at it here before and after, and what was said there is in the outcome. So
# does a count that holds over all computers, which is not known from when the run starts there until it came back. What
# cannot be read, or is never heard of, changes nothing here, ends no run, and is said.
@pytest.mark.parametrize("how", ["heard", "nested", "unreadable there", "lost"])
def test_what_haskap_reads_of_what_a_pack_keeps_goes_there_and_back(tmp_path, monkeypatch, how):
    nested = json.loads("[" * 3000 + "]" * 3000)
    looked, counted = [], []

    def look(mine, *_a):
        looked.append(json.loads((mine / ".cache/kp/table.json").read_text()))
        return [f"Looked {len(looked)}."]

    monkeypatch.setattr(pack_kept, "_all_rules", lambda _root: (SimpleNamespace(
        BY_PROJECT=(".cache/kp",), HERE=(".cache/kp/table.json",), first=lambda _home, _making: None,
        __name__="adapters.key_pack_adapter.kept_by_project", before=look, after=look,
        counted=lambda _home, machine: counted.append(("sent to", machine)) or 5,
        starts=lambda _home, machine: counted.append(("starts on", machine)),
        count_of=lambda _home, machine, said: counted.append((said, machine))),))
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
    shutil.rmtree(homes.home("key-pack"), ignore_errors=True)       # (another test's)
    table.parent.mkdir(parents=True)
    table.write_text('{"old": 1, "gone": 1}')
    given = []

    # (The guest is this computer.)
    class Guest:
        backend, where = None, "my-machine"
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
            if how == "lost":
                return {"problem": "the connection was lost"}
            said = {"kept": ["Said as it ended there."], "here": {"/counts": {"key_pack_adapter": 7}, ".cache/kp/table.json": {
                "heard": {"old": 1, "new": 1}, "nested": {"old": nested}}.get(how)}}
            # (As the session gives it.)
            monkeypatch.setattr(vm_session, "_mapping", lambda _b=None: SimpleNamespace(host_path=str))
            one = vm_session.Session.__new__(vm_session.Session)
            one._keeps, one.backend, one._let_go, one._told = 1, None, lambda: None, lambda *_a: said
            return one.over(0)

    try:
        outcome = run.run_entry(
            "key-pack", "use", proxy_state=w["state"], proxy_port=w["port"], provider="openai", workspace=w["run"] / "ws",
            outputs_dir=w["run"] / "out", scratch=w["run"] / "scratch", inputs={"task": w["task"]}, connection="api_key",
            model="gpt-x", checker=remote_world._Checker(), broker_path=str(w["ptmp"] / broker.SOCKET_NAME), tmp=w["ptmp"],
            base=w["co"], project="app-1", _vm=Guest())
    finally:
        close()
    assert outcome.status == "completed", outcome
    assert given == [("app-1", {".cache/kp/table.json": {"old": 1, "gone": 1}, "/counts": {"key_pack_adapter": 5}})]
    assert counted == [("sent to", "my-machine"), ("starts on", "my-machine"), *([] if how == "lost" else [(7, "my-machine")])]
    assert looked == [{"old": 1, "gone": 1}, {"old": 1, "new": 1, "meanwhile": 1} if how == "heard" else {
        "old": 1, "gone": 1, "meanwhile": 1}]
    for said in ("Looked 1.", "Said as it was made ready there.", "Looked 2.", *(
            ["Said as it ended there."] if how != "lost" else ["was not heard of"]), *(
            ["table.json, which Key pack keeps, cannot be read"] if how in ("nested", "unreadable there") else [])):
        assert said in outcome.detail
    assert ("cannot be read" in outcome.detail, "not heard of" in outcome.detail) == (
        how in ("nested", "unreadable there"), how == "lost")


# What a run there left so deep in itself that whoever reads it would stop is said to be unreadable, and is not what the
# next run there begins with.
def test_a_file_nested_too_deep_is_left_in_the_guest(monkeypatch, tmp_path):
    from tests.support import agent_runs

    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    e = SimpleNamespace(id="kp", custom=False, manifest=SimpleNamespace(
        name="Key pack", pack=SimpleNamespace(keeps=(".cache/kp",)), sandbox=SimpleNamespace(), accounts=()))
    rel = ".cache/kp/table.json"
    monkeypatch.setattr(pack_kept, "_all_rules", lambda _root: (SimpleNamespace(
        BY_PROJECT=(".cache/kp",), HERE=(rel,), first=lambda _home, _making: None),))
    pack_kept.given_there(e, "p", {rel: {"a": 1}})
    at = pack_kept.folder(e, "p") / rel
    assert json.loads(at.read_text()) == {"a": 1}
    at.write_text('{"a": ' + "[" * 3000 + "]" * 3000 + "}")
    assert pack_kept.there(e, "p") == {} and pack_kept.back_there(e, "p") == {rel: None}
    pack_kept.given_there(e, "p", {rel: {"a": 1, "b": 2}})
    assert json.loads(at.read_text()) == {"a": 1, "b": 2}

