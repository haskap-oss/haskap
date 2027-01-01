# tests/entries/test_jcode_keys.py
# Purpose: Tests the talk key read from the keyboard itself (adapters/jcode_adapter/keys.py) by jcode's own rules:
#   what is a hold, a tap and a shortcut of the person's for the Copilot key, Fn and Right Shift; that the kernel
#   is asked for no other key; and that a hold ends with its keyboard. The keys are bytes from a pipe: no
#   keyboard is opened.
# Used by: pytest.

from __future__ import annotations

import os
import struct
import threading
import time

import pytest

from adapters.jcode_adapter import keys

A, SPACE, VOLUME = 30, 57, 115


# A clock the test moves.
class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


# What ``choice`` makes of ``steps``: (key, value), or a number of seconds that go by (looked at each 0.04 s).
def play(choice: str, *steps, held=()) -> list[str]:
    clock = Clock()
    holds, out = keys.Holds(choice, clock), []
    holds.begin(bytes(keys._bitmap(held)))
    for step in steps:
        if isinstance(step, tuple):
            out.append(holds.take(keys.KEY_EVENT, *step))
            continue
        end = clock.now + step
        while clock.now < end:
            clock.now = min(end, clock.now + 0.04)
            out.append(holds.tick())
    return [x for x in out if x]


META, SHIFT = keys.META[0], keys.LEFT_SHIFT
COPILOT = ((META, 1), (SHIFT, 1), (keys.F23, 1))
GONE = ((keys.F23, 0), (SHIFT, 0), (META, 0))


@pytest.mark.parametrize("choice,steps,want", [
    # The Copilot key sends Meta, Shift and F23 at once, held for as long as it is.
    ("copilot", (*COPILOT, 2.0, *GONE), ["down", "up"]),
    ("copilot", ((keys.ASSISTANT, 1), 1.0, (keys.ASSISTANT, 0)), ["down", "up"]),
    # F23 alone, with Ctrl, or with a Shift of the person's own first, is another shortcut.
    ("copilot", ((keys.F23, 1), 1.0, (keys.F23, 0)), []),
    ("copilot", ((29, 1), *COPILOT, 1.0, *GONE), []),
    ("copilot", ((SHIFT, 1), (META, 1), (keys.F23, 1), 1.0, *GONE), []),
    ("copilot", ((keys.RIGHT_SHIFT, 1), *COPILOT, 1.0, *GONE), []),
    # Two minutes at most.
    ("copilot", (*COPILOT, 130.0, *GONE), ["down", "off"]),
    # Fn and Right Shift count once held for a moment; let go before, they are a tap.
    ("fn", ((keys.FN, 1), 0.5, (keys.FN, 0)), ["down", "up"]),
    ("fn", ((keys.FN, 1), 0.1, (keys.FN, 0)), ["tap"]),
    ("rightshift", ((keys.RIGHT_SHIFT, 1), 0.5, (keys.RIGHT_SHIFT, 0)), ["down", "up"]),
    # Another key meanwhile makes it a shortcut, or a capital: before it counts, nothing; after, it ends.
    ("fn", ((keys.FN, 1), 0.1, (VOLUME, 1), 1.0, (keys.FN, 0)), []),
    ("fn", ((keys.FN, 1), 0.5, (VOLUME, 1), 1.0, (keys.FN, 0)), ["down", "off"]),
    ("rightshift", ((keys.RIGHT_SHIFT, 1), 0.1, (A, 1), (A, 0), 1.0, (keys.RIGHT_SHIFT, 0)), []),
    ("rightshift", ((keys.RIGHT_SHIFT, 1), 0.5, (A, 1), (keys.RIGHT_SHIFT, 0)), ["down", "off"]),
    # With a modifier already down it is a shortcut from the start.
    ("rightshift", ((29, 1), (keys.RIGHT_SHIFT, 1), 1.0, (keys.RIGHT_SHIFT, 0)), []),
])
def test_what_is_a_hold_a_tap_or_a_shortcut(choice, steps, want):
    assert play(choice, *steps) == want


def test_a_key_held_since_before_is_no_press():
    assert play("copilot", (keys.F23, 1), 1.0, held=(META, SHIFT, keys.F23)) == []


# The kernel hands over the keys that matter alone: no letter, digit or space for the Copilot key and Fn. Right
# Shift needs to know that any key was pressed, and keeps none.
def test_no_other_key_is_asked_for_or_kept():
    typed = (*range(2, 12), *range(16, 26), *range(30, 39), *range(44, 51), SPACE, 28)
    assert not {*typed} & {*keys.COPILOT} and not {*typed} & keys._spoils(keys.FN)
    assert {*typed} <= keys._spoils(keys.RIGHT_SHIFT)
    holds = keys.Holds("rightshift", clock := Clock())
    holds.take(keys.KEY_EVENT, keys.RIGHT_SHIFT, 1)
    clock.now += 1
    holds.tick()
    assert holds.take(keys.KEY_EVENT, A, 1) == "off"
    assert A not in holds.down and not any(v == A for k, v in vars(holds).items() if k not in ("spoils", "presses"))


