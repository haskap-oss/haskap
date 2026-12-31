# harness/checks/version_ranges.py
# Purpose: Which release of a package a dependency's version rule would install: the newest one it allows.
# Used by: harness.checks.packages.
# Reads the rules of requirement files, pyproject.toml, package.json, Cargo.toml and Gemfile as one small
# language of comparisons. What it does not understand is said (Unread), never guessed. The rules are in Rust:
# harness/platform/shared/native/src/checks/version_ranges.rs.

from __future__ import annotations

from harness.platform import native

_RULES = native.part("version_ranges")


# A version rule that is not understood.
class Unread(ValueError):
    pass


# Returns: ``version`` as something to compare: its numbers (without zeros at the end), whether it is a
#   final release, and what follows them that sets it apart (rc.1, post1); None when it is no version.
def key(version: str) -> tuple | None:
    return _RULES.key(str(version))


# Returns: The newest of ``versions`` that ``rule`` allows, "" when it allows none. ``style`` is whose rules
#   they are where they differ: "cargo", "npm" or "" (Python, Ruby). A trial release counts only when the
#   rule names one, or when there is no other.
# Errors: Unread.
def newest(versions: list[str], rule: str, *, style: str = "") -> str:
    at, unread = _RULES.newest([str(v) for v in versions], str(rule or ""), style)
    if unread is not None:
        raise Unread(unread or rule)
    return "" if at is None else versions[at]


__all__ = ("Unread", "key", "newest")
