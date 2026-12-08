# tests/infra/test_secrets_scan.py
# Purpose: Checks that the secret scanner (harness.checks.secrets.scan_secrets), a
#   a check of a candidate (harness.checks.candidate), produces findings for each credential pattern but
#   aws_secret_access_key (no test has one) and none for ordinary code, removed secrets,
#   placeholders or low-entropy values.
# Used by: pytest (scripts/run_tests.py collects it).
# The patterns match vendor-published credential formats, so the values below have the real
#   structure but are not live: the AWS id is the documented example, and the private key
#   block carries no key material.

from __future__ import annotations

import pytest

from harness.checks.secrets import scan_secrets


# Returns: a minimal unified diff that adds lines to src/app.py.
def _added(*lines: str) -> str:
    body = "".join(f"+{ln}\n" for ln in lines)
    return f"--- a/src/app.py\n+++ b/src/app.py\n@@ -0,0 +1,{len(lines)} @@\n{body}"


# Each fixture is shaped like the credential the pattern names. None is live.
DETECTED = [
    ("aws_access_key_id", 'KEY = "AKIAIOSFODNN7EXAMPLE"'),
    ("github_token", 'TOKEN = "ghp_' + "a" * 36 + '"'),
    ("github_fine_grained", 'T = "github_pat_' + "b" * 62 + '"'),
    ("slack_token", 'S = "xoxb-1234567890-abcdefghijkl"'),
    ("stripe_key", 'S = "sk_live_' + "c" * 24 + '"'),
    ("google_api_key", 'G = "AIza' + "d" * 35 + '"'),
    ("openai_key", 'O = "sk-proj-' + "e" * 40 + '"'),
    ("private_key_block", "-----BEGIN RSA PRIVATE KEY-----"),
    ("jwt", "T = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk'"),
    ("basic_auth_url", 'URL = "https://user:hunter2xyz@internal.example.com/db"'),
]


# Checks that each pattern in the table produces a finding of its own kind. The table holds
#   every pattern but aws_secret_access_key, anthropic_key and generic_assignment (the last
#   two have tests of their own below).
@pytest.mark.parametrize("kind,line", DETECTED, ids=[k for k, _ in DETECTED])
def test_each_pattern_produces_a_finding(kind, line):
    findings = scan_secrets(_added(line))
    assert findings, f"{kind} produced no finding"
    assert kind in {f.kind for f in findings}, \
        f"matched as {[f.kind for f in findings]}, not {kind}"


# Checks that an "sk-ant-" key gets the anthropic_key label only: the scan's first match is
#   anthropic_key, and the openai_key pattern on its own does not match the key, so a caller
#   that applies every pattern (harness.record.redaction) also names it anthropic_key.
def test_an_anthropic_key_is_labelled_anthropic_key_not_openai_key():
    from harness.checks.secrets import _COMPILED

    key = 'A = "sk-ant-' + "f" * 40 + '"'
    findings = scan_secrets(_added(key))
    assert {f.kind for f in findings} == {"anthropic_key"}, [f.kind for f in findings]
    assert {name for name, rx in _COMPILED if rx.search(key)} == {"anthropic_key"}


# Checks that an AWS secret access key assigned in quotes beside an "aws ... secret" name
# is found as aws_secret_access_key, and that 40 characters without that name are not.
def test_an_aws_secret_access_key_is_found_by_its_name_and_quoted_value():
    value = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    found = scan_secrets(_added(f'AWS_SECRET_ACCESS_KEY = "{value}"'))
    assert "aws_secret_access_key" in {f.kind for f in found}, [f.kind for f in found]
    assert not scan_secrets(_added(f'checksum = "{value}"'))


# Checks that a finding carries the file, the line number in the new file and an excerpt.
def test_a_finding_names_the_file_and_line():
    findings = scan_secrets(_added("x = 1", 'K = "AKIAIOSFODNN7EXAMPLE"'))
    assert len(findings) == 1
    (found,) = findings
    assert found.file == "src/app.py"
    assert found.line_no == 2
    assert "AKIA" in found.excerpt


# Checks that ordinary code that reads tokens and passwords produces no finding, so the
#   scanner does not flag everything.
def test_ordinary_code_produces_nothing():
    clean = _added(
        "def handler(request):",
        "    token = request.headers.get('Authorization')",
        "    password = os.environ['DB_PASSWORD']",
        "    return {'ok': True}",
    )
    assert scan_secrets(clean) == []


# Checks that a diff that deletes a secret produces no finding.
def test_a_removed_secret_is_not_a_finding():
    patch = ('--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +0,0 @@\n'
             '-KEY = "AKIAIOSFODNN7EXAMPLE"\n')
    assert scan_secrets(patch) == []


# Checks that high-entropy placeholder values ("your_api_key_here", "changeme", "REDACTED",
#   "example") are suppressed by the allowlist of the generic rule.
@pytest.mark.parametrize("placeholder", [
    # Each value is high-entropy, so only the allowlist can suppress it. A
    # low-entropy placeholder is rejected by the entropy gate anyway, and the
    # test would then pass with the allowlist disabled.
    'API_KEY = "your_api_key_here_kQ8vZ2mR7xL4"',
    'SECRET = "changeme_kQ8vZ2mR7xL4nT6wY1pB"',
    'password = "REDACTED_kQ8vZ2mR7xL4nT6wY1pB"',
    'token = "example_kQ8vZ2mR7xL4nT6wY1pB9jH"',
])
def test_placeholders_are_allowed_through(placeholder):
    from harness.checks.secrets import _shannon_entropy
    value = placeholder.split("=")[-1].strip(' "')
    assert _shannon_entropy(value) >= 4.0, (
        "fixture is low-entropy, so the entropy gate would suppress it and "
        "this would not exercise the allowlist")
    assert scan_secrets(_added(placeholder)) == []


# Checks that a placeholder word in the name does not suppress a match of a published
#   credential format.
def test_the_allowlist_never_suppresses_a_structural_match():
    findings = scan_secrets(_added('example_key = "AKIAIOSFODNN7EXAMPLE"'))
    assert {f.kind for f in findings} == {"aws_access_key_id"}


# Checks that a generic assignment that matches the pattern (no spaces, long enough) but has
#   low entropy is not flagged.
def test_a_low_entropy_generic_assignment_is_not_flagged():
    assert scan_secrets(_added('password = "aaaaaaaaaaaaaaaaaaaa"')) == []


# Checks that a high-entropy generic assignment is flagged as generic_assignment, so the
#   test above does not pass only because the rule never fires.
def test_a_high_entropy_generic_assignment_is_flagged():
    findings = scan_secrets(_added('password = "kQ8vZ2mR7xL4nT6wY1pB9jH3sD5fG0aC"'))
    assert {f.kind for f in findings} == {"generic_assignment"}
