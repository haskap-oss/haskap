# tests/record/test_for_others.py
# Purpose: What leaves for someone else (harness.record.redaction.for_others) keeps the numbers that say what to do, and no piece
#   of a secret wherever it stands.
# Used by: pytest.

from __future__ import annotations

import pytest

from harness.record import redaction

TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
HELD = "zq8Rk2Lw9VtX" + "b4Nc7Hd1"


@pytest.mark.parametrize("text", [
    "Add a login page. Look at it at 1440 and 390 wide.",
    "Log in with the test user 12345678 and open order 4821.",
    "The sign-in page must hold 250000 users; answer within 2000 ms; use port 8443.",
    "Verify that the file has mode 0600 and the log in from 2024 to 2026 stays.",
    "Fix the login form of issue 20871 (see commit 55085642, then 5508564).",
    "The verification code must be valid for 3600 seconds; the security code is 6 to 8 digits long.",
    "Keep the last 100000 verification mails.",
    "1440\nis the width of the login page.",
])
def test_the_numbers_of_a_task_about_signing_in_stay(text):
    assert redaction.for_others(text) == text
    assert redaction.for_others({"task": text, "code": "482913"}) == {"task": text, "code": "482913"}


def test_a_key_a_token_and_a_password_beside_them_go():
    said = redaction.for_others(f"Log in at 1440 wide with {TOKEN} and password: 'hunter2hunter2'.")
    assert "1440" in said and "A1b2" not in said and "hunter2" not in said


# (What a page shows here is cleaned of sign-in codes as before.)
def test_elsewhere_sign_in_codes_are_still_taken_out():
    assert redaction.redact("Your sign-in code is 482913.") == "Your sign-in code is [redacted code]."
    assert redaction.Redactor().value({"code": "482913"}) == {"code": "[redacted code]"}


@pytest.mark.parametrize("piece", [HELD, HELD[:12]], ids=["all of it", "its start"])
def test_no_piece_of_a_held_key_stays_in_any_part_of_a_record(monkeypatch, piece):
    monkeypatch.setenv("OPENAI_API_KEY", HELD)
    assert HELD in redaction.known_secrets()
    row = {"id": "a1b2c3d4e5f60718", "run_id": "host-20270101-120000-a1b2c3", "model": "openai/gpt-5.4", "state": "completed",
           "sha256": "5508564" * 9, "outputs": [{"name": "notes.md", "path": "outputs/notes.md"}], "n": 3, "at": None}
    assert redaction.for_others(row) == row
    for field in ("path", "model", "state", "run_id", "id", "kind", "connection", "text"):
        assert piece not in str(redaction.for_others({**row, field: f"x/{piece}.md"})), field
    assert piece not in str(redaction.for_others({**row, piece: 1, "outputs": [{"path": piece}]}))


# The places that keep a secret are read once for all that goes together.
def test_what_goes_together_is_cleaned_with_one_look_for_secrets(monkeypatch):
    looked = []
    real = redaction.known_secrets
    monkeypatch.setattr(redaction, "known_secrets", lambda *a: looked.append(1) or real(*a))
    clean = redaction.cleaning()
    assert [clean(t) for t in ("a", "b", {"c": TOKEN})][:2] == ["a", "b"] and len(looked) == 1
