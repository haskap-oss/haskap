# tests/spending/test_caps_at_once.py
# Purpose: Requests sent at the same moment cannot pass a dollar cap together: a step's over its grants
#   (harness.runtime.proxy.ProxyState.cap) by more than one request's own cost, the day's on pay-per-use
#   keys (harness.runtime.key_spend_cap) at all, in one process or in two. One that has room but for what the
#   others may still cost waits for them, and goes when they cost less; it stops waiting when its run
#   ends, its grant is taken away or its client leaves. What a request was held at is given back whichever
#   way it ends, and when its process dies.
# Used by: pytest.

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.record.budget import Ledger
from harness.runtime import key_spend_cap as cap
from harness.runtime import private_json, proxy

ROOT = Path(__file__).resolve().parents[2]
MODEL, OUTPUT = "gpt-5.6-terra", 4000


@pytest.fixture(autouse=True)
def _fresh():
    shutil.rmtree(cap._day_dir(), ignore_errors=True)
    (private_json.config_dir() / cap.NAME).unlink(missing_ok=True)
    yield
    cap.save(None)


# The provider: answers with ``used`` output tokens, once ``go`` is set.
class Provider(ThreadingHTTPServer):
    daemon_threads, request_queue_size = True, 128

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Answer)
        self.seen, self.used, self.go, self.cut = [], OUTPUT, threading.Event(), False
        self.go.set()
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Answer(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        up = self.server
        up.seen.append(self.path)
        up.go.wait(60)
        self.send_response(200)
        if up.cut:
            # (A stream that ends in the middle.)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"id": "c", "choices": [{"index": 0, "delta": {"content": "w"}}]}\n\n')
            return
        out = json.dumps({"id": "c", "model": MODEL, "choices": [{"index": 0, "finish_reason": "stop", "message": {
            "role": "assistant", "content": "ok"}}], "usage": {
                "prompt_tokens": 10, "completion_tokens": up.used, "total_tokens": 10 + up.used}}).encode()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *_args):
        pass


