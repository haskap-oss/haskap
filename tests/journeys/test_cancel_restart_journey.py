# tests/journeys/test_cancel_restart_journey.py
# Purpose: Cancellation while an agent's command runs, and a crash and restart of the UI with
#   custom agents, custom workflows and runs kept and a crashed run recovered from its page.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real: the UI server as a process of its own (tests/support/ui_restart.py UIProcess, with its run
# keeper), the sandboxed `harness run` children it starts (the egress proxy, the confined terminals
# of the builder and the reviewers), the process trees the agents' commands start, the signals,
# the records, Chrome and its clicks. Stand-ins: the model answers only (tests/support/
# journey_world.py: the Anthropic, OpenAI and Kimi Platform stand-ins, scripted by role and by
# what each request carries) and the GitHub stand-in.
# What the existing restart and reaping journeys do not show, shown here: Stop pressed in Chrome
# while a builder's command, and then a reviewer's read-only command, runs in its confined
# terminal ends the whole tree that command started (a child, and a grandchild that left its
# session and ignores SIGTERM), and nothing more is asked of any model; custom agents and custom
# workflows made in Chrome are listed and open unchanged after the UI process is killed and
# started again, with a finished and a working run keeping their state; a run that ended while
# its UI was gone (the machine went down with it) is shown truthfully, and its page continues
# it without its finished work done again.

from __future__ import annotations

import base64
import contextlib
import json
import os
import signal
import threading
import time
from pathlib import Path

import pytest

from harness.runtime import confine, run_control, sandbox
from tests.support import procs, signin, testroot
from tests.support import ui_restart as ur
from tests.support.browser import CHROME, Page
from tests.support.journey_world import JourneyWorld, Scripted, Seen, say
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("cancel-restart")
# Longer than any stop these journeys wait for: a run that ends sooner ended by itself.
GRACE = 120.0
REVIEWERS = ("security_reviewer", "architecture_reviewer")

# The program an agent's command runs (Python, passed base64 so no shell quoting touches it):
# "parent" starts "child" and stays in the foreground; "child" double-forks a "grandchild" that
# calls setsid (its parent gone, it is in no session of the run's) and ignores SIGTERM. Each is
# found by the marker and its tag on its command line.
TREE = """
import os, signal, subprocess, sys, time
boot = sys.orig_argv[sys.orig_argv.index("-c") + 1]
mark, tag = sys.argv[1], sys.argv[2]
me = lambda t: [sys.executable, "-c", boot, mark, t]
if tag == "parent":
    subprocess.Popen(me("child"))
    print("the tree is up", flush=True)
    time.sleep(900)
elif tag == "child":
    if os.fork() == 0:
        os.setsid()
        if os.fork() == 0:
            os.execv(sys.executable, me("grandchild"))
        os._exit(0)
    os.wait()
    time.sleep(900)
else:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(900)
"""


# The terminal command that starts TREE marked with `mark` (a foreground command: the terminal
# waits on it until its time limit).
def _tree_command(mark: str) -> str:
    b64 = base64.b64encode(TREE.encode()).decode()
    return f"python3 -c \"import base64; exec(base64.b64decode('{b64}'))\" {mark} parent"


# Every live process whose command line carries `mark`, by its tag: {tag: (pid, start time,
#   session id)}. Read from /proc only.
def _marked(mark: str) -> dict[str, tuple[int, str, int]]:
    out = {}
    for pid, argv in procs.commands().items():
        if mark not in argv or argv.index(mark) + 1 >= len(argv):
            continue
        st = run_control.proc_stat(pid) or {}
        if st.get("state") in (None, "Z", "X"):
            continue
        try:
            sid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[3])
        except (OSError, ValueError, IndexError):
            continue
        out[argv[argv.index(mark) + 1]] = (pid, str(st.get("start")), sid)
    return out


# The processes of `found` ({tag: (pid, start, sid)}) that still run as themselves (the same pid
# with the same start time, a zombie included: it was not reaped).
def _left(found: dict) -> list[str]:
    return [tag for tag, (pid, start, _) in found.items()
            if str((run_control.proc_stat(pid) or {}).get("start")) == start]


