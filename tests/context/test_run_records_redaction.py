# tests/context/test_run_records_redaction.py
# Purpose: Checks what the run records tool (harness.context.records_tool) redacts: numbers
#   in criteria, protocols, measurements and code lines stay, while secrets (keys, and
#   sign-in codes recorded as such) are still redacted.
# Used by: pytest (scripts/run_tests.py collects it).
# A criterion such as "from 0 through 999999 inclusive" must not become "[redacted code]"
#   because the word "code" occurs elsewhere in the same state record.

from __future__ import annotations

import json
from pathlib import Path

from harness.context import records_tool as rt

KEY = "sk-ant-api03-" + "Z" * 40
CRITERION = ("AC2: Generate 20 independent lists of length 2000 using uniform integer sampling "
             "from 0 through 999999 inclusive")
# The word "code" on the same line as a number is not a sign-in code.
CODE_LINE = "AC3: the experiment code counts comparisons for seeds 100000 to 100019"


# Writes a run with one state record holding criteria, measurements, a protocol, a key,
#   sign-in codes and a mail code.
# Returns: a records scope for that run.
def _runs(tmp_path: Path) -> rt.Scope:
    run = tmp_path / "runs" / "run-now"
    (run / "state").mkdir(parents=True)
    (run / "state" / "v000001.json").write_text(json.dumps({
        "goal": "report the outcome without shipping a code change",
        "ledger": {"items": [{"id": "AC2", "text": CRITERION}, {"id": "AC3", "text": CODE_LINE}]},
        "measurements": [{"measurement_id": "m1-ab", "seed": 123456, "metrics": {"comparisons": 271828}}],
        "protocol": {"argv": ["python3", "study.py", "--seeds", "100000-100019"]},
        "notes": [f"api_key = '{KEY}'", "Your sign-in code is 482913", "otp=731904"],
        "mail": {"code": "604213"},
    }, indent=1))
    return rt.Scope.of(run, tmp_path / "runs")


# Returns: the text of the read operation on ref.
# Errors: Raises AssertionError when the tool reports an error.
def _read(scope: rt.Scope, ref: str) -> str:
    text, error = rt.run(scope, "read", ref=ref)
    assert not error, text
    return text


# Checks that criteria, seeds, metrics and protocol ranges stay readable in full, by whole
#   record, by pointer and through find.
def test_numbers_in_criteria_measurements_and_code_are_not_codes(tmp_path):
    s = _runs(tmp_path)
    state = _read(s, "rec:state/v000001.json")
    assert CRITERION in state and CODE_LINE in state
    for kept in ("123456", "271828", "100000-100019"):
        assert kept in state, kept
    assert CRITERION in _read(s, "rec:state/v000001.json#/ledger/items/0")
    found, _ = rt.run(s, "find", text="999999")
    assert "999999" in found and "[redacted" not in found.split("999999")[0][-40:]


# Checks that the API key, the sign-in code, the one-time password and the mail code are
#   redacted.
def test_secrets_are_still_redacted(tmp_path):
    s = _runs(tmp_path)
    state = _read(s, "rec:state/v000001.json")
    for secret in (KEY, "482913", "731904", "604213"):
        assert secret not in state, secret
    assert state.count("[redacted") >= 4
