# tests/record/test_hiding_time.py
# Purpose: Checks that taking the known keys out of a text (harness.record.redaction) takes a time that grows with the
#   text and not with its square, whatever somebody wrote in it, and holds no other work of the server meanwhile.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import itertools
import random
import threading
import time

import pytest

from harness.record import redaction

_R = random.Random(7)
_SIGNS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
KEYS = tuple("sk-ant-api03-" + "".join(_R.choices(_SIGNS, k=48)) for _ in range(300))
MARK = redaction.KNOWN
MB = 1_000_000


# Returns: What ``part`` (a number -> a text) gives one after another, of ``size`` characters.
def _of(part, size: int) -> str:
    out, long = [], 0
    for n in itertools.count():
        out.append(part(n))
        long += len(out[-1])
        if long >= size:
            return "".join(out)[:size]


# The values that are known, whether the ends of lines are looked at, and the text.
SHAPES = {
    "many keys": (KEYS, False, lambda n: _of(lambda i: KEYS[i % 300] + " ", n)),
    "one letter": (("a" * 40,), False, lambda n: "a" * n),
    "one key": (KEYS[:1], False, lambda n: _of(lambda i: f"é {KEYS[0]} {i}", n)),
    "lines that begin with a piece": (KEYS, True, lambda n: _of(lambda i: f"{KEYS[i % 300][-(8 + i % 40):]} and {i}\n", n)),
    "short lines of pieces": (KEYS, True, lambda n: _of(lambda i: KEYS[i % 300][-8:] + "\n", n)),
    "lines that end with a piece": (KEYS, True, lambda n: _of(lambda i: f"{i} and {KEYS[i % 300][:20 + i % 40]}\n", n)),
}


# Returns: The seconds of this thread's own work that ``job(text)`` takes, the least of three.
def _seconds(job, text: str) -> float:
    took = []
    for _ in range(3):
        begin = time.thread_time()
        job(text)
        took.append(time.thread_time() - begin)
    return min(took)


# Twice the text takes about twice the time. (The little that is added is for what a clock and a busy computer are off.)
def _grows_evenly(job, make) -> None:
    one, two = (_seconds(job, make(n)) for n in (MB, 2 * MB))
    assert two <= 2.5 * one + 0.05, f"{one:.3f} s, then {two:.3f} s"
    assert two < 5


@pytest.mark.parametrize("shape", SHAPES)
def test_hiding_takes_a_time_that_grows_with_the_text(monkeypatch, shape):
    values, ends, make = SHAPES[shape]
    monkeypatch.setattr(redaction, "known_secrets", lambda: values)
    hide = redaction.hiding(ends=ends)
    short = hide(make(5000))
    assert MARK in short and not any(v in short for v in values)
    _grows_evenly(hide, make)


# An agent can write the mark itself, as often as it likes.
@pytest.mark.parametrize("part", [lambda i: MARK, lambda i: f"é{i}{MARK}{i * 7}\n", lambda i: f"{i} {MARK}"],
                         ids=["marks alone", "marks on lines", "marks on one line"])
def test_looking_for_marks_takes_a_time_that_grows_with_the_text(monkeypatch, part):
    monkeypatch.setattr(redaction, "known_secrets", lambda: KEYS)
    redaction.hiding()("".join(f"w{i}x{k}y{i}\n" for i in range(20) for k in KEYS))
    _grows_evenly(redaction.stands_for_a_value, lambda n: _of(part, n))


def test_sign_in_codes_on_one_long_line_take_a_time_that_grows_with_it():
    red = redaction.Redactor(())
    _grows_evenly(red.text, lambda n: "é Your sign-in verification code: " + _of(lambda i: f"{1000 + i % 8999} units, ", n))


# While a long text is read, the server's other threads go on.
def test_a_long_text_holds_nothing_else(monkeypatch):
    monkeypatch.setattr(redaction, "known_secrets", lambda: KEYS)
    hide, text = redaction.hiding(ends=True), SHAPES["many keys"][2](8 * MB)
    marked = _of(lambda i: f"é{i}{MARK}{i * 7}\n", 8 * MB)
    for job in (lambda: hide(text), lambda: redaction.stands_for_a_value(marked)):
        ended = threading.Event()
        work = threading.Thread(target=lambda job=job, ended=ended: (job(), ended.set()))
        begin = last = time.perf_counter()
        longest = 0.0
        work.start()
        while not ended.is_set():
            # (Short work of the same kind, which waits for neither the text nor what is told.)
            redaction.stands_for_a_value(f"key={MARK}")
            now = time.perf_counter()
            longest, last = max(longest, now - last), now
        work.join()
        whole = time.perf_counter() - begin
        assert longest < 0.5 * whole + 0.05, f"held {longest:.3f} s of {whole:.3f} s"
