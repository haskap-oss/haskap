# tests/ui/test_damaged_records_still_answered.py
# Purpose: Checks that the page's readers answer for damaged or vanishing records instead of
#   raising: an unreadable conversation file that is gone, a resume plan row missing a
#   field, and a run time that does not parse; and that a browser closing its connection
#   mid-answer is not logged as a server error.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.record import resume_needs
from harness.ui import reader, resume_words, troubleshooting
from harness.ui import server as ui_server


# A conversation file that disappeared before it was described: not present, no size.
def test_an_unreadable_conversation_that_is_gone_is_described(tmp_path):
    out = troubleshooting.unreadable_session("s-1", "another format", tmp_path / "gone.jsonl")
    assert out["evidence"] == [{"file": "gone.jsonl", "present": False, "bytes": None,
                                "sha256": ""}]


# A resume plan item without its decision: the preview says it could not be put in words.
def test_a_malformed_resume_plan_is_said_not_raised(tmp_path, monkeypatch):
    monkeypatch.setattr(resume_needs, "report",
                        lambda run_dir, config_path: {"plan": {"items": [{"role": "builder"}]}})
    out = resume_words.summary(tmp_path / "run-x", tmp_path / "pipeline.yaml")
    assert "could not be put in words" in out["error"]


# Times that do not parse, or mix a zone with none, give 0 seconds.
def test_unparseable_run_times_give_zero_elapsed():
    assert reader._elapsed("yesterday", None, False) == 0.0
    assert reader._elapsed("2026-10-17T10:00:00", None, True) == 0.0
    assert reader._elapsed("2026-10-17T10:00:00+00:00", "2026-10-17T10:00:30+00:00",
                           False) == 30.0


# A browser that left mid-answer (broken pipe, reset) logs nothing; another error still logs.
def test_a_browser_that_left_is_not_logged_as_an_error(capsys):
    srv = ui_server._UIServer.__new__(ui_server._UIServer)
    for exc in (BrokenPipeError(32, "Broken pipe"), ConnectionResetError(104, "reset")):
        try:
            raise exc
        except OSError:
            srv.handle_error(None, ("127.0.0.1", 50000))
    assert capsys.readouterr().err == ""
    try:
        raise ValueError("a real fault")
    except ValueError:
        srv.handle_error(None, ("127.0.0.1", 50000))
    assert "ValueError: a real fault" in capsys.readouterr().err