# One keyboard of bytes, as the kernel writes them.
class Board:
    boards: dict = {}  # noqa: RUF012

    def __init__(self, at, choice) -> None:
        if at not in Board.boards:
            raise OSError("unplugged")
        self.fd, self.choice = os.dup(Board.boards[at]), choice
        os.set_blocking(self.fd, False)
        self.holds = keys.Holds(choice)

    def read(self):
        return keys.read(self.fd, self.holds, lambda: bytes(keys.BITS))

    def close(self):
        os.close(self.fd)


@pytest.fixture
def listener(monkeypatch):
    r, w = os.pipe()
    Board.boards = {"/k": r}
    monkeypatch.setattr(keys, "Keyboard", Board)
    got, states, came = [], [], threading.Event()

    def on_key(what):
        got.append(what)
        came.set()

    listens = keys.Listener(["/k"], "fn", on_key, states.append)

    def send(*events):
        for kind, code, value in events:
            os.write(w, keys.EVENT.pack(0, 0, kind, code, value))

    def wait(n):
        end = time.monotonic() + 5
        while len(got) < n and time.monotonic() < end:
            came.wait(0.05)
        return got

    yield listens, send, wait, states, lambda: os.close(w)
    listens.close()
    os.close(r)


def test_it_listens_until_it_is_closed(listener):
    listens, send, wait, states, _unplug = listener
    send((keys.KEY_EVENT, keys.FN, 1))
    assert wait(1) == ["down"]
    send((keys.KEY_EVENT, keys.FN, 0))
    assert wait(2) == ["down", "up"] and states == ["on"]
    send((keys.KEY_EVENT, keys.FN, 1))
    wait(3)
    # (Closed while it is held, the hold ends.)
    listens.close()
    assert wait(4) == ["down", "up", "down", "off"]
    assert not listens._thread.is_alive()


def test_a_keyboard_that_goes_ends_its_hold(listener):
    _listens, send, wait, states, unplug = listener
    send((keys.KEY_EVENT, keys.FN, 1))
    wait(1)
    Board.boards = {}
    unplug()
    assert wait(2) == ["down", "off"]
    end = time.monotonic() + 5
    while states[-1] != "away" and time.monotonic() < end:
        time.sleep(0.02)
    assert states == ["on", "away"]


# Events the kernel had to drop: what is down is read anew, and a hold that is over ends.
def test_lost_events_end_a_hold(listener):
    _listens, send, wait, _states, _unplug = listener
    send((keys.KEY_EVENT, keys.FN, 1))
    wait(1)
    send((keys.SYN, keys.DROPPED, 0), (keys.KEY_EVENT, 1, 1))
    assert wait(2) == ["down", "off"]


def test_which_keyboards_can_be_chosen(tmp_path, monkeypatch):
    place = tmp_path / "by-id"
    place.mkdir()
    for name in ("usb-A-event-kbd", "usb-A-event-mouse"):
        (place / name).symlink_to(tmp_path / name)
    monkeypatch.setattr(keys, "PLACES", (str(place), str(tmp_path / "none")))
    monkeypatch.setattr(keys.Path, "read_text", lambda self, *a: "A keyboard\n")
    assert keys.keyboards() == [{"id": f"{place}/usb-A-event-kbd", "name": "A keyboard"}]
    for at, well in (("/dev/input/by-id/usb-A-event-kbd", True), ("/dev/input/event3", False), ("/etc/passwd", False),
                     ("/dev/input/by-id/../../x-event-kbd", False), (None, False)):
        assert keys.chosen_well(at) is well, at
    assert not keys.may_read([]) and not keys.may_read(["/dev/input/by-id/none-event-kbd"])


# A file that is no keyboard is not read.
def test_only_a_keyboard_is_opened(tmp_path):
    (tmp_path / "f").write_bytes(b"x")
    with pytest.raises((OSError, ValueError)):
        keys.Keyboard(str(tmp_path / "f"), "fn")
    with pytest.raises((OSError, ValueError)):
        keys.Keyboard("/dev/null", "fn")


def test_its_events_are_the_kernels():
    assert keys.EVENT.size == struct.calcsize("@llHHi") and keys.SET_MASK == 0x40104593 and keys.SET_CLOCK == 0x400445a0
