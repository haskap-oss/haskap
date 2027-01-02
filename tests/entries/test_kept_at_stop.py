# tests/entries/test_kept_at_stop.py
# Purpose: What a run leaves for the entry's next one is kept however it ended (Runner.keep, harness.entries.run): stopped,
#   out of time, or by itself, its chat is named in the outcome, the next run goes on with it, and what it was told to
#   remember is there; nothing is for a run that never began; a chat cut off in the middle of a line is made whole or left
#   out; and what keeps too long, or fails, never holds up how the run ended.
# Used by: pytest (scripts/run_tests.py collects it). The agents' own programs answer from a stand-in model.

from __future__ import annotations

import dataclasses
import importlib
import json
import os
import shlex
import shutil
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared import own_sessions
from adapters.pi_adapter import own_runs as pi_runs
from adapters.roo_cli_adapter import own_runs as roo_runs
from harness.entries import broker, install, registry, remote
from harness.entries import run as entry_run
from harness.entries.run import EntryRefused
from harness.runtime import proxy
from tests.entries.test_remote_entries import machine, machine_root  # noqa: F401 - its fixtures
from tests.support import agent_programs, agent_runs

BOTH = ("itself", "stop")


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# Answers with ``first``, one after the other; then ends (``how``: "itself"), or is stopped or runs out of time meanwhile.
class _Stand(agent_runs.Stand):

    def __init__(self, first=(), how: str = "itself", plain: bool = False) -> None:
        super().__init__()
        self.first, self.how, self.plain, self.n = first, how, plain, 0
        self.controls = entry_run.Controls()

    def step(self, body):
        if not self.plain and not body.get("tools"):
            return "A short title"
        self.n += 1
        if self.n <= len(self.first):
            return self.first[self.n - 1]
        if self.how == "stop":
            self.controls.stop.set()
            time.sleep(6)
        elif self.how in ("time", "limit"):
            time.sleep(25)
        return "ALLDONE"


def _run(entry: str, run, task: str, stand: _Stand, via: str, point: str = "change"):
    if install.installed(registry.get(entry)) is None:
        pytest.skip(f"{entry} is not installed here")
    agent_programs.git_that_tells(run / "ws")
    more = {"timeout_s": 12} if stand.how == "time" else {"controls": stand.controls}
    return agent_runs.run(entry, point, run, task, stand, via=via, **more)[0]


AIDER = "ANSWER-{}\n\nNEWFILE\n\n{}.txt\n```\n<<<<<<< SEARCH\n=======\nmade\n>>>>>>> REPLACE\n```\n"
# {entry: (its model's wire, the line that goes on with the last chat, that which names one, whether its model is given no
#   tools, what the model answers)}.
AGENTS = {
    "aider": (agent_runs.OPENAI, "aider: --restore-chat-history", "aider: --session ", True, lambda w: AIDER.format(w, w)),
    "gemini-cli": (agent_runs.GEMINI, "gemini: --continue", "gemini: --resume ", False,
                   lambda w: ("run_shell_command", {"command": f"echo ANSWER-{w}"})),
    "opencode": (agent_runs.OPENAI, "opencode: --continue", "opencode: --session ", False,
                 lambda w: ("bash", {"command": f"echo ANSWER-{w}", "description": "x"})),
    "pi": (agent_runs.ANTHROPIC, "pi: --continue", "pi: --session ", False, lambda w: ("bash", {"command": f"echo ANSWER-{w}"})),
    "kimi-cli": (agent_runs.OPENAI, "kimi: --continue", "kimi: --session ", False,
                 lambda w: ("Shell", {"command": f"echo ANSWER-{w}"})),
}


# The person stops a run and has the next one go on with the last chat: it is the stopped run's, not the one before it.
@pytest.mark.parametrize(("entry", "how"), [*((e, "stop") for e in AGENTS), ("pi", "time"), ("pi", "itself")])
def test_the_next_run_goes_on_with_it(tmp_path, entry, how):
    via, last, named, plain, step = AGENTS[entry]
    _run(entry, tmp_path / "a", "WORDS-A\n", _Stand([step("A")], plain=plain), via)
    out = _run(entry, tmp_path / "b", "WORDS-B\n", _Stand([step("B")], how, plain), via)
    assert out.status == {"stop": "stopped", "time": "stopped", "itself": "completed"}[how], out
    assert out.detail.count(f"`{named}") == 1, out.detail
    third = _Stand(plain=plain)
    _run(entry, tmp_path / "c", f"{last}\nWORDS-C\n", third, via)
    said = json.dumps(third.seen)
    assert "WORDS-B" in said and "ANSWER-B" in said and "WORDS-A" not in said, out


