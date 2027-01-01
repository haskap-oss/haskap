# tests/host/test_safe_on_the_disk.py
# Purpose: Checks what a host run waits for to be safe from a power cut, and when
#   (harness/platform/shared/native/src/record/disk_line.rs): all that is recorded of a run is safe before an
#   entry's program starts, before a step is offered to a teammate, before a check, before a person is asked, before
#   Haskap looks at a step and before the run is told as ended; what only tells what has happened is not waited for one
#   by one; the checkpoint's file does not grow with the steps that are done; and what could not be written stops the
#   run, however many wait for it, but for the start of a step that is only kept to go back to.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import itertools
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import ask_person
from harness.host import (
    crew_step,
    graph,
    live_driving,
    packages,
    routes,
    step_starts,
    subcycle,
)
from harness.host.checkpoint import FileSaver
from harness.host.journal import Journal
from harness.platform import native
from harness.record import events, jsonl
from harness.record.audit import AuditLog
from harness.runtime import file_lock
from tests.host.host_world import World, act

DiskLine = native.part("disk_line").DiskLine


# A disk line that knows what is asked for and not waited for yet.
class Watched:

    def __init__(self) -> None:
        self.real, self.waits, self.open_things, self.lock = DiskLine(), 0, [], threading.Lock()

    def open(self, path, mode):
        held, outer = self.real.open(path, mode), self

        class Record:
            read = held.read

            def append(self, data, beside):
                outer.open_things.append(json.loads(data.splitlines()[-1])["event"])
                held.append(data, beside)

        return Record()

    def append(self, path, data, wait):
        self.open_things.append(json.loads(data)["event"])
        self.real.append(path, data, wait)

    def replace(self, path, data, **how):
        self.open_things.append(Path(path).name)
        self.real.replace(path, data, **how)

    def wait(self):
        with self.lock:
            self.waits += 1
            n = len(self.open_things)
            self.real.wait()
            del self.open_things[:n]


def _wf(*nodes, edges=()):
    ids = [n["id"] for n in nodes]
    return {"format": "haskap-host/1", "name": "t", "start": ids[0], "nodes": list(nodes),
            "edges": [{"from": a, "to": b} for a, b in zip(ids, [*ids[1:], "end"])]}


def _entry(nid: str) -> dict:
    return {"id": nid, "type": "entry", "entry": "researcher", "entry_point": "report", "task": "Look."}


def _report(_n):
    return act(outputs={"report": ("report", "report.md", "# Findings\n")})


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.audit.disk = Watched()
    w.script = {"researcher": _report}
    return w


def test_all_is_safe_before_a_program_starts_and_a_step_waits_once(world):
    at_start, disk = [], world.audit.disk
    # (The stand-in spends right after it told that its program started.)
    world.cost, world.ledger.charge = 1, lambda **_: at_start.append((list(disk.open_things), disk.waits))
    status = world.host(_wf(*(_entry(f"s{i}") for i in range(4)))).start()
    assert status["outcome"] == "completed" and not world.audit.disk.open_things
    assert [unsafe for unsafe, _ in at_start] == [[]] * 4
    waits = [n for _, n in at_start]
    assert [b - a for a, b in itertools.pairwise(waits)] == [1, 1, 1]
    # (Each step's record of its start, its journal and the checkpoint are where they always were.)
    host = world.run_dir / "host"
    assert step_starts.kept(world.run_dir) == {f"s{i}": [1] for i in range(4)}
    assert [r["event"] for r in jsonl.read_jsonl(host / "loop" / "journal.jsonl")] == ["started", "finished"] * 4
    assert json.loads((host / "status.json").read_text(encoding="utf-8")) == status


def test_all_is_safe_before_a_person_is_asked_and_a_check_is_made(world, monkeypatch):
    seen = []
    for kind in ("person", "check"):
        real = graph.ACTIONS[kind]
        monkeypatch.setitem(graph.ACTIONS, kind, lambda *a, real=real, kind=kind: (
            seen.append((kind, list(world.audit.disk.open_things))), real(*a))[1])
    person = {"id": "ask", "type": "person", "question": "Go on?"}
    check = {"id": "check", "type": "check", "of": ["s0"], "kinds": ["files"]}
    host = world.host(_wf(_entry("s0"), check, person, _entry("s1")))
    assert host.start()["status"] in ("waiting", "ended")
    assert ("check", []) in seen and all(not unsafe for _, unsafe in seen)
    assert not world.audit.disk.open_things


CREW = {**_entry("fix"), "crew": {"crew": "crew-0123456789abcdef", "owner": "a" * 64, "name": "Sam"}}


# Has the teammate a crew's step is offered to answer at once. Returns: What was not safe at each offer.
@pytest.fixture
def offers(world, monkeypatch):
    seen, offer = [], crew_step._offer

    def offered(folder):
        seen.append(list(world.audit.disk.open_things))
        offer(folder)

    monkeypatch.setattr(crew_step, "_offer", offered)
    monkeypatch.setattr(crew_step, "_wait", lambda _folder: {"status": "completed"})
    return seen


