# tests/entries/test_desktop_helpers.py
# Purpose: Tests what runs an entry's helpers on the person's desktop (harness/entries/desktop_helpers.py): off until
#   switched on in its Setup, kept between starts, told of a change, stopped with Haskap, run by one Haskap of a
#   computer's, and never for an entry of the person's own making.
# Used by: pytest.

from __future__ import annotations

import fcntl
import json
import os
import sys
from types import SimpleNamespace

import pytest

from harness import paths
from harness.entries import desktop_helpers, registry, setup


# A stand-in for the adapter's module: ``made`` each Helpers there was.
@pytest.fixture
def module(monkeypatch):
    made = []

    class Helpers:
        def __init__(self, state, entry, chosen):
            self.chosen, self.pressed, self.over = chosen, [], False
            made.append(self)

        def set(self, chosen):
            self.chosen = chosen

        def press(self, what):
            self.pressed.append(what)

        def now(self):
            return {"runs": True}

        def close(self):
            self.over = True

    def take(chosen, body):
        if "on" not in body:
            raise ValueError("no such choice")
        return {"on": body["on"]}

    mod = SimpleNamespace(made=made, choices=lambda got: {"on": isinstance(got, dict) and bool(got.get("on"))}, any_on=lambda c: c["on"], take=take,
                          view=lambda c, now: [{"id": "x", "name": "X", "about": "", "on": c["on"], "busy": "b",
                                                "state": str(now)}], Helpers=Helpers)
    real = desktop_helpers._module
    mod.real = real
    monkeypatch.setattr(desktop_helpers, "_module", lambda e: mod)
    monkeypatch.setattr(setup, "_installed", lambda e: mod.installed)
    mod.installed = True
    yield mod
    desktop_helpers.stop()


def test_it_runs_from_turn_on_to_turn_off(module):
    jcode, state = registry.get("jcode"), object()
    desktop_helpers.tick(state)
    assert not module.made and desktop_helpers.view(jcode)[0]["on"] is False
    assert desktop_helpers.take(state, jcode, {"on": True})[0]["state"] == "{'runs': True}"
    (runs,) = module.made
    desktop_helpers.take(state, jcode, {"on": True})
    desktop_helpers.take(state, jcode, {"row": "x", "button": "choose"})
    assert runs.pressed == ["choose"] and len(module.made) == 1
    kept = paths.config_dir() / desktop_helpers.NAME
    assert json.loads(kept.read_text()) == {"jcode": {"on": True}} and kept.stat().st_mode & 0o777 == 0o600
    # Haskap ends, and starts again: it goes on by itself.
    desktop_helpers.stop()
    assert runs.over
    desktop_helpers.tick(state)
    assert len(module.made) == 2
    with pytest.raises(ValueError):
        desktop_helpers.take(state, jcode, {})
    desktop_helpers.take(state, jcode, {"on": False})
    assert module.made[1].over and not desktop_helpers._RUNS


# Removed, its helpers end.
def test_it_ends_with_its_entry(module):
    desktop_helpers.take(None, registry.get("jcode"), {"on": True})
    module.installed = False
    desktop_helpers.tick(None)
    assert module.made[0].over


def test_one_haskap_of_a_computer_runs_it(module):
    paths.state_dir().mkdir(parents=True, exist_ok=True)
    with open(paths.state_dir() / desktop_helpers.LOCK, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        (row,) = desktop_helpers.take(None, registry.get("jcode"), {"on": True})
        assert row["problem"] == "Another Haskap on this computer runs it." and not row["busy"] and not module.made
    desktop_helpers.tick(None)
    assert len(module.made) == 1


def test_a_file_that_cannot_be_read_switches_nothing_on(module):
    at = paths.config_dir() / desktop_helpers.NAME
    at.parent.mkdir(parents=True, exist_ok=True)
    for bad in ("{", "[1]", '{"jcode": 3}', "[" * 100000):
        at.write_text(bad)
        os.utime(at, ns=(len(bad), len(bad)))
        desktop_helpers.tick(None)
    assert not module.made


# An entry of the person's own making has none: its code never runs in Haskap's process. Nor has one without.
def test_only_haskaps_own_adapters_have_any(module, tmp_path, monkeypatch):
    jcode = registry.get("jcode")
    monkeypatch.setattr(desktop_helpers, "_module", module.real)
    (tmp_path / "desktop.py").write_text("raise SystemExit('it ran')")
    assert desktop_helpers.view(SimpleNamespace(id="mine", custom=True, adapter_dir=tmp_path)) is None
    assert desktop_helpers.view(registry.get("aider")) is None
    assert [r["id"] for r in desktop_helpers.view(jcode)] == ["key", "icon", "bar"]
    monkeypatch.setattr(sys, "platform", "darwin")
    assert desktop_helpers.view(jcode) is None