# Every process whose command line names `run_id` (the run's sandbox, its supervisor, its keeper).
def _naming(run_id: str) -> list[str]:
    return [" ".join(a)[:160] for p, a in procs.commands().items()
            if p != os.getpid() and any(run_id in x for x in a)]


# Records when each model request reached a stand-in (a Scripted.custom hook that answers nothing).
class Arrivals:
    # Puts itself first among the script's hooks.
    def __init__(self, script: Scripted) -> None:
        self.at: list[tuple[float, str]] = []
        script.custom.insert(0, self)

    # Notes the request's time and role; answers nothing.
    def __call__(self, s: Seen):
        self.at.append((time.time(), s.role.value if s.role else ""))

    # The requests that arrived after `t`.
    def after(self, t: float) -> list[tuple[float, str]]:
        return [a for a in self.at if a[0] > t]


# A journey's world: JourneyWorld on the API stand-ins (its in-process UI lets go of control) and
# a UI process of its own on a free port, all ended by close().
class World:
    # Starts the stand-ins and the UI process, with the keys of the three API routes saved.
    def __init__(self, root: Path, script: Scripted) -> None:
        self.root, self.uis, self.runs, self.pages = Path(root), [], [], []
        self.w = JourneyWorld(self.root / "w", script=script, kimi=True)
        try:
            self.w.connect("openai", "anthropic", "kimi")
            self.w.state.stop_control()
            self.runs_root = Path(self.w.state.runs_root)
            self.port = testroot.free_port()
            self.ui = self.start_ui("a")
        except BaseException:
            self.close()
            raise

    # Starts a UI process named `name` on the world's port.
    # Returns: the started UIProcess.
    def start_ui(self, name: str) -> ur.UIProcess:
        st = self.w.state
        u = ur.UIProcess(config=Path(st.config_path), tickets=Path(st.tickets_root), port=self.port,
                         session=self.w.ui["session"], wrapper=str(self.w.wrapper), grace=GRACE,
                         scan=0.5, log=self.root / f"ui-{name}.log", github_git=st.github_git)
        self.uis.append(u)
        return u.start()

    # A Chrome page signed in to the UI process, at `path`.
    def page(self, path: str = "/") -> Page:
        p = Page(self.root / f"chrome-{len(self.pages)}", width=1280, height=900)
        self.pages.append(p)
        signin.open_signed_in(p, self.ui.base, path, session=self.w.ui["session"])
        return p

    # The run's live view, from the UI process.
    def live(self, run_id: str) -> dict:
        code, body = self.ui.get(f"/api/run/{run_id}/live")
        assert code == 200, (code, body)
        return body

    # Starts `definition` on `ticket` through the UI process (POST /api/run), using the base as it
    # is when the page asks about it.
    # Returns: the run id.
    def start(self, definition: dict, ticket: str, request_id: str) -> str:
        body = {"ticket_path": ticket, "mode": definition["mode"], "workflow": definition,
                "request_id": request_id}
        code, out = self.ui.post("/api/run", body)
        if out.get("kind") == "base_unchecked":
            code, out = self.ui.post("/api/run", {**body, "unchecked_base": out["base"]["sha"]})
        assert code == 200 and "run_id" in out, out
        self.runs.append(out["run_id"])
        return out["run_id"]

    # Waits until the run is no longer running and its control record says how it ended.
    # Returns: the live view.
    def wait_ended(self, run_id: str, timeout: float = 600) -> dict:
        return ur.wait_for(lambda: (x := self.live(run_id)) and not x["running"]
                           and x["control"].get("state") not in ("running", "stopping") and x,
                           timeout, every=0.5, what=f"{run_id} to end")

    # Ends whatever is left of the runs it started, the pages, the UI processes and the world.
    def close(self) -> None:
        for p in self.pages:
            with contextlib.suppress(Exception):
                p.close()
        for u in self.uis:
            with contextlib.suppress(Exception):
                u.close()
        for run_id in self.runs:
            with contextlib.suppress(Exception):
                _end_run(self.runs_root, run_id)
        self.w.close()


