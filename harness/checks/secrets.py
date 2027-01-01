# harness/checks/secrets.py
# Purpose: Pattern and entropy scan for secret-shaped strings in diffs and in plain text.
# Used by: harness.checks.candidate, harness.record.redaction.
# scan_secrets reads a unified diff and scans only added lines: a diff that removes a
# secret should not be blocked for containing one; a finding makes the secrets_scan check
# false, which fails the gate when secrets_scan is a required check. The scan itself is in Rust:
# harness/platform/shared/native/src/checks/secrets.rs.
# Detection is limited to the patterns below plus an entropy test for generic
# assignments; a secret in another shape is not found. No model is involved, so no builder
# or reviewer text can change the result.

from __future__ import annotations

import re
from dataclasses import dataclass

from harness.platform import native

_PATTERNS: tuple[tuple[str, str], ...] = (
    ("aws_access_key_id", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("aws_secret_access_key", r"(?i)aws.{0,20}secret.{0,20}['\"][0-9a-zA-Z/+]{40}['\"]"),
    ("github_token", r"\bgh[pousr]_[0-9A-Za-z]{36,}\b"),
    ("github_fine_grained", r"\bgithub_pat_[0-9A-Za-z_]{60,}\b"),
    ("slack_token", r"\bxox[abprs]-[0-9A-Za-z-]{10,}\b"),
    ("stripe_key", r"\b[sr]k_(?:live|test)_[0-9A-Za-z]{16,}\b"),
    ("google_api_key", r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    # The anthropic_key pattern comes first and openai_key refuses an "sk-ant-" start, so an
    # Anthropic key is labelled anthropic_key whichever rule a caller tries first.
    ("anthropic_key", r"\bsk-ant-[0-9A-Za-z_\-]{32,}\b"),
    ("openai_key", r"\bsk-(?!ant-)(?:proj-)?[0-9A-Za-z_\-]{32,}\b"),
    ("private_key_block", r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
    ("jwt", r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),
    ("basic_auth_url", r"://[^/\s:@]+:[^/\s:@]{6,}@"),
    (
        "generic_assignment",
        (
            r"(?i)\b(?:api[_-]?key|secret|passwd|password|token|credential)s?\b"
            r"\s*[:=]\s*['\"][^'\"\s]{12,}['\"]"
        ),
    ),
)

_COMPILED = tuple((name, re.compile(p)) for name, p in _PATTERNS)

# Values that look secret-shaped but are placeholders, not credentials.
_ALLOW = (
    r"(?i)(example|dummy|placeholder|redacted|changeme|your[_-]?\w*here|"
    r"xxx+|<[^>]+>|\$\{[^}]+\}|os\.getenv|getenv\(|process\.env|fake|sample|test[_-]?key)"
)

# From how many bits a character on a generic assignment's value counts as a key.
ENTROPY = 4.0

_RULES = native.part("secrets")
_SCANNER = _RULES.Scanner(list(_PATTERNS), _ALLOW)


# One suspected secret: its pattern `kind`, file and line. `excerpt` is the start of the
# matching line and can contain the secret itself, so callers record only kind, file and
# line, never the excerpt.
@dataclass(frozen=True)
class SecretFinding:
    kind: str
    file: str
    line_no: int
    excerpt: str


# Returns: The Shannon entropy of `s` in bits per character (0.0 for "").
_shannon_entropy = _RULES.entropy


# Returns: Every suspected secret on the added lines of the unified diff `patch`, at most
#   one finding per line. A line holding the value of one of the person's keys for runs
#   (harness.runtime.run_keys; ``known``: {value: name}, read from there when None) is a
#   "run_key" finding whatever its shape, its excerpt naming the key, never its value.
def scan_secrets(patch: str, *, entropy_threshold: float = ENTROPY,
                 known: dict[str, str] | None = None) -> list[SecretFinding]:
    if known is None:
        known = _run_key_values()
    names = list(known.values())
    return [SecretFinding(kind=kind, file=file, line_no=line_no,
                          excerpt=f"the value of your key {names[int(said)]}"
                          if kind == "run_key" else said)
            for kind, file, line_no, said
            in _SCANNER.scan(patch, entropy_threshold, list(known))]


# Returns: scan_secrets() of the change ``diff`` (harness.models.Diff), the files in it that are no text included.
def scan_change(diff, *, known: dict[str, str] | None = None) -> list[SecretFinding]:
    if known is None:
        known = _run_key_values()
    return scan_secrets(diff.patch, known=known) + (scan_secrets(diff.keys, known=known) if diff.keys else [])


# Returns: What looks for keys in a content that is no text, given piece by piece (.feed(bytes), then .end():
#   harness/platform/shared/native/src/runtime/changed.rs), the person's own (_run_key_values) among them.
def hunt():
    return native.part("changed").Look(_SCANNER, list(_run_key_values()), ENTROPY)


# Returns: {value: name} of the person's keys for runs; {} when they cannot be read.
def _run_key_values() -> dict[str, str]:
    try:
        from harness.runtime import run_keys

        return run_keys.by_value()
    except Exception:  # noqa: BLE001 - no keys read: the shapes are still scanned
        return {}
