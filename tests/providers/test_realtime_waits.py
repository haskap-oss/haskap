# tests/providers/test_realtime_waits.py
# Purpose: Each response of a Realtime session (harness.runtime.realtime.Session) is a request of its own under its
#   step's cap, the day's cap on keys and the run's spending limit, and while one waits for room the session
#   goes on: audio and every other message pass in their order; a cancel, the client's leaving or its grant's end
#   ends the wait, with nothing left held. One the server began is cancelled, and asked for again once there is room.
#   Once a cap is spent OpenAI is told to begin none by itself, the person is told once, and it is undone with room.
# Used by: pytest.
#
# Nothing is called or billed: OpenAI is a stand-in websocket on loopback, which says what the test tells it to.

from __future__ import annotations

import base64
import contextlib
import json
import shutil
import socket
import threading
import time

import pytest

from harness.record.budget import Ledger
from harness.runtime import key_spend_cap as cap
from harness.runtime import private_json, proxy
from harness.runtime import realtime as rt
from harness.subscription import request_limit

MODEL = "gpt-realtime-2.1-mini"
USAGE = {"total_tokens": 1300, "input_tokens": 300, "output_tokens": 1000,
         "input_token_details": {"text_tokens": 300, "audio_tokens": 0, "cached_tokens": 0},
         "output_token_details": {"text_tokens": 40, "audio_tokens": 960}}
COST = rt.cost(rt.price_of(MODEL), USAGE)
WORST = rt.Meter(MODEL, rt.price_of(MODEL)).worst(4096)
AUDIO = base64.b64encode(bytes(48_000)).decode()        # a second of it


# Returns: Whether ``what`` came true within ``seconds``.
def soon(what, seconds=10.0):
    end = time.monotonic() + seconds
    while not what():
        if time.monotonic() > end:
            return False
        time.sleep(0.01)
    return True


# One side of a websocket whose messages are kept as they come.
class Side:
    def __init__(self, sock, f, mask):
        self.sock, self.f, self.mask, self.got = sock, f, mask, []
        self.ended = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        with contextlib.suppress(EOFError, OSError, ValueError):
            while True:
                op, data = rt.read_message(self.f)
                if op == rt.TEXT:
                    self.got.append(json.loads(data))
        self.ended.set()

    def say(self, kind, **more):
        self.sock.sendall(rt.frame(rt.TEXT, json.dumps({"type": kind, **more}).encode(), self.mask))

    def kinds(self):
        return [e["type"] for e in self.got]

    # Returns: The ``n``th message of ``kind``, once it is there.
    def nth(self, kind, n=1):
        assert soon(lambda: self.kinds().count(kind) >= n), (kind, n, self.kinds())
        return [e for e in self.got if e["type"] == kind][n - 1]

    def leave(self):
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()