@pytest.mark.parametrize("how", BOTH)
def test_what_gemini_was_told_to_remember(tmp_path, how):
    remember = ("run_shell_command", {"command": "echo '- They like REDWOOD' >> ~/.gemini/GEMINI.md"})
    _run("gemini-cli", tmp_path / "a", "Remember it\n", _Stand([remember], how), agent_runs.GEMINI)
    second = _Stand()
    _run("gemini-cli", tmp_path / "b", "Hello\n", second, agent_runs.GEMINI)
    assert "REDWOOD" in json.dumps(second.seen)


# Hermes Agent's own session of a stopped run is in the history its next one begins with, and its jobs are told of.
def test_hermes_goes_on_with_it_and_tells_of_its_jobs(tmp_path):
    job = {"id": "aaaaaaaaaaaa", "name": "Mail", "prompt": "x", "schedule": {"kind": "cron", "display": "daily 08:00"}}
    made = f"echo ANSWER-B; echo '{json.dumps({'jobs': [job]})}' > $HERMES_HOME/cron/jobs.json"
    def hermes(name: str, task: str, stand: _Stand):
        return _run("hermes-agent", tmp_path / name, task, stand, agent_runs.OPENAI, "solve")

    hermes("a", "WORDS-A\n", _Stand())
    out = hermes("b", "WORDS-B\n", _Stand([("terminal", {"command": made})], "stop"))
    assert out.status == "stopped" and "\u201cMail\u201d was set" in out.detail, out
    third = _Stand()
    out = hermes("c", "options: --resume latest\nWORDS-C\n", third)
    said = json.dumps(third.seen)
    assert "WORDS-B" in said and "ANSWER-B" in said and "WORDS-A" not in said, out


# Two runs stopped at the same moment: the chat of each is kept and named.
@pytest.mark.skipif(install.installed(registry.get("pi")) is None, reason="pi is not installed here")
def test_two_that_end_at_once(tmp_path):
    via, _last, named, _plain, step = AGENTS["pi"]
    both, outs = threading.Barrier(2, timeout=60), {}

    class Together(_Stand):
        def step(self, body):
            if self.n == 1:
                both.wait()
            return super().step(body)

    def one(name: str) -> None:
        outs[name] = _run("pi", tmp_path / name, f"WORDS-{name}\n", Together([step(name)], "stop"), via)

    runs = [threading.Thread(target=one, args=(n,)) for n in ("x", "y")]
    for r in runs:
        r.start()
    for r in runs:
        r.join()
    ids = {n: outs[n].detail.split(f"`{named}")[1].split("`")[0] for n in ("x", "y")}
    assert len(set(ids.values())) == 2
    for name, sid in ids.items():
        stand = _Stand()
        _run("pi", tmp_path / f"{name}2", f"{named}{sid}\nGo on\n", stand, via)
        assert f"WORDS-{name}" in json.dumps(stand.seen)


# Returns: The outcome of a run of pi on the stand-in machine at ``root``.
def _there(root, run, task: str, stand: _Stand):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), stand.handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    agent_programs.git_that_tells(run / "ws")
    (run / "task.md").write_text(task, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxo-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run], machines=lambda _m: remote.LocalTransport(),
                      remote_root=str(root)).start()
    try:
        return entry_run.run_entry(
            "pi", "change", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=srv.server_address[1],
            provider=agent_runs.ANTHROPIC[0], workspace=run / "ws", outputs_dir=run / "out", scratch=run / "scratch",
            inputs={"task": run / "task.md"}, connection="api_key", model=agent_runs.ANTHROPIC[1], checker=agent_runs.Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, project=agent_runs.PROJECT, controls=stand.controls, machine="m1")
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)