# Ends the run's tree when its verified identity still runs, and every process with its token.
def _end_run(runs_root: Path, run_id: str) -> None:
    ident = ur.identity_of(runs_root, run_id)
    if ident is not None and run_control.alive(ident):
        run_control.end_tree(ident, deadline=time.time() + 2)
    if ident is not None and ident.token:
        for pid in ur.carriers(ident.token):
            with contextlib.suppress(Exception):
                os.kill(pid, signal.SIGKILL)


# Writes a ready conversation for a copy of the world's task under `ticket` (its own file and id).
# Returns: the session id.
def _task(w: JourneyWorld, ticket: str, tid: str, objective: str) -> str:
    from harness.decide import spec_session
    from tests.support.journey_world import TICKET

    tickets = Path(w.state.tickets_root)
    (tickets / ticket).write_text(TICKET.replace("T-1", tid))
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective=objective,
                             status="ready")
    s.ticket_path = str(tickets / ticket)
    spec_session.save(s, tickets)
    return s.session_id


# Takes a desktop and a phone screenshot named j15-<name> when HASKAP_TEST_SHOTS is set.
def _shot(page: Page, name: str) -> None:
    if not SHOTS.name:
        return
    for w_, h_, tag in ((1280, 900, "desktop"), (390, 844, "phone")):
        page.size(w_, h_)
        page.js("await new Promise(r => setTimeout(r, 400)); return 1")
        page.shot(SHOTS / f"j15-{name}-{tag}-standin.png")
    page.size(1280, 900)


# The run page's status as drawn: {state, headline, stop} once the summary is there and `ready`
# (a JS expression over `s`, the summary element) holds.
def _summary(page: Page, run_id: str, ready: str = "true", timeout: int = 60000) -> dict:
    return page.js(f"""if (location.hash !== '#run/{run_id}') location.hash = '#run/{run_id}';
        const s = await until(() => {{ const s = document.querySelector('[data-part=run-summary]');
          return s && ({ready}) && s; }}, {timeout});
        const b = document.getElementById('stop-{run_id}');
        return {{state: s.dataset.state, headline: s.querySelector('[data-part=run-headline]').textContent,
                 text: s.innerText, stop: b ? b.textContent : null}}""", timeout=timeout / 1000 + 30)


# Presses Stop run on the run page once the process tree marked `mark` is up.
# Returns: (the tree as found, the time Stop was pressed).
def _stop_when_up(page: Page, run_id: str, mark: str) -> tuple[dict, float]:
    found = ur.wait_for(lambda: (m := _marked(mark)) and len(m) == 3 and m, 600, every=0.1,
                        what=lambda: f"the command's tree (found {sorted(_marked(mark))})")
    _summary(page, run_id, f"document.getElementById('stop-{run_id}')")
    pressed = time.time()
    page.click(f"#stop-{run_id}")
    return found, pressed


# Checks what a stop pressed at `pressed` left: the run ended within `within` seconds of the press
# (its control record says stopped), the tree `found` and every process of the run gone by then
# too, nothing more asked of a model, the stop on the record as the run's own (run_interrupted,
# never an orphaned or escalated stop), and the page saying Stopped with Resume.
def _assert_stopped(world: World, page: Page, run_id: str, found: dict, pressed: float,
                    arrivals: Arrivals, within: float) -> dict:
    token = ur.identity_of(world.runs_root, run_id).token
    # The grandchild left its parent's session: it is found by nothing but the run's tree.
    assert found["grandchild"][2] != found["child"][2], found
    left = pressed + within - time.time()
    live = world.wait_ended(run_id, timeout=max(left, 1))
    ur.wait_for(lambda: not _left(found) and not ur.carriers(token) and not _naming(run_id),
                max(pressed + within - time.time(), 1),
                what=lambda: f"the tree to end: {_left(found)} {_naming(run_id)}")
    assert arrivals.after(pressed) == [], arrivals.after(pressed)
    audit = ur.audit(world.runs_root / run_id)
    names = [e["event"] for e in audit]
    assert "run_interrupted" in names and "run_orphaned" not in names, names[-8:]
    assert [e.get("status") for e in audit if e["event"] == "ticket_outcome"] == ["interrupted"], \
        names[-8:]
    assert live["state"] == "stopped" and live["control"]["state"] == "stopped", (
        live["state"], live["control"])
    shown = _summary(page, run_id, "s.dataset.state === 'stopped'")
    assert shown["headline"].strip() == "Stopped" and shown["stop"] is None, shown
    assert page.js("return !!document.querySelector('[data-part=resume-run]')"), shown
    return live


