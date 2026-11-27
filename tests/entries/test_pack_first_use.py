# tests/entries/test_pack_first_use.py
# Purpose: Checks a skill pack's optional data fetched on first use (install.optional_data with
#   first_use), without a download: before its run starts, each set not here that the run may
#   use is fetched (a GPU one only for a run given an NVIDIA GPU, none on a machine); a large
#   one, or one under terms of its own, only once the person has turned it on, the answer kept
#   once (harness.entries.optional_terms): asked about at most once on a run's page, never
#   waited for (the run goes on without it; a yes is fetched by the next run, an unanswered or
#   "Not now" never asked about on a run again), or turned on or off in its Setup; terms that
#   change are asked about again; each fetched or left recorded.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from harness.entries import ask_person, install, manifest
from harness.entries import run as entry_run

GB = 1 << 30


def _pack(**sets):
    data = {n: manifest.OptionalData.model_validate(
        {"why": f"{n} weights.", "first_use": True, **extra,
         "files": [{"url": f"https://example.org/{n}.bin", "sha256": "a" * 64, "size": size,
                    "unpack": "file", "to": f"{n}.bin"}]})
        for n, (size, extra) in sets.items()}
    m = SimpleNamespace(name="Pack", install=SimpleNamespace(optional_data=data),
                        compute=SimpleNamespace(gpu="optional"),
                        sandbox=SimpleNamespace(needs=()))
    return SimpleNamespace(id="pack", manifest=m)


@pytest.fixture
def fetched(monkeypatch):
    got: list[str] = []
    monkeypatch.setattr(install, "optional_ready", lambda _p, _n: None)
    monkeypatch.setattr(install, "fetch_optional", lambda _p, n: got.append(n))
    return got


def _nvidia(monkeypatch, on):
    monkeypatch.setattr(install, "nvidia_here", lambda: on)


def test_a_small_set_is_fetched_without_asking_and_a_gpu_one_only_on_a_gpu(
        tmp_path, monkeypatch, fetched):
    events: list[dict] = []
    _nvidia(monkeypatch, False)
    pack = _pack(small=(10, {}), cuda=(10, {"gpu": "nvidia"}))
    entry_run._pack_first_use(pack, SimpleNamespace(run_dir=tmp_path), events.append)
    assert fetched == ["small"] and events[0]["fetched"] is True
    _nvidia(monkeypatch, True)
    entry_run._pack_first_use(pack, SimpleNamespace(run_dir=tmp_path), events.append)
    assert fetched == ["small", "cuda", "small"]
    # On a machine none is fetched here.
    entry_run._pack_first_use(pack, SimpleNamespace(run_dir=tmp_path), events.append, "m1")
    assert len(fetched) == 3


@pytest.fixture(autouse=True)
def _own_state(tmp_path, monkeypatch):
    from harness import paths

    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "state")


def _wait_for(check) -> None:
    for _ in range(200):
        if check():
            return
        threading.Event().wait(0.05)
    raise AssertionError("it did not happen in time")


# A set that waits for the person's yes (its terms, or its size) is asked about once on a run's
# page and never waited for: the run goes on at once without it; the answer is kept, so a yes is
# fetched by the next run and a "Not now" is never asked again on a run.
@pytest.mark.parametrize("choice,want", [(0, ["big"]), (1, [])])
def test_a_set_waiting_for_a_yes_is_asked_once_and_never_waited_for(tmp_path, monkeypatch,
                                                                    fetched, choice, want):
    from harness.entries import optional_terms

    _nvidia(monkeypatch, True)
    pack = _pack(big=(33 * GB, {"terms": "the Qwen Research License (huggingface.co/x)"}))
    events: list[dict] = []
    entry_run._pack_first_use(pack, SimpleNamespace(run_dir=tmp_path), events.append)
    assert fetched == [] and events[-1]["fetched"] is False
    assert "this run goes on without it" in events[-1]["reason"]
    assert "Pack's Setup" in events[-1]["reason"]
    (q,) = ask_person.pending(tmp_path)
    assert "35.4 GB" in q["question"] and "Qwen Research" in q["question"]
    assert optional_terms.answer(pack, "big") == "asked"
    ask_person.answer(tmp_path, q["id"], choice=choice)
    _wait_for(lambda: optional_terms.answer(pack, "big") != "asked")
    assert optional_terms.record(pack, "big")["where"] == "run"
    _wait_for(lambda: ask_person.pending(tmp_path) == [])
    run2 = tmp_path / "run2"
    entry_run._pack_first_use(pack, SimpleNamespace(run_dir=run2), events.append)
    assert fetched == want and ask_person.pending(run2) == []
    if not want:
        assert events[-1]["reason"].startswith("not fetched: turned off;")