# A run on a saved machine that is stopped: what it changed in the project comes back, and its chat with it.
@pytest.mark.skipif(install.installed(registry.get("pi")) is None, reason="pi is not installed here")
def test_one_stopped_on_a_machine(machine, tmp_path):  # noqa: F811
    writes = ("bash", {"command": "echo made > made.txt; echo ANSWER-B"})
    out = _there(machine, tmp_path / "b", "WORDS-B\n", _Stand([writes], "stop"))
    assert out.status == "stopped" and "`pi: --session " in out.detail, out
    assert (tmp_path / "b" / "ws" / "made.txt").read_text() == "made\n" and not list((machine / "runs").iterdir())
    for where in ("here", "there"):
        after = _Stand()
        if where == "here":
            _run("pi", tmp_path / where, "pi: --continue\nWORDS-C\n", after, agent_runs.ANTHROPIC)
        else:
            _there(machine, tmp_path / where, "pi: --continue\nWORDS-D\n", after)
        said = json.dumps(after.seen)
        assert "WORDS-B" in said and "ANSWER-B" in said, where


# A whole run of pi whose adapter keeps as ``keep`` says. Returns: (its outcome or the refusal, when it kept: the order of things).
def _with(monkeypatch, tmp_path, keep, how: str = "itself", prepare=None):
    pi, seen = entry_run.load_runner(registry.get("pi")), []

    def kept(ctx):
        seen.append("keep")
        return keep(ctx)

    monkeypatch.setattr(pi, "keep", kept, raising=False)
    monkeypatch.setattr(pi, "ended", lambda _ctx: seen.append("ended"), raising=False)
    if prepare is not None:
        monkeypatch.setattr(pi, "prepare", prepare)
    monkeypatch.setattr(entry_run, "load_runner", lambda _e: pi)
    stand, real = _Stand([AGENTS["pi"][4]("A")], how), entry_run._launch_and_wait
    if how == "limit":
        monkeypatch.setattr(entry_run, "_meter_over", lambda *_a: "stopped: its limit was reached" if stand.n > 1 else "")
    elif how == "memory":
        monkeypatch.setattr(entry_run, "_launch_and_wait", lambda *a, **k: {
            **real(*a, **k), "memory": {"oom": True, "limit_mb": 5, "peak_mb": 5}})
    try:
        return _run("pi", tmp_path / "a", "Go\n", stand, agent_runs.ANTHROPIC), seen
    except EntryRefused as exc:
        return exc, seen


@pytest.mark.parametrize("how", ["itself", "stop", "time", "limit", "memory"])
def test_it_is_kept_once_before_the_run_is_over(tmp_path, monkeypatch, how):
    out, seen = _with(monkeypatch, tmp_path, lambda _ctx: "It is KEPT.", how)
    assert out.status == {"itself": "completed", "memory": "failed"}.get(how, "stopped")
    assert seen == ["keep", "ended"] and out.detail.count("It is KEPT.") == 1, out


# Haskap itself fails once the program began: what the run left is kept all the same, and the record says so.
@pytest.mark.parametrize("when", ["at its end", "after"])
def test_it_is_kept_where_haskap_fails(tmp_path, monkeypatch, when):
    if install.installed(registry.get("pi")) is None:
        pytest.skip("pi is not installed here")
    pi, seen, told, real = entry_run.load_runner(registry.get("pi")), [], [], entry_run._launch_and_wait
    monkeypatch.setattr(pi, "keep", lambda ctx: seen.append("keep") or f"KEPT{(ctx.scratch / 'link').exists()}", raising=False)
    monkeypatch.setattr(pi, "ended", lambda _ctx: seen.append("ended"), raising=False)
    monkeypatch.setattr(entry_run, "load_runner", lambda _e: pi)
    (tmp_path / "theirs").write_text("x", encoding="utf-8")

    def launch(*a, **k):
        real(*a, **k)
        (agent_runs.scratch_in(tmp_path / "a") / "link").symlink_to(tmp_path / "theirs")
        raise RuntimeError("the broker is gone")

    def fails(*_a, **_k):
        raise RuntimeError("no outcome")

    monkeypatch.setattr(entry_run, *(("_launch_and_wait", launch) if when == "at its end" else ("_interpreted", fails)))
    with pytest.raises(RuntimeError):
        agent_runs.run("pi", "change", tmp_path / "a", "Go\n", _Stand(), on_event=told.append)
    assert seen == ["keep", "ended"]
    assert [e["detail"] for e in told if e["event"] == "adapter_finished"] == ["KEPTFalse"]


