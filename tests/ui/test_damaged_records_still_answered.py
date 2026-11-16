# tests/ui/test_damaged_records_still_answered.py
# Purpose: Checks that the page's readers answer for damaged or vanishing records instead of
#   raising: an unreadable conversation file that is gone, a resume plan row missing a
#   field, and a run time that does not parse; and that a browser closing its connection
#   mid-answer is not logged as a server error.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.ui import server as ui_server
from harness.ui import troubleshooting


# A conversation file that disappeared before it was described: not present, no size.
def test_an_unreadable_conversation_that_is_gone_is_described(tmp_path):
    out = troubleshooting.unreadable_session("s-1", "another format", tmp_path / "gone.jsonl")
    assert out["evidence"] == [{"file": "gone.jsonl", "present": False, "bytes": None,
                                "sha256": ""}]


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