# The command's own time limit: none (the terminal's default, which asks again after 30 s
# without output), or ten minutes as an agent sets one for a long suite; either way the run
# and its whole tree are gone within 15 s of Stop.
LIMITS = [pytest.param(None, 15, id="no-limit"), pytest.param(600, 15, id="its-own-limit")]


# Stop pressed while the builder's command runs: the run's first builder request answers with
# a command that starts a process tree (a child, and a grandchild that calls setsid and ignores
# SIGTERM) and waits on it in the foreground of its confined terminal. Stop, clicked on the run
# page, ends the run by itself, inside `within` seconds and long before its stop grace, with
# run_interrupted on its record and no build; every process of the tree (compared by start
# time, so a reused pid is not mistaken for it), the run's sandbox, supervisor and keeper, and
# every process with its token are gone; no model request arrives after the press; the page
# says Stopped and offers Resume.
@pytest.mark.parametrize(("limit", "within"), LIMITS)
def test_stop_during_a_builders_command_ends_its_whole_tree(tmp_path, limit, within):
    mark = f"j15-build-{os.getpid()}-{int(time.time())}"
    script = Scripted()
    arrivals = Arrivals(script)

    # Stand-in builder: its first request runs the tree; nothing after it is scripted here.
    def builder(s: Seen):
        if s.role is not None and s.role.value == "builder" and s.results == 0:
            return say("terminal", command=_tree_command(mark),
                       **({"timeout": limit} if limit else {}))
        return None

    script.custom.append(builder)
    world = World(tmp_path, script)
    try:
        sid = world.w.task()
        definition = world.w.setup(sid)
        run_id = world.start(definition, "0001-T-1.md", "j15-build")
        page = world.page(f"/#run/{run_id}")
        found, pressed = _stop_when_up(page, run_id, mark)
        _assert_stopped(world, page, run_id, found, pressed, arrivals, within)
        _shot(page, f"stopped-while-building-{limit or 'default'}")
        assert world.w.events(world.runs_root / run_id, "build") == [], "a build was recorded"
        assert not page.errors, page.errors
    finally:
        world.close()


# Stop pressed during review: the builder's change is built and recorded; the first reviewer's
# first request runs the same process tree in its read-only terminal, and the other reviewer's
# first request is held at its stand-in, so both are under way. Stop, clicked while they are,
# ends the run within a minute: the tree and every process of the run are gone; once the run has
# recorded its stop the held request is answered, and no model request arrives after the press
# (neither reviewer's next turn); the run is stopped and not accepted (no awaiting approval, no
# gate, no verdict); the page says Stopped with Resume.
def test_stop_during_a_reviewers_command_ends_its_tree_and_accepts_nothing(tmp_path):
    mark = f"j15-review-{os.getpid()}-{int(time.time())}"
    script = Scripted()
    arrivals = Arrivals(script)
    lock, chosen, held, hold = threading.Lock(), [], [], threading.Event()

    # Stand-in reviewers: the first to ask runs the tree; the other's first request waits until
    # released, then gets the script's answer, as every later request does.
    def reviewer(s: Seen):
        if s.role is None or s.role.value not in REVIEWERS or s.results != 0:
            return None
        with lock:
            first = not chosen
            (chosen if first else held).append(s.role.value)
        if first:
            return say("terminal", command=_tree_command(mark))
        hold.wait(120)
        return None

    script.custom.append(reviewer)
    world = World(tmp_path, script)
    try:
        sid = world.w.task()
        definition = world.w.setup(sid)
        run_id = world.start(definition, "0001-T-1.md", "j15-review")
        run_dir = world.runs_root / run_id
        page = world.page(f"/#run/{run_id}")
        ur.wait_for(lambda: held, 600, what="the second reviewer's request")
        found, pressed = _stop_when_up(page, run_id, mark)
        ur.wait_for(lambda: world.w.events(run_dir, "run_interrupted"), 60,
                    what="the stop on the record")
        hold.set()
        _assert_stopped(world, page, run_id, found, pressed, arrivals, 60)
        _shot(page, "stopped-while-reviewing")
        builds = world.w.events(run_dir, "build")
        verdicts = world.w.events(run_dir, "verdict")
        gates = world.w.events(run_dir, "gate")
        assert not page.errors, page.errors
    finally:
        hold.set()
        world.close()

    assert builds, "the stop came before the build was recorded"
    assert sorted(chosen + held) == sorted(REVIEWERS), (chosen, held)
    assert gates == [] and verdicts == [], (gates, verdicts)


