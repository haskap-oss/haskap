# tests/record/test_audit_append.py
# Purpose: A full disk never spoils a run's records (harness/platform/shared/native/src/record/added.rs): a line cut off
#   half way is taken back before the caller is told, what is recorded after it is whole, and every reader reads the
#   file, also a resumed run's; for the audit trail and for each other file a run only adds to.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import json
import sys
from types import SimpleNamespace

import pytest

from harness.entries import search_service, way_out
from harness.host import journal, publish
from harness.record import events, jsonl
from harness.record.audit import AuditLog
from harness.runtime import browser_relay, proxy
from harness.subscription import request_ledger

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no limit to a file's size")


# Has every file of this program refuse to grow past ``path``'s size and ``more`` bytes, as a full disk does.
@contextlib.contextmanager
def _full(path, more: int = 20):
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (path.stat().st_size + more, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))


# (One the run waits for, and one it does not.)
@pytest.mark.parametrize("event", [events.AdapterControl, events.HostRoute])
def test_a_full_disk_leaves_the_audit_trail_whole(tmp_path, event):
    def say(what: str):
        if event is events.HostRoute:
            return events.HostRoute(node="n", visit=1, route=what, status="started")
        return events.AdapterControl(ticket_id="t", state="n", entry_id="e", control="pause", reason=what, grant_id="g")

    log = AuditLog(tmp_path, "run")
    log.record(say("a"))
    before = log.path.read_bytes()
    with _full(log.path), pytest.raises(OSError):
        log.record(say("b"))
    assert log.path.read_bytes() == before
    log.record(say("c"))
    log.disk.wait()
    rows = jsonl.read(log.path)
    assert len(rows.records) == 2 and not rows.incomplete and log.entries() == rows.records
    assert jsonl.read_steps(log.path) == rows.records
    # A resumed run goes on with it.
    again = AuditLog(tmp_path, "run")
    again.record(say("d"))
    assert [r["event"] for r in jsonl.read_jsonl(log.path)] == [rows.records[0]["event"]] * 3


def _requests(folder):
    state = proxy.ProxyState({}, folder / "proxy.jsonl", run_id="r")
    return folder / proxy.REQUESTS_FILE, lambda text: state.record_sent({"request_id": text})


def _ledger(folder):
    book = request_ledger.Book(folder)

    def add(text: str) -> None:
        with book.tx() as tx:
            tx.append({"ev": "sent", "id": text})

    return folder / request_ledger.FILE, add


def _publishing(folder):
    publish._append(folder, {"event": "first"})
    return folder / "host" / "publish" / publish.JOURNAL, lambda text: publish._append(folder, {"event": text})


def _way_out(folder):
    gate = way_out.HostsGate(("h",), record=folder / "way.jsonl")
    return gate.record, lambda text: gate._note("h:443", True, why=text)


def _journal(folder):
    j = journal.Journal(folder, disk=AuditLog(folder.parent, folder.name).disk)
    return j.path, lambda text: j.start(text, "crew")


FILES = {
    "any": lambda d: (d / "x.jsonl", lambda text: jsonl.append(d / "x.jsonl", {"a": text})),
    "journal": _journal, "publishing": _publishing, "requests": _requests, "plan requests": _ledger,
    "way out": _way_out,
    "browser": lambda d: (d / "b.jsonl", lambda text: browser_relay.Record(d / "b.jsonl").add({"a": text})),
    "searches": lambda d: (d / search_service.LOG, lambda text: search_service.record(
        SimpleNamespace(log_path=d / "proxy.jsonl", run_id="r"), {"query": text})),
}


@pytest.mark.parametrize("name", FILES)
def test_a_full_disk_leaves_what_a_run_adds_to_whole(tmp_path, name):
    folder = tmp_path / "run"
    folder.mkdir()
    path, add = FILES[name](folder)
    add("one" * 30)
    before = path.read_bytes()
    with _full(path), contextlib.suppress(OSError):         # (Some records do without what cannot be written.)
        add("two" * 30)
    assert path.read_bytes() == before
    add("three" * 30)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert "one" * 30 in str(rows[-2]) and "three" * 30 in str(rows[-1])


# (What another program added behind half a line leaves it blank: added.rs.)
def test_a_blank_half_line_is_skipped(tmp_path):
    path = tmp_path / "x.jsonl"
    path.write_text('{"event": "a"}\n     {"event": "b"}\n       \n{"event": "c"}\n', encoding="utf-8")
    assert [r["event"] for r in jsonl.read_jsonl(path)] == ["a", "b", "c"]
    assert [r["event"] for r in jsonl.read_steps(path)] == ["a", "b", "c"]
    assert not jsonl.read_tolerant(path).damaged


# A plan's request that a crash cut off is not counted, and the next one is.
def test_a_request_after_one_cut_off_is_counted(tmp_path):
    path, add = _ledger(tmp_path)
    add("one")
    with path.open("ab") as f:
        f.write(b'{"ev": "sen')
    add("two")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3 and json.loads(lines[-1])["id"] == "two"
    fresh = request_ledger.Book(tmp_path)
    with fresh.tx():
        assert fresh._off == path.stat().st_size