class World:
    def __init__(self, tmp_path, monkeypatch, usd=50.0):
        self.srv = socket.create_server(("127.0.0.1", 0))
        monkeypatch.setitem(proxy.UPSTREAM, "openai", f"http://127.0.0.1:{self.srv.getsockname()[1]}/v1")
        self.ledger = Ledger(run_usd_ceiling=usd, stage_usd_ceilings={}, envelope_usd=usd)
        self.ledger.admit(call_id="c", stage="build", role="r", model="openai/gpt-5.6-terra")
        self.log = tmp_path / "proxy.jsonl"
        self.p = proxy.Proxy({"OPENAI_API_KEY": "sk-standin-never-real"}, log_path=self.log, run_id="run",
                             ledger=self.ledger).start()
        self.state = self.p.state
        self.token, self.grant = self.state.mint(role="r", call_id="c", adapter="openai", entry_id="e")
        self.sides = []

    # Opens a session: ``self.me`` is the client's side of it, ``self.up`` OpenAI's.
    def open(self):
        host, port = self.p.base_url.removeprefix("http://").split(":")
        s = socket.create_connection((host, int(port)), timeout=30)
        s.sendall((f"GET /realtime?model={MODEL} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {self.token}\r\n"
                   "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                   "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n").encode())
        self.srv.settimeout(20)
        conn, _ = self.srv.accept()
        conn.settimeout(None)
        f = conn.makefile("rb")
        fields = {k.lower(): v.strip() for k, _, v in (
            ln.decode().partition(":") for ln in iter(f.readline, b"\r\n"))}
        conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: "
                      f"{rt.accept_key(fields['sec-websocket-key'])}\r\n\r\n").encode())
        g = s.makefile("rb")
        assert b" 101 " in g.readline()
        while g.readline() != b"\r\n":
            pass
        s.settimeout(None)
        self.up, self.me = Side(conn, f, False), Side(s, g, True)
        self.sides += [self.up, self.me]

    # The client asks for its ``n``th response, and OpenAI begins it.
    def begin(self, n):
        self.me.say("response.create")
        self.up.nth("response.create", n)
        self.up.say("response.created", response={"id": f"resp_{n}"})
        self.me.nth("response.created", n)

    def done(self, rid, usage=USAGE):
        self.up.say("response.done", response={"id": rid, "status": "completed", "usage": usage})
        assert soon(lambda: any(e["type"] == "response.done" and e["response"]["id"] == rid for e in self.me.got))

    # A response is asked for that has to wait: the session is seen to go on, and it not to be sent.
    def waits(self, sent):
        self.me.say("response.create")
        self.me.say("input_audio_buffer.append", audio=AUDIO)
        self.up.nth("input_audio_buffer.append")
        time.sleep(0.4)
        assert self.up.kinds().count("response.create") == sent

    def rows(self, name="proxy.jsonl"):
        f = self.log.with_name(name)
        return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []

    # Returns: Whether nothing is held or counted for a response that was not sent.
    def nothing_held(self):
        return not in_flight() and not self.ledger.inflight and request_limit.STATE.book.spent == len(self.rows())

    def close(self):
        for s in self.sides:
            s.leave()
        self.p.stop()
        self.srv.close()


def in_flight():
    f = cap._day_dir() / cap.IN_FLIGHT
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


@pytest.fixture
def world(tmp_path, monkeypatch):
    shutil.rmtree(cap._day_dir(), ignore_errors=True)
    (private_json.config_dir() / cap.NAME).unlink(missing_ok=True)
    monkeypatch.setattr(request_limit, "STATE", request_limit._State())
    w = World(tmp_path, monkeypatch)
    yield w
    w.close()
    cap.save(None)


# The day's cap with room for one response and a half, and another request's hold that leaves it none.
def full_day():
    assert cap.save(round(WORST * 1.5, 2))["ok"]
    held, why = cap.hold(WORST, False)
    assert held and not why
    return held


# One that has no room but for what the first is held at waits, and goes when that cost less; once the step's
# money is spent the next is refused, in the words of any request.
def test_each_response_is_held_under_its_steps_cap(world):
    world.state.cap([world.grant], max_usd=0.03)
    world.open()
    world.begin(1)
    world.waits(1)
    world.done("resp_1")
    world.up.nth("response.create", 2)
    world.up.say("response.created", response={"id": "resp_2"})
    world.done("resp_2")
    world.me.say("response.create")
    said = world.me.nth("error")["error"]["message"]
    assert said == "this step's spending cap of $0.03 is reached; not sent; the response was not started"
    assert world.up.kinds().count("response.create") == 2 and soon(world.nothing_held)


def test_each_response_counts_as_a_request_of_its_step(world):
    world.state.cap([world.grant], max_requests=2)
    world.open()
    for n in (1, 2):
        world.begin(n)
        world.done(f"resp_{n}")
    world.me.say("response.create")
    assert "of 2 model requests is reached; not sent" in world.me.nth("error")["error"]["message"]
    assert world.up.kinds().count("response.create") == 2


# A session that ends in the middle of a response leaves what that may have cost on its step's account.
def test_a_response_cut_off_counts_at_its_most(world):
    world.state.cap([world.grant], max_usd=0.03)
    world.open()
    world.begin(1)
    world.me.leave()
    assert soon(lambda: world.rows())
    assert world.rows()[0]["usage_unknown"] and world.rows()[0]["reserved_usd"] == pytest.approx(WORST, abs=1e-5)
    assert "spending cap of $0.03 is reached" in world.state.cap_refusal(world.state.grant_for(world.token))