# A run can put a link in the place of the folder its chats are in, and a pipe in that of Haskap's note of it: no name is
#   taken from where the link leads, and the pipe holds nothing up.
@pytest.mark.parametrize("entry", ["pi", "roo-cli"])
def test_no_link_is_followed_to_what_is_made_whole(tmp_path, monkeypatch, entry):
    sid, looked = "0199f0aa-1111-7222-8333-444444444444", []
    own, where, name = (pi_runs, "sessions", f"2026-01-01T00-00-00-000Z_{sid}.jsonl") if entry == "pi" else (roo_runs, "tasks", roo_runs.ITEM)
    at = own_sessions.Place(entry, tmp_path / "ws", "one")
    at.workspace.mkdir()
    folder = getattr(own, where)(at) if entry == "pi" else getattr(own, where)(at) / sid
    folder.mkdir(exist_ok=True)
    (folder / name).write_text("{}")
    monkeypatch.setattr(own_sessions, "unbroken", lambda _at, _folder, rel: looked.append(rel))
    assert own.ended(at, sid) and looked == [name]
    looked.clear()
    os.rename(folder, tmp_path / "theirs")
    folder.symlink_to(tmp_path / "theirs")
    monkeypatch.setattr(own, where, lambda _at: folder if entry == "pi" else folder.parent)
    own.ended(at, sid)
    assert looked == []


@pytest.mark.parametrize("entry", ["aider", "codex", "copilot-cli", "gemini-cli", "kimi-cli", "qwen-code", "roo-cli"])
def test_a_pipe_in_the_place_of_its_note_holds_nothing_up(tmp_path, entry):
    one, runner = registry.get(entry), entry_run.load_runner(registry.get(entry))
    own = importlib.import_module(f"adapters.{entry.replace('-', '_')}_adapter.own_runs")
    ctx = SimpleNamespace(entry=one, entry_point=SimpleNamespace(id="change"), workspace=tmp_path / "ws", scratch=tmp_path / "s",
                          outputs_dir=tmp_path / "out", project="one", project_before=(), pack="", compute="local",
                          inputs={}, skills=(), capabilities=None)
    for folder in (ctx.workspace, ctx.scratch, ctx.outputs_dir):
        folder.mkdir()
    os.mkfifo(ctx.scratch / (own.SESSION if entry == "codex" else own.RECORD))
    said: list = []
    at_work = threading.Thread(target=lambda: said.append(runner.keep(ctx)), daemon=True)
    at_work.start()
    at_work.join(20)
    assert said == [""]


# And where it fails while the program is at work: that one is ended first, and writes nothing more once it is kept.
@pytest.mark.parametrize("when", ["as it starts", "meanwhile"])
def test_its_program_is_over_before_it_is_kept(tmp_path, monkeypatch, when):
    pi, seen = entry_run.load_runner(registry.get("pi")), []
    prepare, file = pi.prepare, agent_runs.scratch_in(tmp_path / "a") / "count"

    def counts(ctx):
        plan = prepare(ctx)
        loop = f"trap '' TERM; i=0; while :; do i=$((i+1)); echo $i > {shlex.quote(str(file))}; done"
        return dataclasses.replace(plan, argv=("/bin/sh", "-c", loop))

    def keep(_ctx):
        now = file.read_text() if file.exists() else ""
        time.sleep(0.5)
        seen.append(now == (file.read_text() if file.exists() else ""))

    def fails(event):
        if event.get("control") == "grant_isolation" and when == "as it starts":
            raise RuntimeError("Haskap failed")

    def over(*_a):
        if when == "meanwhile" and file.exists():
            raise RuntimeError("Haskap failed")
        return ""

    monkeypatch.setattr(pi, "prepare", counts)
    monkeypatch.setattr(pi, "keep", keep, raising=False)
    monkeypatch.setattr(entry_run, "load_runner", lambda _e: pi)
    monkeypatch.setattr(entry_run, "_meter_over", over)
    with pytest.raises(RuntimeError, match="Haskap failed"):
        agent_runs.run("pi", "change", tmp_path / "a", "Go\n", _Stand(), on_event=fails)
    assert seen == [True]


def test_nothing_is_kept_of_a_run_that_never_began(tmp_path, monkeypatch):
    def prepare(_ctx):
        raise ValueError("the test says no")

    out, seen = _with(monkeypatch, tmp_path, lambda _ctx: "KEPT", prepare=prepare)
    assert "the test says no" in str(out) and "keep" not in seen


