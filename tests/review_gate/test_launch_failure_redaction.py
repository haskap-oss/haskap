# tests/review_gate/test_launch_failure_redaction.py
# Purpose: Checks that a failed launch's output is redacted before it goes into the browser
#   check's summary and evidence.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.specialists import runners

SECRET = "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef0123456789"
LOG = f"Error: the build could not authenticate with {SECRET}\nnpm ERR! exit 1\n"


# The words for a failed build carry the excerpt without the key.
def test_launch_words_redact_the_output():
    words = runners.launch_words({"phase": "build", "command": "npm run build", "exit_code": 1,
                                  "log": LOG})
    assert "Its output ended with" in words
    assert SECRET not in words and "redacted" in words


# The evidence of a failed start, and of a sandbox that did not start, carry no key.
def test_launch_failure_evidence_is_redacted():
    for failure in ({"phase": "start", "service": "web", "command": "npm start", "log": LOG},
                    {"phase": "sandbox", "log": LOG}):
        base = runners.SpecialistResult(stage="browser", role="browser", profile="p",
                                        candidate_id=None, revision="", outcome="",
                                        authority="blocking", summary="")
        out = runners._launch_failure(base, failure)
        text = " ".join(out.evidence) + " " + (out.summary or "")
        assert "redacted" in text
        assert SECRET not in text