# A run's ledger that lets nothing through until ``n`` requests have come to it, or half a second passed
# without: those that get this far are on their way together.
class Together(Ledger):
    def meet(self, n):
        self.n, self.all = n, threading.Condition()

    def reserve_request(self, **asked):
        with self.all:
            self.n -= 1
            self.all.notify_all()
            self.all.wait_for(lambda: self.n <= 0, 0.5)
        return super().reserve_request(**asked)


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.up, self.log = Provider(), tmp_path / "proxy.jsonl"
        monkeypatch.setitem(proxy.UPSTREAM, "openai", f"http://127.0.0.1:{self.up.server_address[1]}/v1")
        self.ledger = Together(run_usd_ceiling=100.0, stage_usd_ceilings={}, envelope_usd=100.0)
        self.ledger.meet(0)
        self.ledger.admit(call_id="c", stage="build", role="r", model="openai/" + MODEL)
        self.p = proxy.Proxy({"OPENAI_API_KEY": "sk-x"}, log_path=self.log, run_id="run",
                             ledger=self.ledger).start()
        self.token, self.grant = self.p.state.mint(role="r", call_id="c", adapter="openai", entry_id="e")

    def begin(self, stream=False):
        host, port = self.p.base_url.removeprefix("http://").split(":")
        s = socket.create_connection((host, int(port)), timeout=60)
        body = json.dumps({"model": MODEL, "max_tokens": OUTPUT, "stream": stream,
                           "messages": [{"role": "user", "content": "x"}]}).encode()
        s.sendall(f"POST /chat/completions HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {self.token}\r\n"
                  f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        return s

    # Returns: The answer on ``s``: its status, and its body.
    def end(self, s):
        said = b""
        with s:
            while more := s.recv(65536):
                said += more
        head, _, body = said.partition(b"\r\n\r\n")
        return int(head.split()[1]), body.decode()

    def ask(self, n=1, **named):
        return [self.end(s) for s in [self.begin(**named) for _ in range(n)]]

    def rows(self, name=""):
        log = self.log.with_name(name) if name else self.log
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def cost(self):
        return sum(r["calculated_usd"] or 0.0 for r in self.rows())

    # Returns: What one request costs at most.
    def worst(self):
        assert self.ask()[0][0] == 200
        time.sleep(0.05)
        self.p.state.calls.clear()
        shutil.rmtree(cap._day_dir(), ignore_errors=True)
        return self.rows()[-1]["reserved_usd"]

    # Waits until ``n`` requests reached the provider, and the others had time to.
    def reached(self, n):
        until = time.monotonic() + 20
        while len(self.up.seen) < n and time.monotonic() < until:
            time.sleep(0.01)
        time.sleep(0.3)
        return len(self.up.seen)


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    try:
        yield w
    finally:
        w.up.go.set()
        w.p.stop()
        w.up.shutdown()
        w.up.server_close()


def _held():
    try:
        return json.loads((cap._day_dir() / "in-flight.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


# Sets the cap called ``which`` to ``usd``.
def _set(world, which, usd):
    if which == "step":
        world.p.state.cap([world.grant], max_usd=usd, what="this limit")
    else:
        assert cap.save(usd)["ok"]


STEP, DAY = "this step's spending cap of", "the spending cap for pay-per-use keys"


# Each costs about the most it can: the cap has room for four of them.
@pytest.mark.parametrize(("which", "why"), [("step", STEP), ("day", DAY)])
def test_forty_at_once_do_not_pass_a_cap(world, which, why):
    worst = world.worst()
    most = round(worst * 4.5, 2)
    _set(world, which, most)
    world.ledger.meet(40)
    said = world.ask(40)
    ok = [s for s, _ in said if s == 200]
    assert all(why in body and "not sent" in body for status, body in said if status != 200)
    assert len(ok) == (5 if which == "step" else 4)
    # (A step's cap lets one request end past it, as one alone may.)
    assert world.cost() - world.rows()[0]["calculated_usd"] <= most + (worst if which == "step" else 0)
    assert not _held()


OTHER = """
import json, os, sys, threading, urllib.error, urllib.request
from harness.runtime import proxy

proxy.UPSTREAM["openai"] = sys.argv[1]
def ask():
    r = urllib.request.Request(p.base_url + "/chat/completions", sys.argv[2].encode(), {
        "Authorization": "Bearer " + token})
    try:
        codes.append(urllib.request.urlopen(r, timeout=60).status)
    except urllib.error.HTTPError as e:
        codes.append(e.code)

codes = []
with proxy.Proxy({"OPENAI_API_KEY": "sk-x"}) as p:
    token, _ = p.state.mint(role="r", call_id="c", adapter="openai", entry_id="e")
    print("ready", flush=True)
    sys.stdin.readline()
    all = [threading.Thread(target=ask) for _ in range(10)]
    [t.start() for t in all]
    [t.join() for t in all]
print(json.dumps(codes), flush=True)
"""


def test_two_processes_at_once_do_not_pass_the_days_cap(world):
    worst = world.worst()
    assert cap.save(round(worst * 4.5, 2))["ok"]
    body = json.dumps({"model": MODEL, "max_tokens": OUTPUT, "messages": [{"role": "user", "content": "x"}]})
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    world.up.go.clear()
    world.up.seen.clear()
    two = [subprocess.Popen([sys.executable, "-c", OTHER, proxy.UPSTREAM["openai"], body], cwd=ROOT, env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for _ in range(2)]
    try:
        for one in two:
            assert one.stdout.readline() == "ready\n"
        for one in two:
            one.stdin.write("go\n")
            one.stdin.flush()
        assert world.reached(4) == 4
        world.up.go.set()
        codes = Counter(c for one in two for c in json.loads(one.communicate(timeout=60)[0]))
    finally:
        for one in two:
            one.kill()
            one.wait()
    assert codes == {200: 4, 400: 16}
    assert cap.spent() <= cap.current()["usd_per_day"] and not _held()


@pytest.mark.parametrize("which", ["step", "day"])
def test_one_waits_for_the_others_and_goes_when_they_cost_less(world, which):
    worst = world.worst()
    _set(world, which, round(worst * 1.5, 3))
    world.up.used = 10
    world.up.go.clear()
    world.up.seen.clear()
    all = [world.begin() for _ in range(8)]
    # (The step's cap lets a second go: what the first is held at is under it.)
    first = 2 if which == "step" else 1
    assert world.reached(first) == first
    if which == "day":
        # What is held is not spent.
        assert cap.view()["spent_today"] == 0.0 and len(_held()) == 1
    world.up.go.set()
    assert [world.end(s)[0] for s in all] == [200] * 8
    waited = [r["waited_s"] for r in world.rows("requests.jsonl")][-8:]
    assert sum(w >= 0.25 for w in waited) == 8 - first
    assert not _held()


# The three ways a request that waits is not to be sent any more; its client's leaving is seen as the
# client is told nothing.
@pytest.mark.parametrize("which", ["step", "day"])
@pytest.mark.parametrize("how", ["stop", "revoke", "leave"])
def test_one_that_waits_stops_waiting(world, which, how):
    worst = world.worst()
    _set(world, which, round(worst * 0.9 if which == "step" else worst * 1.5, 3))
    world.up.go.clear()
    world.up.seen.clear()
    first = world.begin()
    assert world.reached(1) == 1
    second = world.begin()
    time.sleep(0.5)
    began = time.monotonic()
    if how == "stop":
        world.p.stop()
        assert time.monotonic() - began < 5
        assert "the run ended; not sent" in world.end(second)[1]
    elif how == "revoke":
        world.p.state.revoke_grant(world.grant)
        assert "grant revoked" in world.end(second)[1]
    else:
        second.close()
        while len(world.rows()) < 2 and time.monotonic() - began < 20:
            time.sleep(0.05)
        assert "its client left" in world.rows()[-1]["reason"]
    assert time.monotonic() - began < 5 and len(world.up.seen) == 1
    world.up.go.set()
    with contextlib.suppress(OSError, IndexError):
        world.end(first)
    until = time.monotonic() + 10
    while _held() and time.monotonic() < until:
        time.sleep(0.05)
    assert not _held()


def test_one_whose_entry_is_paused_does_not_go_while_it_is(world):
    worst = world.worst()
    assert cap.save(round(worst * 1.5, 3))["ok"]
    world.up.used = 10
    world.up.go.clear()
    world.up.seen.clear()
    all = [world.begin(), world.begin()]
    assert world.reached(1) == 1
    grant = world.p.state.grant_for(world.token)
    grant.held = True
    time.sleep(0.6)
    world.up.go.set()
    time.sleep(0.6)
    assert len(world.up.seen) == 1
    grant.held = False
    assert [world.end(s)[0] for s in all] == [200, 200]


def test_a_stream_that_is_cut_gives_its_hold_back(world):
    assert cap.save(1.0)["ok"]
    world.up.cut = True
    world.ask(stream=True)
    until = time.monotonic() + 10
    while _held() and time.monotonic() < until:
        time.sleep(0.05)
    assert not _held()
    # (What it was billed is not known, so it is counted as it was reserved.)
    assert cap.spent() == pytest.approx(world.rows()[-1]["reserved_usd"], abs=1e-5)


def test_what_a_process_that_ended_held_is_let_go_of():
    assert cap.save(1.0)["ok"]
    script = ("import sys; from harness.runtime import key_spend_cap as c; print(c.hold(0.9)[1] or 'held', "
              "flush=True); sys.stdin.readline()")
    other = subprocess.Popen([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)},
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline() == "held\n"
        asked = []
        held, why = cap.hold(0.5, stop=lambda: asked.append(1) or ("enough" if len(asked) == 3 else ""))
        assert (held, why) == (None, "enough")
    finally:
        other.kill()
        other.wait()
    held, why = cap.hold(0.5)
    assert held and why == "" and cap.spent() == 0.0
    cap.settle(held, 0.4)
    cap.settle(held, 0.4)       # (Once only.)
    assert cap.spent() == pytest.approx(0.4) and not _held()


# Refused while nothing can be told of the requests on their way, until the cap is saved again.
def test_requests_on_their_way_that_cannot_be_read_refuse_until_the_cap_is_saved_again():
    assert cap.save(1.0)["ok"]
    cap._day_dir().mkdir(parents=True, exist_ok=True)
    (cap._day_dir() / "in-flight.json").write_text("{not json", encoding="utf-8")
    assert "could not be read" in cap.hold(0.1)[1]
    assert cap.save(1.0)["ok"]
    held, why = cap.hold(0.1)
    assert held and why == ""
    cap.settle(held, 0.0)


# Without a cap a request writes its cost into the day once, and nothing else of the cap's.
def test_without_a_cap_a_request_writes_once(world, monkeypatch):
    written = []
    real = private_json.write_json
    monkeypatch.setattr(private_json, "write_json", lambda path, doc: written.append(path.name) or real(path, doc))
    assert world.ask()[0][0] == 200
    assert written == [f"{cap._today()}.json"]


# Requests of one process that hold or settle at once share the writes, each of which waits for the disk; none
# goes on before what it holds or cost is safe there, and together they never pass the cap.
def test_requests_at_once_share_the_writes(monkeypatch):
    assert cap.save(3.0)["ok"]
    real, written, wrong = os.fsync, [], []

    def slow(fd: int) -> None:
        time.sleep(0.02)
        real(fd)
        written.append(1)

    monkeypatch.setattr(os, "fsync", slow)
    lock, spent = threading.Lock(), [0.0]

    def ask() -> None:
        held, why = cap.hold(0.25)
        there = _held()
        with lock:
            if why or held not in there or cap.spent() + sum(h["usd"] for h in there.values()) > 3.0 + 1e-9:
                wrong.append((held, why))
        cap.settle(held, 0.1)
        with lock:
            spent[0] += 0.1
            if cap.spent() < spent[0] - 1e-9 or held in _held():
                wrong.append(held)

    threads = [threading.Thread(target=ask) for _ in range(24)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not wrong and cap.spent() == pytest.approx(2.4) and not _held()
    assert json.loads((cap._day_dir() / f"{cap._today()}.json").read_text(encoding="utf-8"))["requests"] == 24
    assert len(written) < 48            # one after another they are 72


# A round tells each thread its own; where it breaks off, the thread that made it gets the error itself and the
# others an OSError; changes at another place are made in a round of their own.
def test_a_round_that_breaks_off_leaves_nobody_waiting():
    from harness.platform import native

    rounds, got, first = native.part("rounds").Rounds(), {}, threading.Event()

    def make(changes: list) -> list:
        if "first" in changes:
            first.set()
            time.sleep(0.3)
        if "bad" in changes:
            raise KeyError("bad")
        return [(c, len(changes)) for c in changes]

    def change(place: str, what: str) -> None:
        try:
            got[what] = rounds.change(place, what, make)
        except Exception as e:  # noqa: BLE001 - whichever it is is what is looked at
            got[what] = type(e)

    threads = [threading.Thread(target=change, args=a) for a in (
        ("here", "first"), ("here", "bad"), ("here", "b"), ("here", "c"), ("there", "d"), ("there", "e"))]
    threads[0].start()
    assert first.wait(10)
    for t in threads[1:]:
        t.start()
    for t in threads:
        t.join(10)
        assert not t.is_alive()
    assert got["first"] == ("first", 1) and got["d"] == ("d", 2) and got["e"] == ("e", 2)
    assert sorted(got[w].__name__ for w in ("bad", "b", "c")) == ["KeyError", "OSError", "OSError"]
    assert rounds.change("here", "again", make) == ("again", 1)
