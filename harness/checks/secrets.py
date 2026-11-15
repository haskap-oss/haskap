# harness/checks/secrets.py
# Purpose: Pattern and entropy scan for secret-shaped strings in diffs and in plain text.
# Used by: harness.decide.checks (re-exports scan_secrets, used by harness.pipeline),
#   harness.decide.archive (scan_lines), harness.record.redaction (_COMPILED).
#   Also harness.checks.candidate (scan_secrets).
#   Moved from harness.decide.checks.secrets, kept there as a re-export of this module for the old
#   system until it is deleted.
# scan_secrets reads a unified diff and scans only added lines: a diff that removes a
# secret should not be blocked for containing one. harness.pipeline runs it on every
# candidate's full gate diff (what would ship, not one round's delta); a finding makes the
# secrets_scan check false, which fails the gate when secrets_scan is a required check.
# scan_lines scans every line of a text (archived artifacts, harness.decide.archive).
# Detection is limited to the patterns below plus an entropy test for generic
# assignments; a secret in another shape is not found. No model is involved, so no builder
# or reviewer text can change the result.

from __future__ import annotations

import math
import re
from dataclasses import dataclass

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
_ALLOW = re.compile(
    r"(?i)(example|dummy|placeholder|redacted|changeme|your[_-]?\w*here|"
    r"xxx+|<[^>]+>|\$\{[^}]+\}|os\.getenv|getenv\(|process\.env|fake|sample|test[_-]?key)"
)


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
def _shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    counts: dict[str, int] = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


# Returns: (file, new line number, text) for each added line of a unified diff; the file is
#   the "+++ " header's path without its a/ or b/ prefix ("<unknown>" before any header).
# Lines are split at "\n" only, as git writes them. Inside a hunk (the line counts its "@@"
# header gives) every line is content, so an added line whose text starts with "++ " is
# scanned like any other; "--- " and "+++ " are file headers only between hunks. A line
# starting with "+" outside a hunk is scanned too.
def _added_lines(patch: str) -> list[tuple[str, int, str]]:
    out: list[tuple[str, int, str]] = []
    current = "<unknown>"
    new_lineno = 0
    old_left = new_left = 0
    for raw in patch.split("\n"):
        if old_left > 0 or new_left > 0:
            if raw.startswith("+"):
                out.append((current, new_lineno, raw[1:]))
                new_lineno += 1
                new_left -= 1
            elif raw.startswith("-"):
                old_left -= 1
            elif not raw.startswith("\\"):
                new_lineno += 1
                old_left -= 1
                new_left -= 1
            continue
        if raw.startswith("+++ "):
            path = raw[4:].strip()
            current = path[2:] if path.startswith(("a/", "b/")) else path
            continue
        if raw.startswith("--- "):
            continue
        if raw.startswith("@@"):
            m = re.match(r"@@+ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", raw)
            if m:
                old_left = int(m.group(1)) if m.group(1) is not None else 1
                new_lineno = int(m.group(2))
                new_left = int(m.group(3)) if m.group(3) is not None else 1
            else:
                m = re.search(r"\+(\d+)", raw)
                new_lineno = int(m.group(1)) if m else 0
            continue
        if raw.startswith("+"):
            out.append((current, new_lineno, raw[1:]))
            new_lineno += 1
        elif not raw.startswith("-"):
            new_lineno += 1
    return out


# Scans every line of a text that is not a diff (a span file, an audit log), with the same
#   patterns and entropy test as scan_secrets.
# Returns: At most one finding per line.
def scan_lines(
    text: str, *, file: str = "<text>", entropy_threshold: float = 4.0
) -> list[SecretFinding]:
    findings: list[SecretFinding] = []
    for line_no, text_line in enumerate(text.splitlines(), 1):
        finding = _match_line(text_line, file, line_no, entropy_threshold)
        if finding is not None:
            findings.append(finding)
    return findings


# Returns: The finding for the first pattern that matches the line, or None. Only
#   generic_assignment is subject to the placeholder allowlist and the entropy threshold
#   (a structural match such as an AWS key id or a private key block is never suppressed).
def _match_line(
    text: str, file: str, line_no: int, entropy_threshold: float
) -> SecretFinding | None:
    for kind, rx in _COMPILED:
        if not rx.search(text):
            continue
        if kind == "generic_assignment":
            # The placeholder allowlist only softens this fuzzy heuristic.
            # It must never suppress a structural match (an AWS key ID, a
            # private key block), or naming a real credential
            # "example_key" would walk it straight past the scanner.
            if _ALLOW.search(text):
                continue
            # Only flag high-entropy values, so `password = "not a secret"`
            # does not drown the signal.
            value = text.split("=")[-1].split(":")[-1].strip(" '\"")
            if _shannon_entropy(value) < entropy_threshold:
                continue
        return SecretFinding(
            kind=kind, file=file, line_no=line_no,
            excerpt=(text.strip()[:60] + "...") if len(text) > 60 else text.strip(),
        )
    return None


# Returns: Every suspected secret on the added lines of the unified diff `patch`, at most
#   one finding per line.
def scan_secrets(patch: str, *, entropy_threshold: float = 4.0) -> list[SecretFinding]:
    findings: list[SecretFinding] = []
    for file, line_no, text in _added_lines(patch):
        finding = _match_line(text, file, line_no, entropy_threshold)
        if finding is not None:
            findings.append(finding)
    return findings
