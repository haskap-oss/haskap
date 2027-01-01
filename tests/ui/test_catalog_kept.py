# tests/ui/test_catalog_kept.py
# Purpose: Checks that the catalog's cards are made once and kept (harness.ui.entries_routes._made)
#   without ever showing something old: nothing is worked out again while nothing changed; what a
#   card is made of is asked before it is made, so no card reads anything of the person's while it is
#   made; and a change of the language, an account or a setting shows in the next answer. And that its first answer
#   asks this computer each question once, those that take a program side by side, and digests no file of what was
#   never installed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import sys
import threading
import time

import pytest

from harness import paths
from harness.entries import accounts, install, needs, registry
from harness.runtime import container, language, memory_limit, once, request_limit
from harness.ui import entries_routes

# The audit hook cannot be taken away again: it notes the files opened only while ``into`` is a list.
_OPENED: dict = {"into": None, "hooked": False}


def _hook(event, args):
    if _OPENED["into"] is not None and event in ("open", "os.listdir", "os.scandir"):
        _OPENED["into"].append(str(args[0]))


@pytest.fixture(autouse=True)
def fresh():
    entries_routes._MADE.clear()
    yield
    entries_routes._MADE.clear()


def test_nothing_is_worked_out_again_while_nothing_changed(monkeypatch):
    first = entries_routes.catalog()

    def made_again(*_a, **_k):
        raise AssertionError("a card was made again")

    monkeypatch.setattr(entries_routes, "catalog_text", made_again)
    assert entries_routes.catalog() == first


def test_a_card_reads_nothing_of_the_persons_while_it_is_made(monkeypatch):
    if not _OPENED["hooked"]:
        sys.addaudithook(_hook)
        _OPENED["hooked"] = True
    real = entries_routes._made
    opened: list[str] = []

    def made(what, m, had, make):
        def watched():
            before, _OPENED["into"] = _OPENED["into"], opened
            try:
                return make()
            finally:
                _OPENED["into"] = before
        return real(what, m, had, watched)

    monkeypatch.setattr(entries_routes, "_made", made)
    monkeypatch.setattr(language, "current", lambda: "en")
    entries_routes.catalog()
    entries_routes._MADE.clear()
    opened.clear()
    entries_routes.catalog()
    own = [str(p) for p in (paths.config_dir(), paths.state_dir(), paths.data_dir())]
    assert [p for p in opened if p.startswith(tuple(own))] == []


def test_a_change_shows_in_the_next_answer(monkeypatch):
    e = registry.get("hermes-agent")

    def feature() -> dict:
        return entries_routes.card(e)["feature_needs"][0]

    assert not feature()["met"]
    known = next(accounts.ACCOUNTS[i] for i in e.manifest.accounts if i == "telegram")
    accounts.save(known.id, {f.env: "12345678:abcdefghijklmnopqrstuvwxyzABCDEFGHI" if f.secret else "1234567"
                             for f in known.fields if f.required})
    assert feature()["met"]
    accounts.disconnect(known.id)
    assert not feature()["met"]

    assert entries_routes.card(e)["request_limit"]["own"] is None
    request_limit.save(77, entry=e.id)
    assert entries_routes.card(e)["request_limit"]["own"] == 77

    english = entries_routes.card(e)["summary"]
    monkeypatch.setattr(language, "current", lambda: "de")
    assert entries_routes.card(e)["summary"] != english


def test_what_an_answer_asks_twice_is_read_once_and_only_in_it():
    reads = []

    def read(name):
        reads.append(name)
        return json.dumps(name)

    with once.answer():
        assert once.of(read, "a") == once.of(read, "a")
        with once.answer():
            once.of(read, "a")
        once.of(read, "b")
    assert reads == ["a", "b"]
    once.of(read, "a")
    once.of(read, "a")
    assert reads == ["a", "b", "a", "a"]


def test_a_read_that_fails_is_tried_again():
    tries = []

    def read():
        tries.append(1)
        if len(tries) == 1:
            raise OSError("not yet")
        return "here"

    with once.answer():
        with pytest.raises(OSError, match="not yet"):
            once.of(read)
        assert once.of(read) == "here"


# What an entry is pinned by is read only once something of it was installed here.
def test_what_was_never_installed_is_told_by_its_folder_alone(monkeypatch, tmp_path):
    e = registry.get("aider")
    asked = []
    monkeypatch.setattr(install.toolchains, "install_root", lambda: tmp_path)
    monkeypatch.setattr(install, "lock_sha256", lambda entry: asked.append(entry.id) or "0" * 64)
    assert install.own_installed(e) is None and asked == []
    (tmp_path / "entries" / e.id).mkdir(parents=True)
    assert install.own_installed(e) is None and asked == [e.id]


# Two that ask at once wait for one answer, also the next time.
def test_a_question_to_the_computer_is_asked_once():
    asked = []

    @once.ever
    def problem() -> str:
        asked.append(1)
        time.sleep(0.05)
        return "why"

    got = []
    threads = [threading.Thread(target=lambda: got.append(problem())) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got == ["why"] * 4 and len(asked) == 1
    problem.cache_clear()
    assert problem() == "why" and len(asked) == 2


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="programs are asked on Linux alone")
def test_what_takes_a_program_is_asked_side_by_side(monkeypatch):
    both = threading.Barrier(2, timeout=20)
    for module in (memory_limit, container):
        monkeypatch.setattr(module, "problem", lambda: both.wait() and "")
    needs.ahead()
    _until = time.monotonic() + 20
    while both.n_waiting or any(t.name == "haskap-ask-computer" for t in threading.enumerate()):
        assert time.monotonic() < _until
        time.sleep(0.01)
    assert not both.broken