def test_all_is_safe_before_a_step_is_offered_to_a_teammate(world, offers):
    assert world.host(_wf(_entry("s0"), CREW, _entry("s1"))).start()["outcome"] == "completed"
    assert offers == [[]]


def test_a_step_is_not_offered_when_what_came_before_cannot_be_kept(world, offers):
    def report(n):
        # (No file can take the place of a folder.)
        file = world.run_dir / "host" / graph.CHECKPOINT
        file.unlink()
        (file / "in the way").mkdir(parents=True)
        return _report(n)

    world.script = {"researcher": report}
    with pytest.raises(OSError):
        world.host(_wf(_entry("s0"), CREW)).start()
    assert not offers and not list(world.run_dir.rglob(crew_step.REQUEST))
    assert not (world.run_dir / "host" / "status.json").exists()


# What a power cut leaves is what was flushed, and a name put in a folder only with its folder's flush.
def test_a_power_cut_never_has_a_step_offered_as_another_one(world, monkeypatch):
    done, replace, flush, names = [], file_lock.replace, file_lock.fsync_dir, (crew_step.PREPARED, crew_step.REQUEST)
    monkeypatch.setattr(crew_step, "_wait", lambda _folder: {"status": "completed"})
    monkeypatch.setattr(file_lock, "replace", lambda a, b: (
        replace(a, b), Path(b).name in names and done.append(Path(b).name)))
    monkeypatch.setattr(file_lock, "fsync_dir", lambda d: (flush(d), done.append(Path(d).name)))
    host = world.host(_wf(CREW))
    # (Cut off as it is about to be offered.)
    with monkeypatch.context() as cut:
        def off(_folder):
            raise KeyboardInterrupt

        cut.setattr(crew_step, "_offer", off)
        with pytest.raises(KeyboardInterrupt):
            host.start()
    assert done == [crew_step.PREPARED, "fix-1", "crew", "host"] and not crew_step.waiting(world.run_dir)
    prepared = json.loads((world.run_dir / "host" / "crew" / "fix-1" / crew_step.PREPARED).read_text("utf-8"))
    done.clear()
    assert world.host(_wf(CREW)).resume()["outcome"] == "completed"
    assert done == [crew_step.REQUEST, "fix-1"]
    assert [req for _, req in crew_step.waiting(world.run_dir)] == [prepared]


# (Of a step no model did, of one of several routes, of packages a change brings in.)
@pytest.mark.parametrize("asks", [
    lambda run: subcycle.answered(run, "s0", [], []),
    lambda run: routes._ask_now(run, SimpleNamespace(title="A", id="a"), {}, lambda: True),
    lambda run: packages._asked(run, "s0", [])])
def test_all_is_safe_before_a_question_is_put(world, monkeypatch, asks):
    class Asked(Exception):
        pass

    def ask(*_a, **_kw):
        raise Asked(list(world.audit.disk.open_things))

    run = world.host(_wf(_entry("s0"))).run
    run.record(events.HostStep(node="a", node_type="entry", visit=1, status="completed", outcome="completed"))
    monkeypatch.setattr(ask_person, "ask", ask)
    with pytest.raises(Asked) as e:
        asks(run)
    assert e.value.args == ([],)


def test_all_is_safe_before_haskap_looks_at_a_step(world, monkeypatch):
    seen = []
    monkeypatch.setattr(live_driving, "wait", lambda *a: seen.append(list(world.audit.disk.open_things)) or "on")
    assert world.host(_wf(_entry("s0"), _entry("s1")), live=True).start()["outcome"] == "completed"
    assert seen == [[]]


def test_the_checkpoint_holds_what_the_run_goes_on_from(world):
    sizes, file = [], world.run_dir / "host" / graph.CHECKPOINT

    def report(n):
        world.audit.disk.wait()                    # (as the start of an entry's program does)
        sizes.append(file.stat().st_size)
        return _report(n)

    world.script = {"researcher": report}
    world.host(_wf(*(_entry(f"s{i}") for i in range(12)))).start()
    # (It grows by what the steps made alone, not by each step's whole state again.)
    steps = [b - a for a, b in itertools.pairwise(sizes)]
    assert max(steps) < 1.5 * min(steps), sizes
    doc = json.loads(file.read_text(encoding="utf-8"))
    assert len(doc["storage"]) == 1
    saver = FileSaver(file)
    got = saver.get_tuple({"configurable": {"thread_id": "main"}})
    assert got.checkpoint["channel_values"]["trail"] == [f"s{i}" for i in range(12)]