# The last ticket outcome the run recorded ("" while none).
def _outcome(run_dir: Path) -> str:
    out = [e.get("status") for e in ur.audit(run_dir) if e.get("event") == "ticket_outcome"]
    return out[-1] if out else ""


# The machine goes down under a run: its UI process is killed (SIGKILL) and so is every process
# of the run (its keeper's group and whatever carries its token), with nothing written.
def _crash(world: World, run_id: str) -> None:
    ident = ur.identity_of(world.runs_root, run_id)
    world.ui.kill()
    if run_control.alive(ident):
        os.killpg(ident.pid, signal.SIGKILL)
    for pid in ur.carriers(ident.token):
        with contextlib.suppress(Exception):
            os.kill(pid, signal.SIGKILL)
    ur.wait_for(lambda: not ur.carriers(ident.token) and not _naming(run_id), 30,
                what=lambda: f"the run's processes to die: {_naming(run_id)}")


# What the run page offers when no resume control is there (the page has no way to continue
# the run).
class NoRecovery(AssertionError):
    pass


# The machine goes down during review: the run's build is recorded and its first reviewer's
# request is held at the stand-in when the UI process and every process of the run are killed
# (SIGKILL, nothing written). The UI started again on the same port finds the run's process gone
# and records it orphaned (appended; nothing the run wrote is changed); its page says it ended
# unexpectedly, no process of it is left, and Needs your attention does not list it as a
# decision. The page offers to continue it; continued, it reaches awaiting approval taking up
# its recorded research and build (both replayed, the builder not asked again).
def test_a_run_the_machine_took_down_is_shown_truthfully_and_continued_from_its_page(tmp_path):
    script = Scripted()
    gate = ur.Gate(script)
    arrivals = Arrivals(script)
    world = World(tmp_path, script)
    try:
        sid = world.w.task()
        definition = world.w.setup(sid)
        gate.arm(lambda s: s.role is not None and s.role.value in REVIEWERS)
        run_id = world.start(definition, "0001-T-1.md", "j15-crash")
        run_dir = world.runs_root / run_id
        gate.wait(600, "its first review")
        assert world.w.events(run_dir, "build"), "the build is not recorded yet"
        before = ur.files_of(run_dir)
        _crash(world, run_id)
        gate.release()
        world.ui = world.start_ui("b")
        ur.wait_for(lambda: world.w.events(run_dir, "run_orphaned"), 30,
                    what="the restarted UI to find the run's process gone")
        assert not ur.only_appended(before, ur.files_of(run_dir)), "a record was edited"
        page = world.page(f"/#run/{run_id}")
        shown = _summary(page, run_id, "s.dataset.state === 'interrupted'")
        _shot(page, "ended-with-the-machine")
        assert shown["headline"].strip() == "Ended unexpectedly" and shown["stop"] is None, shown
        assert "without recording an outcome" in shown["text"], shown
        needs = page.js("await new Promise(r => setTimeout(r, 2500));"
                        " return [...document.querySelectorAll('[data-part=waiting] a.conv')]"
                        ".map(a => a.dataset.id)")
        assert run_id not in needs, needs
        assert not page.errors, page.errors
        if not page.js("return !!document.querySelector('[data-part=resume-run]')"):
            raise NoRecovery(shown["text"])
        resumed_at = time.time()
        page.click("[data-part=resume-run]")
        # The run the page opened (its tab may follow the id: #run/<id>/activity).
        new = page.js(f"await until(() => /^#run\\//.test(location.hash) && location.hash.split('/')[1] !== '{run_id}',"
                      " 60000); return location.hash.split('/')[1]", timeout=90)
        world.runs.append(new)
        ur.wait_for(lambda: _outcome(world.runs_root / new), 600, every=1,
                    what="the continued run to end")
        assert _outcome(world.runs_root / new) == "awaiting_approval"
        assert [r for t, r in arrivals.after(resumed_at) if r == "builder"] == [], \
            "the builder was asked again"
        ended = {e.get("role"): e.get("outcome") for e in world.w.events(world.runs_root / new,
                                                                          "role_ended")}
        assert ended.get("builder") == "replayed" and ended.get("rnd_compare") == "replayed", ended
    finally:
        world.close()


