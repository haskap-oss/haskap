# tests/providers/test_requests_share_a_flush.py
# Purpose: Before the proxy sends a request, its line is safe on the disk (requests.jsonl); requests that wait
#   for that at the same time share one flush, and meanwhile the proxy goes on with everything else.
# Used by: pytest.

from __future__ import annotations

import json
import os
import threading
import time

import pytest

from harness.runtime import proxy


# A disk whose flush takes a moment. ``.lines``: how many of the log's lines each flush that has ended made safe.
class _Slow:
    def __init__(self, log, seconds: float):
        self.log, self.seconds, self.lines, self.begun = log, seconds, [], threading.Event()
        self.real = os.fsync

    def __call__(self, fd: int) -> None:
        there = self.log.read_bytes().count(b"\n")
        self.begun.set()
        time.sleep(self.seconds)
        self.real(fd)
        self.lines.append(there)


@pytest.fixture
def slow(tmp_path, monkeypatch):
    disk = _Slow(tmp_path / proxy.REQUESTS_FILE, 0.05)
    monkeypatch.setattr(os, "fsync", disk)
    return disk


def _state(tmp_path) -> proxy.ProxyState:
    return proxy.ProxyState({}, tmp_path / "proxy.jsonl", run_id="r")


def test_requests_at_once_share_a_flush_and_none_goes_before_its_own_line_is_safe(tmp_path, slow):
    state, early = _state(tmp_path), []

    def send(i: int) -> None:
        for n in range(3):
            state.record_sent({"request_id": f"{i}-{n}"})
            rows = [json.loads(x)["request_id"] for x in slow.log.read_text(encoding="utf-8").splitlines()]
            if rows.index(f"{i}-{n}") >= max(slow.lines, default=0):
                early.append((i, n))

    threads = [threading.Thread(target=send, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not early and max(slow.lines) == 48
    assert len(slow.lines) < 16         # one for each would be 48
    state.close_logs()


def test_the_proxy_goes_on_while_a_line_is_flushed(tmp_path, slow):
    slow.seconds = 1.0
    state = _state(tmp_path)
    sending = threading.Thread(target=state.record_sent, args=({"request_id": "a"},))
    sending.start()
    assert slow.begun.wait(10)
    token, _ = state.mint(role="r")
    assert state.grant_for(token) is not None
    assert not slow.lines               # (The flush is still going on.)
    sending.join()
    assert slow.lines == [1]


# Closing the logs waits for the flush in progress, never closes the file under it, and leaves every line safe.
def test_closing_while_requests_are_written(tmp_path, slow):
    state = _state(tmp_path)
    slow.seconds = 0.01
    failed = []
    real = slow.real

    def told(fd: int) -> None:
        try:
            real(fd)
        except OSError as e:
            failed.append(e)

    slow.real = told
    over = threading.Event()

    def send() -> None:
        while not over.is_set():
            state.record_sent({"request_id": "x"})

    threads = [threading.Thread(target=send) for _ in range(6)]
    for t in threads:
        t.start()
    for _ in range(30):
        time.sleep(0.01)
        state.close_logs()
    over.set()
    for t in threads:
        t.join()
    state.close_logs()
    assert not failed and max(slow.lines) == slow.log.read_bytes().count(b"\n")


# A disk that refuses the flush stops no request, as before.
def test_a_flush_that_is_refused_is_let_pass(tmp_path, monkeypatch):
    def full(_fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    state = _state(tmp_path)
    state.record_sent({"request_id": "a"})
    state.record_sent({"request_id": "b"})
    state.close_logs()
    assert (tmp_path / proxy.REQUESTS_FILE).read_text(encoding="utf-8").count("\n") == 2
