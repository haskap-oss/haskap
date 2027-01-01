# adapters/jcode_adapter/keys.py
# Purpose: The talk key read from the keyboard itself, as `jcode companion` reads it
#   (crates/jcode-voice/src/global/hotkey.rs, whose keys, times and rules these are): the Copilot key, or a bare
#   Fn or Right Shift, which no desktop gives an app as a shortcut. It reads only the keyboards the
#   person chose. The kernel is asked first to hand over nothing but the keys that matter, so no other
#   key is read for the Copilot key; for Fn and Right Shift another key's press is read as "another
#   key", which makes the hold a shortcut of the person's and ends it: which key it was is neither
#   kept nor said. It reads for nobody but this listener, takes no key from any program, and ends the hold
#   when anything is unclear.
#   Reading a keyboard takes a right the person gives their account themselves (the group "input"), with which
#   every program of theirs could read every key: Haskap says so, and neither asks for it nor changes it.
# Used by: adapters/jcode_adapter/desktop.py, tests/entries/test_jcode_keys.py.

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import select
import stat
import struct
import threading
import time
from pathlib import Path

F23, ASSISTANT, FN, RIGHT_SHIFT, LEFT_SHIFT = 193, 0x247, 464, 54, 42
META, OTHERS = (125, 126), (29, 97, 56, 100)
MODIFIERS = (LEFT_SHIFT, RIGHT_SHIFT, *META, *OTHERS)
COPILOT = (F23, ASSISTANT, *MODIFIERS)
# The keys Fn goes with on laptops (the F row, sound, screen, moving about): no letter or digit.
WITH_FN = (1, *range(59, 69), 87, 88, 98, 99, *range(102, 109), *range(109, 112), 113, 114, 115, 119, 140, 148, 152,
           *range(163, 167), 210, 224, 225, *range(227, 231), 236, 248, 431)
# The names of the keys a person may choose.
CHOICES = {"copilot": 0, "fn": FN, "rightshift": RIGHT_SHIFT}
BITS = 96                                   # bytes of a bitmap of keys
EVENT = struct.Struct("@llHHi")             # input_event
SYN, KEY_EVENT, DROPPED = 0, 1, 3
# A bare key counts as held after this; a repeat after a silence of STUCK is a new press of a key whose letting go
# was lost; a key that repeated and then is silent for LOST was let go; and no hold is longer than LONGEST.
ARM, STUCK, LOST, LONGEST = 0.18, 1.0, 0.4, 120.0
# How often keyboards that were unplugged are looked for, in seconds.
AGAIN = 2.0
PLACES = ("/dev/input/by-id", "/dev/input/by-path")


# The number of an ioctl of the kernel's evdev.
def _ioctl(way: int, nr: int, size: int) -> int:
    return way << 30 | size << 16 | ord("E") << 8 | nr


GET_KEYS, SET_MASK, SET_CLOCK = _ioctl(2, 0x18, BITS), _ioctl(1, 0x93, 16), _ioctl(1, 0xa0, 4)
CAN_KEYS = _ioctl(2, 0x20 + KEY_EVENT, BITS)