# What the pages show of custom agent `cid` and custom workflow `wid`, each from its list: the
# agent's row on My agents and its editor's name, purpose, instructions and primary model; the
# workflow's card on My workflows (its name and steps) and the record the page reads for it
# (its stages and the agent its builder is).
def _editors(page: Page, cid: str, wid: str) -> dict:
    return page.js(f"""
        location.hash = '#agent-profiles';
        const tab = await until(() => document.getElementById('agents-tab-mine'), 30000); tab.click();
        const row = await until(() => [...document.querySelectorAll('#my-agents-list li')]
          .find(li => li.querySelector('a[href$="{cid}"]') || li.innerText.includes('Careful Builder')), 30000);
        location.hash = '#agent-profiles/{cid}';
        const ins = await until(() => document.getElementById('agent-{cid}-instructions'), 30000);
        await until(() => document.getElementById('pick-{cid}-0'), 30000);
        const agent = {{row: row.innerText, purpose: document.getElementById('agent-{cid}-purpose').value,
                        instructions: ins.value, model: document.getElementById('pick-{cid}-0').innerText}};
        location.hash = '#workflows';
        (await until(() => document.getElementById('wf-tab-mine'), 30000)).click();
        const c = await until(() => document.getElementById('mywf-{wid}'), 30000);
        const rec = (await api('/api/custom/workflows/{wid}')).workflow;
        const flow = {{card: c.innerText, name: c.querySelector('h4').innerText,
          stages: rec.stages.map(s => s.workflow), builder: (rec.stages[0].agents || {{}}).builder || ''}};
        return {{agent, flow}}""", timeout=180)


# The ids under Needs your attention and the sidebar rows of `ids` (their text), once drawn.
def _sidebar(page: Page, *ids: str) -> dict:
    return page.js(f"""const ids = {list(ids)!r};
        await until(() => ids.every(i => document.querySelector('#list a.conv[data-id="' + i + '"]')), 30000);
        await new Promise(r => setTimeout(r, 2500));
        const rows = {{}}; for (const i of ids) rows[i] = document.querySelector('#list a.conv[data-id="' + i + '"]').innerText;
        return {{needs: [...document.querySelectorAll('[data-part=waiting] a.conv')].map(a => a.dataset.id), rows}}""",
                   timeout=60)