@pytest.mark.parametrize("what", ["day", "run"])
def test_the_session_goes_on_while_a_response_waits(world, what):
    if what == "day":
        held = full_day()
    else:
        _n, _usd, why, _s = world.ledger.reserve_request(
            call_id="c", request_id="other", input_usd=50.0 - WORST / 2, output_rate=0.0, requested=1, minimum=1)
        assert not why
    world.open()
    world.waits(0)
    for n in range(5):
        world.me.say("conversation.item.create", item={"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": str(n)}]})
        world.me.say("input_audio_buffer.append", audio=AUDIO)
    world.me.say("session.update", session={"instructions": "Be brief."})
    world.up.say("session.updated")
    world.up.nth("session.update")
    world.me.nth("session.updated")
    assert world.up.kinds() == ["input_audio_buffer.append", *["conversation.item.create",
                                "input_audio_buffer.append"] * 5, "session.update"]
    assert [e["item"]["content"][0]["text"] for e in world.up.got if "item" in e] == list("01234")
    if what == "day":
        cap.settle(held, 0.0)
    else:
        world.ledger.request_done("c", "other", 0.0)
    world.up.nth("response.create")
    # (Held for the conversation as it is when it is sent, with all that was said while it waited.)
    row = world.rows("requests.jsonl")[-1]
    assert row["bound_usd"] > WORST + 6 * 20 * 1e-5 and row["waited_s"] >= 0.4
    world.up.say("response.created", response={"id": "resp_1"})
    world.done("resp_1")
    assert soon(world.nothing_held) and cap.spent() == pytest.approx(COST, abs=1e-5)


def test_a_cancel_ends_the_wait(world):
    held = full_day()
    world.open()
    world.waits(0)
    world.me.say("response.cancel")
    world.me.say("input_audio_buffer.commit")
    assert "cancelled while it waited" in world.me.nth("error")["error"]["message"]
    world.up.nth("input_audio_buffer.commit")
    assert world.up.kinds()[-2:] == ["response.cancel", "input_audio_buffer.commit"]
    cap.settle(held, 0.0)
    time.sleep(0.6)
    assert "response.create" not in world.up.kinds()
    assert soon(world.nothing_held) and not world.ledger.refused_calls
    # The line is as good as before.
    world.begin(1)


@pytest.mark.parametrize("how", ["leaves", "revoked"])
def test_the_wait_ends_with_the_client_or_its_grant(world, how):
    held = full_day()
    world.open()
    world.waits(0)
    if how == "leaves":
        world.me.leave()
        assert world.up.ended.wait(5)
    else:
        world.state.revoke_grant(world.grant)
        assert "grant revoked" in world.me.nth("error")["error"]["message"]
    cap.settle(held, 0.0)
    time.sleep(0.4)
    assert "response.create" not in world.up.kinds() and soon(world.nothing_held)


# The session's settings as OpenAI tells them, in the interface's two forms.
def settings(turns, flat):
    return {"turn_detection": turns} if flat else {"type": "realtime", "audio": {"input": {"turn_detection": turns}}}


def turns_of(event):
    session = event["session"]
    return session["turn_detection"] if "turn_detection" in session else session["audio"]["input"]["turn_detection"]


TURNS = {"type": "server_vad", "threshold": 0.4, "create_response": True, "interrupt_response": True}