def _has(bits: bytes, key: int) -> bool:
    return bool(bits[key // 8] >> key % 8 & 1)


def _bitmap(keys) -> bytearray:
    out = bytearray(BITS)
    for k in keys:
        out[k // 8] |= 1 << k % 8
    return out


# Returns: The keys whose press makes holding ``key`` a shortcut. (A shift is held for capitals, so for it
#   every key does.)
def _spoils(key: int) -> set[int]:
    return set(WITH_FN) if key == FN else {k for k in range(1, FN) if k != key and k not in COPILOT} | set(WITH_FN)


# Returns: The keyboards of this computer a person can choose: [{"id": its lasting name, "name"}]. Nothing is
#   read from them.
def keyboards() -> list[dict]:
    out, seen = [], set()
    for place in PLACES:
        with contextlib.suppress(OSError):
            for name in sorted(os.listdir(place)):
                at = f"{place}/{name}"
                real = os.path.basename(os.path.realpath(at))
                if not name.endswith("-event-kbd") or real in seen:
                    continue
                seen.add(real)
                with contextlib.suppress(OSError):
                    called = Path("/sys/class/input", real, "device/name").read_text("utf-8", "replace").strip()
                    out.append({"id": at, "name": called[:80] or name})
    return out


# Returns: Whether ``at`` is a name keyboards() gives.
def chosen_well(at: str) -> bool:
    return isinstance(at, str) and bool(re.fullmatch(r"/dev/input/by-(id|path)/[^/\0]{1,200}-event-kbd", at))


# Returns: Whether this account may read the keyboards ``names``.
def may_read(names) -> bool:
    return bool(names) and all(os.access(n, os.R_OK) for n in names)


# What the events of one keyboard mean, for the key the person chose: each ``take`` gives "down", "up", "tap" or "off"
# (a hold that is none after all), or None. It keeps which of the modifiers and of its own keys are down, and no other.
class Holds:

    def __init__(self, choice: str, clock=time.monotonic) -> None:
        self.choice, self.key, self.clock = choice, CHOICES[choice], clock
        self.spoils = _spoils(self.key) if self.key else set()
        self.down: dict[int, int] = {}      # in the order they were pressed; 0 for one held from before
        self.presses = 0
        self.held, self.since = "", 0.0     # "", "armed", "held" or "spoiled"
        self.last, self.repeats = None, False
        self.trigger = 0

    # Takes note of the keys held when the keyboard was opened (``bits``): none of them is a press.
    def begin(self, bits: bytes) -> None:
        self.down = {k: 0 for k in COPILOT if _has(bits, k)}

    # Reads the keys anew after some events were lost. Returns: "off" when that ends a hold.
    def again(self, bits: bytes) -> str | None:
        was = self.held
        self.down = {k: self.down.get(k, 0) for k in COPILOT if _has(bits, k)}
        on = self.trigger in self.down if not self.key else _has(bits, self.key)
        if not on:
            self.held, self.trigger = "", 0
        return "off" if was == "held" and not on else None

    def take(self, kind: int, code: int, value: int) -> str | None:
        if kind != KEY_EVENT or value not in (0, 1, 2):
            return None
        out = self._bare(code, value) if self.key else None
        if code in COPILOT:
            got = self._copilot(code, value)
            out = got if not self.key else out
        return out

    def _bare(self, code: int, value: int) -> str | None:
        now = self.clock()
        if code != self.key:
            # (Only that it was another key, never which.)
            if value == 1 and self.held and (code in self.spoils or code in MODIFIERS):
                was, self.held = self.held, "spoiled"
                return "off" if was == "held" else None
            return None
        silent = self.last is None or now - self.last >= STUCK
        self.last = now
        if (value == 1 and not self.held) or (value == 2 and self.held in ("", "spoiled") and silent):
            self.repeats, self.since = False, now
            self.held = "spoiled" if any(k in self.down for k in MODIFIERS if k != self.key) else "armed"
        elif value == 0:
            was, self.held = self.held, ""
            return {"held": "up", "armed": "tap"}.get(was)
        elif value == 2:
            self.repeats = True
        return None

    def _copilot(self, code: int, value: int) -> str | None:
        if value == 2:
            return None
        if value == 0:
            self.down.pop(code, None)
            if code == self.trigger:
                self.trigger, was, self.held = 0, self.held, ""
                return "up" if was == "held" else None
            return None
        if code in self.down:
            return None
        self.presses += 1
        self.down[code] = self.presses
        if self.key or self.trigger or any(k in self.down for k in OTHERS):
            return None
        shift, meta = any(k in self.down for k in (LEFT_SHIFT, RIGHT_SHIFT)), any(k in self.down for k in META)
        # (The key sends Meta, Shift and F23; with a Shift of the person's own it opens a window of jcode's desktop app,
        # which is none of this.)
        if not (code == ASSISTANT and shift == meta or code == F23 and shift and meta and not self._own_shift()):
            return None
        self.trigger, self.held, self.since = code, "held", self.clock()
        return "down"

    # Returns: Whether the Shift that is down is the person's own: pressed before the Meta the key sends.
    def _own_shift(self) -> bool:
        if RIGHT_SHIFT in self.down:
            return True
        meta = min(self.down[k] for k in META if k in self.down)
        return LEFT_SHIFT in self.down and self.down[LEFT_SHIFT] < meta

    # What time alone makes of it: called every few hundredths of a second.
    def tick(self) -> str | None:
        now = self.clock()
        if self.key and self.repeats and self.held in ("armed", "held") and now - self.last >= LOST:
            was, self.held = self.held, ""
            return "up" if was == "held" else "tap"
        if self.held == "armed" and now - self.since >= ARM:
            self.held, self.since = "held", now
            return "down"
        if self.held == "held" and now - self.since >= LONGEST:
            self.held = "spoiled" if self.key else ""
            self.trigger = 0
            return "off"
        return None


# One keyboard, opened at ``at`` for the key ``choice``. Errors: OSError, ValueError for one that is none, or has not
# that key.
class Keyboard:

    def __init__(self, at: str, choice: str) -> None:
        self.fd = os.open(at, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            real = os.path.realpath(f"/proc/self/fd/{self.fd}")
            if not stat.S_ISCHR(os.fstat(self.fd).st_mode) or not re.fullmatch(r"/dev/input/event\d+", real):
                raise ValueError("it is not a keyboard")
            can = fcntl.ioctl(self.fd, CAN_KEYS, bytes(BITS))
            key = CHOICES[choice]
            if not (_has(can, key) if key else _has(can, F23) or _has(can, ASSISTANT)):
                raise ValueError("it does not have that key")
            self.holds = Holds(choice)
            # (Which keys, then that nothing but keys is given at all, before the first event is read.)
            self._mask(KEY_EVENT, _bitmap({*COPILOT, *({key} | _spoils(key) if key else ())}))
            for kind in range(2, 0x20):
                self._mask(kind, bytearray(BITS))
            self._mask(0, bytearray([1 << KEY_EVENT, 0, 0, 0, 0, 0, 0, 0]))
            # (Changing its clock drops what had come before the masks.)
            for clock in (time.CLOCK_REALTIME, time.CLOCK_MONOTONIC):
                fcntl.ioctl(self.fd, SET_CLOCK, struct.pack("i", clock))
            self.holds.begin(self._now())
        except BaseException:
            os.close(self.fd)
            raise

    # Has the kernel hand over only the events of ``kind`` whose bits are set in ``bits``.
    def _mask(self, kind: int, bits: bytearray) -> None:
        import ctypes

        held = (ctypes.c_char * len(bits)).from_buffer(bits)
        fcntl.ioctl(self.fd, SET_MASK, struct.pack("@IIQ", kind, len(bits), ctypes.addressof(held)))

    def _now(self) -> bytes:
        return fcntl.ioctl(self.fd, GET_KEYS, bytes(BITS))

    # Returns: What its new events mean, in order. Errors: OSError when it is gone.
    def read(self) -> list[str]:
        return read(self.fd, self.holds, self._now)

    def close(self) -> None:
        os.close(self.fd)


# Reads the events waiting at ``fd`` into ``holds``; ``now()`` gives the keys that are down, for when some were lost.
# Returns: What they mean. Errors: OSError at its end.
def read(fd: int, holds: Holds, now) -> list[str]:
    out = []
    while True:
        try:
            data = os.read(fd, EVENT.size * 64)
        except BlockingIOError:
            return out
        if not data:
            raise OSError("the keyboard is gone")
        lost = False
        for at in range(0, len(data) - EVENT.size + 1, EVENT.size):
            _s, _us, kind, code, value = EVENT.unpack_from(data, at)
            if kind == SYN and code == DROPPED:
                lost = True
            elif not lost:
                out.append(holds.take(kind, code, value))
        if lost:
            out.append(holds.again(now()))
        out = [x for x in out if x]


# Reads the keyboards ``names`` for the key ``choice`` until ``close``: ``on_key`` is given "down", "up", "tap" and
# "off"; ``on_state`` "on" once one of them is read, "away" while none can be.
class Listener:

    def __init__(self, names, choice: str, on_key, on_state) -> None:
        self.names, self.choice, self.on_key, self.on_state = list(names), choice, on_key, on_state
        self._end, self._wake = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
        self._thread = threading.Thread(target=self._run, daemon=True, name="haskap-key")
        self._thread.start()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            os.write(self._wake, b"x")
        if threading.current_thread() is not self._thread:
            self._thread.join(2)

    def _run(self) -> None:
        open_: dict[str, Keyboard] = {}
        looked, said = -AGAIN, ""
        try:
            while True:
                if len(open_) < len(self.names) and time.monotonic() - looked >= AGAIN:
                    looked = time.monotonic()
                    for name in self.names:
                        if name not in open_:
                            with contextlib.suppress(OSError, ValueError):
                                open_[name] = Keyboard(name, self.choice)
                state = "on" if open_ else "away"
                if state != said:
                    said = state
                    self.on_state(state)
                # (Only a hold that waits for its time is looked at often.)
                busy = any(k.holds.held in ("armed", "held") for k in open_.values())
                ready = select.select([self._end, *(k.fd for k in open_.values())], [], [], 0.04 if busy else AGAIN)[0]
                if self._end in ready:
                    return
                for name, k in list(open_.items()):
                    try:
                        got = k.read() if k.fd in ready else []
                    except OSError:
                        k.close()
                        del open_[name]
                        got = ["off"] if k.holds.held == "held" else []
                    else:
                        got.append(k.holds.tick())
                    for what in got:
                        if what:
                            self.on_key(what)
        finally:
            for k in open_.values():
                k.close()
                if k.holds.held == "held":
                    self.on_key("off")
            os.close(self._end)
            os.close(self._wake)