# Custom agent and workflow persistence across a crash of the UI process. In Chrome a Careful
# Builder (from the Builder, its own purpose and instructions, a stand-in model) is made on Agent
# profiles and a custom workflow Careful change (Implementation with that builder, then
# Independent review) is saved as Designer's Approve saves it. Run 1 of it ends awaiting approval; run 2 is held at
# its first review when the UI process is killed (SIGKILL) and started again on the same port.
# After the restart: both files on disk are byte for byte as saved (version and history
# unchanged), and both are listed and open in their editors with the same fields; run 1's page
# still says Ready for review and Needs your attention lists it; run 2 lived through the crash,
# is listed running and, released, ends awaiting approval with its builder asked only once; its
# conversation's row says so too. Opening the editors after the restart saves nothing.
def test_custom_agents_workflows_and_runs_survive_a_ui_crash(tmp_path):
    from harness.catalog import custom
    from harness.workflow import custom_workflows as cw
    from tests.journeys.test_custom_journeys import (
        SONNET,
        make_agent,
        make_workflow,
        start_custom,
    )

    script = Scripted()
    gate = ur.Gate(script)
    arrivals = Arrivals(script)
    world = World(tmp_path, script)
    try:
        page = world.page("/#agent-profiles")
        cid = make_agent(page, "builder", "Careful Builder", "Makes the smallest change that passes.",
                         "Change only what the task names, and add a regression test.", SONNET)
        wid = make_workflow(world.w.state, "Careful change", [("implement", {"builder": cid}, None),
                                                              ("independent-review", {}, None)])
        files = {"agent": custom.store_dir() / f"{cid}.json", "workflow": cw._path(wid)}
        saved = {k: p.read_bytes() for k, p in files.items()}
        before = _editors(page, cid, wid)
        _shot(page, "workflow-before-crash")
        sid1 = world.w.task()
        sid2 = _task(world.w, "0002-T-2.md", "T-2", "Count a partial last page, again")
        run1, _ = start_custom(page, sid1, wid, "0001-T-1.md", "j15-restart-1")
        world.runs.append(run1)
        ur.wait_for(lambda: _outcome(world.runs_root / run1), 600, every=1, what="run 1 to end")
        gate.arm(lambda s: s.role is not None and s.role.value in REVIEWERS)
        run2, _ = start_custom(page, sid2, wid, "0002-T-2.md", "j15-restart-2")
        world.runs.append(run2)
        gate.wait(600, "run 2's first review")
        token = ur.identity_of(world.runs_root, run2).token

        world.ui.kill()
        assert ur.carriers(token), "run 2 ended with its UI"
        world.ui = world.start_ui("b")
        page = world.page(f"/#run/{run1}")
        # After the restart Haskap validates the run's records again ("Integrity validation
        # pending"); the page is read once that settles.
        ready = _summary(page, run1, "s.dataset.state === 'awaiting_approval' && !/pending/i.test("
                         "s.querySelector('[data-part=run-headline]').textContent)")
        after = _editors(page, cid, wid)
        _shot(page, "workflow-after-crash")
        page.js(f"location.hash = '#run/{run1}'; return 1")
        side = _sidebar(page, sid1, sid2, run1, run2)
        _shot(page, "runs-after-crash")
        gate.release()
        ur.wait_for(lambda: _outcome(world.runs_root / run2), 600, every=1, what="run 2 to end")
        page.js(f"location.hash = '#run/{run2}'; return 1")
        done2 = _summary(page, run2, "s.dataset.state === 'awaiting_approval' && !/pending/i.test("
                         "s.querySelector('[data-part=run-headline]').textContent)")
        end_side = _sidebar(page, sid2, run2)
        disk = {k: p.read_bytes() for k, p in files.items()}
        assert not page.errors, page.errors
    finally:
        world.close()

    assert disk == saved, "a custom agent or workflow file changed"
    rec = json.loads(saved["agent"])
    # Version 1 when made, 2 once its editor saved it: nothing since.
    assert rec["version"] == 2 and len(rec["history"]) == 1, rec
    assert after == before, (before, after)
    assert before["agent"]["instructions"].startswith("Change only what the task names")
    assert before["flow"]["stages"] == ["implement", "independent-review"], before
    assert before["flow"]["builder"] == cid and before["flow"]["name"] == "Careful change", before
    assert _outcome(world.runs_root / run1) == "awaiting_approval"
    assert ready["headline"].strip() == "Ready for review", ready
    assert run1 in side["needs"] and "Ready for review" in side["rows"][run1], side
    assert "Running" in side["rows"][run2] and run2 not in side["needs"], side
    # Each conversation's row says where its run stands.
    assert "Ready for review" in side["rows"][sid1] and "Running" in side["rows"][sid2], side
    assert "Ready for review" in end_side["rows"][sid2], end_side
    assert done2["headline"].strip() == "Ready for review" and run2 in end_side["needs"], (
        done2, end_side)
    assert _outcome(world.runs_root / run2) == "awaiting_approval"
    names = [e["event"] for e in ur.audit(world.runs_root / run2)]
    assert names.count("control_reattached") == 1 and "run_orphaned" not in names, names
    builder_calls = [r for t, r in arrivals.at if r == "builder"]
    assert len(builder_calls) == 4, f"each run's builder asks twice: {len(builder_calls)}"