# Once the cap is spent OpenAI begins no response by itself: else each time the person has spoken would cost something
# before it is cancelled. The person is told once, is heard throughout, and is answered again once there is room.
@pytest.mark.parametrize("flat", [False, True])
@pytest.mark.parametrize("what", ["day", "step", "run"])
def test_a_spent_cap_stops_what_openai_begins_by_itself(world, what, flat):
    raised = {"day": lambda usd: cap.save(usd),
              "step": lambda usd: world.state.cap([world.grant], max_usd=usd),
              "run": lambda usd: setattr(world.ledger, "envelope_usd", usd)}[what]
    raised(0.10 if what != "step" else 0.01)
    world.open()
    world.up.say("session.created", session=settings(TURNS, flat))
    world.me.nth("session.created")
    world.up.say("response.created", response={"id": "own"})
    world.done("own")
    # (It was allowed: there was room for it. With its cost there is none.)
    asked = world.up.nth("session.update")
    assert turns_of(asked) == {**TURNS, "create_response": False}
    assert ("audio" in asked["session"]) != flat
    said = world.me.nth("error")["error"]["message"]
    assert "what you say is still heard" in said and {"day": "keys ($0.10 a day)", "step": "cap of $0.01 is reached",
                                                      "run": "of the $0.10 allowance"}[what] in said
    # The client is shown, and may change, what it asked for.
    world.up.say("session.updated", session=settings(turns_of(asked), flat))
    assert turns_of(world.me.nth("session.updated")) == TURNS
    world.me.say("session.update", session=settings({**TURNS, "threshold": 0.6}, flat))
    assert turns_of(world.up.nth("session.update", 2)) == {**TURNS, "threshold": 0.6, "create_response": False}
    # One begun before it was heard, and what is said meanwhile.
    world.up.say("response.created", response={"id": "late"})
    assert world.up.nth("response.cancel")["response_id"] == "late"
    world.me.say("input_audio_buffer.append", audio=AUDIO)
    world.up.nth("input_audio_buffer.append")
    for kind in ("input_audio_buffer.speech_started", "input_audio_buffer.committed",
                 "conversation.item.input_audio_transcription.completed"):
        world.up.say(kind)
        world.me.nth(kind)
    assert world.up.kinds().count("session.update") == 2 and "response.create" not in world.up.kinds()
    assert world.me.kinds().count("error") == 1
    raised(20.0)
    world.up.say("input_audio_buffer.committed")
    assert turns_of(world.up.nth("session.update", 3)) == {**TURNS, "threshold": 0.6}
    world.up.nth("response.create")
    world.up.say("response.created", response={"id": "resp_1"})
    world.done("resp_1")
    assert world.me.kinds().count("error") == 1


# A session opened with nothing left to spend, and one whose client answers by itself.
@pytest.mark.parametrize("by_itself", [True, False])
def test_a_session_begun_with_the_cap_spent(world, by_itself):
    cap.save(0.05)
    world.open()
    world.up.say("session.created", session=settings({**TURNS, "create_response": by_itself}, False))
    world.me.nth("session.created")
    if by_itself:
        world.up.nth("session.update")
        world.me.nth("error")
    else:
        time.sleep(0.2)
        assert world.up.kinds() == [] and "error" not in world.me.kinds()


# Turn detection: the server begins the answer to what a person said. Without room it is cancelled, charged what it
# cost until then, and asked for again once there is room; not when the person speaks again before that.
@pytest.mark.parametrize("speaks", [False, True])
def test_the_servers_own_response_is_asked_for_again(world, speaks):
    held = full_day()
    world.open()
    world.up.say("session.created", session=settings(TURNS, False))
    world.up.say("response.created", response={"id": "own"})
    assert world.up.nth("response.cancel")["response_id"] == "own"
    begun = {**USAGE, "output_tokens": 0, "output_token_details": {}}
    world.up.say("response.done", response={"id": "own", "status": "cancelled", "usage": begun})
    world.me.nth("response.done")
    world.me.say("input_audio_buffer.append", audio=AUDIO)
    world.up.nth("input_audio_buffer.append")
    if speaks:
        world.up.say("input_audio_buffer.speech_started")
        world.me.nth("input_audio_buffer.speech_started")
    time.sleep(0.4)
    assert "response.create" not in world.up.kinds() and "error" not in world.me.kinds()
    cap.settle(held, 0.0)
    if speaks:
        time.sleep(0.6)
        assert "response.create" not in world.up.kinds()
    else:
        assert world.up.nth("response.create")["response"]["max_output_tokens"] == 4096
        world.up.say("response.created", response={"id": "resp_1"})
        world.done("resp_1")
    want = rt.cost(rt.price_of(MODEL), begun) + (0 if speaks else COST)
    assert soon(world.nothing_held) and cap.spent() == pytest.approx(want, abs=1e-5)
    assert "session.update" not in world.up.kinds()         # (The cap is not spent, only held.)


# One OpenAI does not start (it says so) is held no longer: else the next would wait for it as long as the session is.
def test_a_response_openai_refuses_is_let_go_of(world):
    assert cap.save(round(WORST * 1.5, 2))["ok"]
    world.open()
    world.begin(1)
    world.me.say("response.create", event_id="mine")
    world.done("resp_1")
    asked = world.up.nth("response.create", 2)
    assert asked["event_id"] == "mine"
    world.up.say("error", error={"type": "invalid_request_error", "event_id": "mine", "message": "no"})
    assert world.me.nth("error")["error"]["event_id"] == "mine"
    assert soon(world.nothing_held)
    world.me.say("response.create")
    world.up.nth("response.create", 3)