def test_an_unanswered_question_is_not_asked_again_and_a_later_answer_is_taken(
        tmp_path, monkeypatch, fetched):
    from harness.entries import optional_terms

    _nvidia(monkeypatch, True)
    monkeypatch.setattr(ask_person, "question_max_s", lambda: 0)
    pack = _pack(nolicence=(10, {"terms": "no licence (choosealicense.com)"}))
    events: list[dict] = []
    entry_run._pack_first_use(pack, SimpleNamespace(run_dir=tmp_path / "r1"), events.append)
    _wait_for(lambda: ask_person.ended(tmp_path / "r1"))
    entry_run._pack_first_use(pack, SimpleNamespace(run_dir=tmp_path / "r2"), events.append)
    assert fetched == [] and ask_person.pending(tmp_path / "r2") == []
    assert "asked about once, not answered" in events[-1]["reason"]
    # An earlier run's question still open gets its answer later: the next run takes it.
    q = ask_person.ask(tmp_path / "r3", "Turn it on?", ["Turn it on", "Not now"], other=False)
    optional_terms.decide(pack, "nolicence", "asked", where="run",
                          more={"run_dir": str(tmp_path / "r3"), "question": q["id"]})
    ask_person.answer(tmp_path / "r3", q["id"], choice=0)
    entry_run._pack_first_use(pack, SimpleNamespace(run_dir=tmp_path / "r4"), events.append)
    assert fetched == ["nolicence"] and optional_terms.answer(pack, "nolicence") == "on"


# Turned on or off in its Setup: fetched by the next run without a question, or never asked
# about; terms that change are asked about again, as a new text.
def test_its_setup_answer_is_kept_and_a_changed_text_is_asked_again(tmp_path, monkeypatch,
                                                                    fetched):
    from harness.entries import optional_terms

    _nvidia(monkeypatch, True)
    pack = _pack(a=(10, {"terms": "terms A"}), b=(2 * GB, {}))
    optional_terms.decide(pack, "a", "on")
    optional_terms.decide(pack, "b", "off")
    entry_run._pack_first_use(pack, SimpleNamespace(run_dir=tmp_path), lambda _e: None)
    assert fetched == ["a"] and ask_person.pending(tmp_path) == []
    shown = {o["set"]: o for o in optional_terms.status(pack, entry_run.FIRST_USE_ASK_BYTES)}
    assert shown["a"]["answer"] == "on" and shown["b"]["answer"] == "off"
    assert shown["b"]["bytes"] == 2 * GB and shown["a"]["terms"] == "terms A"
    changed = _pack(a=(10, {"terms": "terms A, version 2"}))
    assert optional_terms.answer(changed, "a") == ""
    assert optional_terms.status(changed, entry_run.FIRST_USE_ASK_BYTES)[0]["changed"]


def test_without_a_run_page_a_large_set_is_left(tmp_path, monkeypatch, fetched):
    _nvidia(monkeypatch, True)
    events: list[dict] = []
    entry_run._pack_first_use(_pack(big=(2 * GB, {})), SimpleNamespace(run_dir=None),
                              events.append)
    assert fetched == [] and events[0]["fetched"] is False


def test_a_set_already_here_is_not_fetched_again(tmp_path, monkeypatch):
    _nvidia(monkeypatch, True)
    monkeypatch.setattr(install, "optional_ready", lambda _p, _n: tmp_path)
    monkeypatch.setattr(install, "fetch_optional",
                        lambda *_a: pytest.fail("fetched a set that is here"))
    entry_run._pack_first_use(_pack(small=(10, {})), SimpleNamespace(run_dir=tmp_path),
                              lambda _e: None)


def test_its_fields_are_checked():
    with pytest.raises(ValueError):
        manifest.OptionalData.model_validate({"why": "x", "gpu": "amd", "files": []})
