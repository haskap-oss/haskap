# tests/platform/test_data_copy.py
# Purpose: harness.runtime.data_copy.deepcopy copies as copy.deepcopy does: nothing of the original is in
#   the copy, what is there twice is there twice again, and what is not plain data is copied too.
# Used by: pytest.

from __future__ import annotations

import copy
import importlib

from harness.platform import native
from harness.runtime import data_copy
from harness.runtime.data_copy import deepcopy


def test_a_copy_is_apart_from_its_original_and_keeps_what_is_shared():
    part = {"n": [1, 2.5, None, "\ud83d"]}
    own = {"a": part, "b": [part]}
    own["self"] = own
    got = deepcopy(own)
    assert got["a"] == part and got["a"] is not part and got["a"]["n"] is not part["n"]
    assert got["b"][0] is got["a"] and got["self"] is got


def test_what_is_not_plain_data_is_copied_as_python_copies_it():
    class Own(dict):
        pass

    value = {"pair": (1, [2]), "set": {3}, "own": Own(x=[4])}
    got = deepcopy(value)
    assert got == value and type(got["own"]) is Own
    assert got["pair"][1] is not value["pair"][1] and got["own"]["x"] is not value["own"]["x"]


# ./setup.sh reads the pinned tools to build the library: without it, Python copies.
def test_without_the_library_python_copies(monkeypatch):
    def missing(_name):
        raise ImportError("not built")

    with monkeypatch.context() as m:
        m.setattr(native, "part", missing)
        assert importlib.reload(data_copy).deepcopy is copy.deepcopy
    assert importlib.reload(data_copy).deepcopy is not copy.deepcopy