@pytest.mark.parametrize("how", BOTH)
def test_one_that_fails_or_takes_too_long_changes_nothing_else(tmp_path, monkeypatch, how):
    def fails(_ctx):
        raise OSError("no room")

    want = {"itself": "completed", "stop": "stopped"}[how]
    out, _ = _with(monkeypatch, tmp_path / "1", fails, how)
    assert out.status == want and "may not be kept: no room" in out.detail, out
    monkeypatch.setattr(entry_run, "KEEP_MAX_S", 0.5)
    goes = threading.Event()
    out, _ = _with(monkeypatch, tmp_path / "2", lambda _ctx: goes.wait(60) and "", how)
    goes.set()
    assert out.status == want and "took more than 0.5 seconds" in out.detail, out


# ---- What a run was writing as it was stopped

@pytest.fixture
def at(tmp_path):
    (tmp_path / "ws").mkdir()
    place = own_sessions.Place("pi", tmp_path / "ws", "project-one")
    yield place
    own_sessions.over(place)


GOOD = '{"a": 1}\n{"b": "' + "x" * 70_000 + '"}\n'


@pytest.mark.parametrize(("name", "text", "left"), [
    ("s.jsonl", GOOD, GOOD), ("s.jsonl", GOOD + '{"c": 3}', GOOD + '{"c": 3}'), ("s.jsonl", GOOD + '{"c": "' + "y" * 70_000, GOOD),
    ("s.jsonl", "", ""), ("s.jsonl", '{"a"', None), ("s.json", '{"a": 1}', '{"a": 1}'), ("s.json", '{"a": ', None),
    ("s.md", '{"a": ', '{"a": ')])
def test_a_chat_cut_off_in_the_middle(tmp_path, at, name, text, left):
    (tmp_path / name).write_text(text)
    if left is None:
        with pytest.raises(own_sessions.CutOff, match="was cut off as it was being written"):
            own_sessions.unbroken(at, tmp_path, name)
    else:
        own_sessions.unbroken(at, tmp_path, name)
    assert (tmp_path / name).read_text() == (text if left is None else left)


# The last line may be one that another run is writing at this moment.
def test_a_line_of_another_run_is_not_cut(tmp_path, at, monkeypatch):
    monkeypatch.setattr(own_sessions, "others", lambda _at: {"/other": (0, "")})
    (tmp_path / "s.jsonl").write_text(GOOD + '{"c"')
    own_sessions.unbroken(at, tmp_path, "s.jsonl")
    assert (tmp_path / "s.jsonl").read_text() == GOOD + '{"c"'
    own_sessions.unbroken(at, tmp_path, "missing.jsonl")


# A pi whose last session has nothing whole in it: the one before stays the last, and the outcome says so.
def test_a_broken_chat_is_not_gone_on_with(tmp_path):
    via, last, _named, _plain, step = AGENTS["pi"]
    _run("pi", tmp_path / "a", "WORDS-A\n", _Stand([step("A")]), via)
    pi, real = entry_run.load_runner(registry.get("pi")), entry_run.load_runner

    def keep(ctx):
        from adapters.pi_adapter import own_runs

        newest = max(own_runs.sessions(own_sessions.place(ctx)).glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
        newest.write_text('{"type"')
        return type(pi).keep(pi, ctx)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(pi, "keep", keep, raising=False)
        m.setattr(entry_run, "load_runner", lambda _e: pi)
        out = _run("pi", tmp_path / "b", "WORDS-B\n", _Stand([step("B")]), via)
    assert entry_run.load_runner is real and "was cut off as it was being written" in out.detail, out
    third = _Stand()
    _run("pi", tmp_path / "c", f"{last}\nWORDS-C\n", third, via)
    assert "WORDS-A" in json.dumps(third.seen)


# mini-SWE-agent's terminal: its history of lines typed goes back to its home, however it was closed.
def test_mini_swe_agents_history():
    runner = entry_run.load_runner(registry.get("mini-swe-agent"))
    done = []
    one = SimpleNamespace(keep=type(runner).keep, _history=lambda _ctx, back: done.append(back))
    with pytest.MonkeyPatch.context() as m:
        m.setitem(type(runner).keep.__globals__, "keep_trajectories", lambda _ctx: done.append("trajectories"))
        for point in ("terminal", "solve", "inspect"):
            one.keep(one, SimpleNamespace(entry_point=SimpleNamespace(id=point)))
    assert done == ["trajectories", True, "trajectories"]