def test_a_saver_without_a_run_is_safe_at_each_change(tmp_path):
    from langgraph.checkpoint.base import empty_checkpoint

    saver = FileSaver(tmp_path / "c.json")
    config = {"configurable": {"thread_id": "main", "checkpoint_ns": ""}}
    point = {**empty_checkpoint(), "channel_values": {"a": 1}, "channel_versions": {"a": "1"}}
    config = saver.put(config, point, {}, {"a": "1"})
    saver.put_writes(config, [("a", 2)], "task")
    got = FileSaver(tmp_path / "c.json").get_tuple({"configurable": {"thread_id": "main"}})
    assert got.checkpoint["channel_values"] == {"a": 1} and got.pending_writes == [("task", "a", 2)]


def test_an_event_that_tells_what_happened_is_there_at_once_and_the_next_that_counts_waits(tmp_path):
    log = AuditLog(tmp_path, "run")
    log.disk = Watched()
    log.record(events.HostStep(node="a", node_type="entry", visit=1, status="completed", outcome="completed"))
    assert log.disk.waits == 0
    assert [r["event"] for r in log.entries()] == ["host_step"] == [
        json.loads(x)["event"] for x in log.path.read_text(encoding="utf-8").splitlines()]
    control = {"ticket_id": "t", "state": "s", "entry_id": "e", "reason": "", "grant_id": ""}
    log.record(events.AdapterControl(control="memory_used", **control))
    assert log.disk.waits == 0
    log.record(events.AdapterControl(control="account_key", **control))
    assert log.disk.waits == 1 and not log.disk.open_things


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="no folder is closed to it")
def test_what_cannot_be_written_stops_the_run_but_for_a_start_to_go_back_to(tmp_path):
    line, shut = DiskLine(), tmp_path / "shut"
    shut.mkdir()
    shut.chmod(0o500)
    line.replace(shut / "start.json", b"{}", must=False)
    line.wait()
    line.replace(shut / "checkpoint.json", b"{}")
    line.append(tmp_path / "journal.jsonl", b"{}\n", False)
    with pytest.raises(PermissionError) as e:
        line.wait()
    assert e.value.filename == str(shut / "checkpoint.json")
    # What comes after it waits behind it, and both are there once it can be written.
    line.replace(tmp_path / "status.json", b"{}")
    with pytest.raises(PermissionError):
        line.wait()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["journal.jsonl", "shut"]
    shut.chmod(0o700)
    line.wait()
    assert [p.read_bytes() for p in (shut / "checkpoint.json", tmp_path / "status.json")] == [b"{}"] * 2
    assert [p.name for p in shut.iterdir()] == ["checkpoint.json"]


def test_who_waits_after_another_was_told_is_told_too(tmp_path):
    line = DiskLine()
    line.replace(tmp_path / "gone" / "checkpoint.json", b"{}")
    with pytest.raises(FileNotFoundError):
        line.append(tmp_path / "other.jsonl", b"{}\n", True)
    with pytest.raises(FileNotFoundError):
        line.append(tmp_path / "other.jsonl", b"{}\n", True)
    with pytest.raises(FileNotFoundError):
        line.wait()


# (A device takes the lines, and each flush of it fails.)
@pytest.mark.skipif(sys.platform != "linux", reason="other systems flush a device")
def test_lines_that_were_lost_are_told_to_all_who_wait_ever_after(tmp_path):
    for _ in range(100):
        line, told, ready = DiskLine(), [], threading.Barrier(9)
        record = line.open(Path("/dev/null"), 0o644)

        # Waits for the lost line; the others only for one of their own, then again.
        def work(mine: bool, line=line, told=told, ready=ready, record=record) -> None:
            if mine:
                record.append(b"{}\n", False)
            ready.wait()
            for _ in range(3):
                try:
                    line.wait() if mine else line.append(tmp_path / "other.jsonl", b"{}\n", True)
                    told.append("safe")
                except OSError:
                    told.append("failed")

        threads = [threading.Thread(target=work, args=(k == 0,)) for k in range(9)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert told == ["failed"] * 27
        line.replace(tmp_path / "status.json", b"{}")
        with pytest.raises(OSError):
            line.wait()
        assert not (tmp_path / "status.json").exists()


def test_a_line_after_one_that_was_cut_off_and_never_through_a_link(tmp_path):
    line, at = DiskLine(), tmp_path / "loop" / "journal.jsonl"
    at.parent.mkdir()
    at.write_bytes(b'{"op_id": "a", "event": "started"}\n{"op_id": "b", "ev')
    journal = Journal(tmp_path, disk=line)
    journal.start("c", "entry")
    journal.finish("c", {"é": 1})
    line.wait()
    again = Journal(tmp_path)
    assert again.finished("c")["result"] == {"é": 1} and again.interrupted("a")
    at.unlink()
    (tmp_path / "else").write_bytes(b"")
    at.symlink_to(tmp_path / "else")
    with pytest.raises(OSError):
        journal.start("d", "entry")
    assert (tmp_path / "else").read_bytes() == b""
