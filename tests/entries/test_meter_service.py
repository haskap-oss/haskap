# tests/entries/test_meter_service.py
# Purpose: Haskap's own count of an entry's model requests (harness.entries.meter_service),
#   kept outside the entry's jail: a report only adds requests not counted before, so one
#   that names fewer (a transcript rewritten or deleted) lowers nothing and nothing resets
#   it; past the bound it is over. (Gas City's run through it: test_gascity_adapter.py and
#   test_request_limit.py.)
# Used by: pytest.

from __future__ import annotations

import json

from harness.entries import meter_service


def test_a_report_only_adds_and_the_bound_holds(tmp_path):
    svc = meter_service.MeterService(tmp_path / "m.sock", bound=4,
                                     record=tmp_path / meter_service.RECORD)
    svc.add("s1", "mayor", ["a", "b", "c"], {"a": {"input_tokens": 5}}, ["claude-x"])
    assert svc.total()["requests"] == 3
    # A transcript rewritten to name fewer, or none: nothing is taken away.
    svc.add("s1", "mayor", ["a"], {}, [])
    svc.add("s1", "mayor", [], {}, [])
    assert svc.total()["requests"] == 3 and not svc.over.is_set()
    # Ids it cannot read add nothing; a new one adds one; past the bound it is over.
    svc.add("s1", "mayor", ["../x", "", None], {}, [])
    svc.add("s2", "polecat", ["d", "e"], {}, [])
    got = svc.total()
    assert got["requests"] == 5 and got["over"] and svc.over.is_set()
    assert json.loads((tmp_path / meter_service.RECORD).read_text(encoding="utf-8"))["requests"] == 5


# A session resumed under another id reports its earlier messages again: a message of Anthropic's is counted once, with
# the usage the last session gives it, and any other id for each session that has it.
def test_a_message_kept_by_two_sessions_is_counted_once(tmp_path):
    svc = meter_service.MeterService(tmp_path / "m.sock", bound=9, also=lambda: 2)
    message = "msg_" + "a1" * 10
    svc.add("s1", "mayor", [message, "1"], {message: {"input_tokens": 3}, "1": {"input_tokens": 1}}, ["b", "a"])
    svc.add("s2", "crew", [message, "1"], {message: {"input_tokens": 50, "output_tokens": True}, "1": None}, [])
    assert svc.total() == {
        "requests": 5, "bound": 9, "over": False,
        "usage": {"input_tokens": 51, "output_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
        "sessions": [{"role": "mayor", "requests": 2, "models": ["a", "b"]}, {"role": "crew", "requests": 2, "models": []}]}
    # What cannot be read, names no session or has no list of ids changes nothing.
    told = svc.total()
    for raw in (b"", b"[]", b'{"op": "add", "session": "s1", "ids": ["2"', b'{"op": "add", "session": "../", "ids": ["2"]}',
                b'{"op": "add", "session": "s1", "ids": "2"}', b"[" * 200_000):
        assert svc.handle(raw) == told
