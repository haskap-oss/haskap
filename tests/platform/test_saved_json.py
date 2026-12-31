# tests/platform/test_saved_json.py
# Purpose: The text of Haskap's saved JSON files (harness/platform/shared/native/src/runtime/saved_json.rs) is
#   Python's own json's, to the byte, and what Python's json refuses is refused with its error.
# Used by: pytest.

from __future__ import annotations

import enum
import functools
import json
import random
import struct
from collections import OrderedDict, defaultdict

import pytest

from harness.platform import native
from harness.runtime import private_json


# Returns: What is written of ``doc``, as text.
def text(doc) -> str:
    return native.part("saved_json").text(doc).decode("ascii")


class Kind(enum.StrEnum):
    ONE = "one"


class Count(enum.IntEnum):
    TWO = 2


class Word(str):
    pass


class Odd(float):
    def __repr__(self) -> str:
        return "odd"


LEAVES = (None, True, False, 0, -1, 2**63, -(2**70), 10**400, 0.1, -0.0, 1e16, 1e-7, 5e-324, 1.7976931348623157e308,
          float("nan"), float("inf"), float("-inf"), "", "a\"\\/\b\f\n\r\t\x00\x7f", "é😀\u2028", "\ud83d", "\udce9x",
          Kind.ONE, Count.TWO, Odd(1.5), (), [], {})


def _value(rng: random.Random, deep: int):
    pick = rng.random()
    if deep > 4 or pick < .5:
        return rng.choice(LEAVES) if rng.random() < .8 else rng.uniform(-1e9, 1e9) * 10.0 ** rng.randint(-20, 20)
    if pick < .7:
        return rng.choice((list, tuple))(_value(rng, deep + 1) for _ in range(rng.randint(0, 4)))
    names = ["a", "b", "B", "é", "\ud83d", "\uffff", "😀", "", "z", Kind.ONE, "10", "9"]
    whole = {rng.choice(names): _value(rng, deep + 1) for _ in range(rng.randint(0, 5))}
    return rng.choice((dict, OrderedDict, lambda d: defaultdict(int, d)))(whole)


def test_it_is_what_json_writes():
    rng = random.Random(5)
    for _ in range(4000):
        doc = _value(rng, 0)
        assert text(doc) == json.dumps(doc, indent=1, sort_keys=True)


# Names out of order or of a class of their own, a control character, half an emoji, a time that lies between two
# texts, and an object as deep as Python's json writes.
@pytest.mark.parametrize("doc", [
    {}, [], [[], {}, ()], {"b": [1, -2.5, 1e16, 1e-05, 1798724494.0820312, 2**70, True, None, (1, 2)],
                           "a\n": "\x7f\x00é漢😀\ud83d\"\\/", "B": {"": float("nan")}},
    {Word("x"): Word("y")}, functools.reduce(lambda held, _: {"a": held}, range(450), {})], ids=lambda _: "")
def test_odd_values_are_written_as_python_writes_them(doc):
    assert text(doc) == json.dumps(doc, indent=1, sort_keys=True)


# Numbers of every size, and those that lie just between two of the shortest texts for them.
def test_numbers_are_written_as_python_writes_them():
    rng = random.Random(6)
    numbers = [struct.unpack("d", rng.randbytes(8))[0] for _ in range(60000)]
    numbers += [rng.randrange(2**49, 2**54) / rng.choice((1, 2, 4, 8, 16)) for _ in range(60000)]
    numbers += [float(rng.randrange(2**53, 2**70)) for _ in range(60000)]
    assert text(numbers) == json.dumps(numbers, indent=1)


def _round() -> dict:
    held: dict = {"a": 1}
    held["b"] = [held]
    return held


def _deep(n: int) -> list:
    held: list = []
    for _ in range(n):
        held = [held]
    return held


@pytest.mark.parametrize("doc", [{1: "a", 2: "b"}, {True: 1}, {None: 1}, {1.5: 1}, {"a": 1, 2: 3}, {(1,): 1}, {"a": {1}},
                                 {"a": b"x"}, object(), _round(), _deep(600), _deep(950), _deep(5000)],
                         ids=lambda _: "")
def test_what_is_out_of_the_ordinary_is_json_s_own_answer(doc):
    def told(of):
        try:
            return of()
        except (TypeError, ValueError, RecursionError) as e:
            return type(e), str(e) if not isinstance(e, RecursionError) else ""

    assert told(lambda: text(doc)) == told(lambda: json.dumps(doc, indent=1, sort_keys=True))


def test_a_file_that_cannot_be_written_stays_as_it_was(tmp_path):
    kept = private_json.config_dir() / "saved-json-test.json"
    private_json.write_json(kept, {"b": 1, "a": [1, "é"]})
    was = kept.read_bytes()
    assert was == b'{\n "a": [\n  1,\n  "\\u00e9"\n ],\n "b": 1\n}\n'
    with pytest.raises(TypeError):
        private_json.write_json(kept, {"a": object()})
    assert kept.read_bytes() == was and not list(kept.parent.glob(".tmp-*"))
    kept.unlink()
