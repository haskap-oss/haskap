# harness/record/check_provenance.py
# Purpose: Reads the counts a test runner's own output reports, and bounds how much of a
#   runner's output is kept.
# Used by: harness.runtime.testing.

from __future__ import annotations

import re

# How much of a runner's output is kept (head and tail).
LOG_CHARS = 60_000
# pytest's closing summary ("1 failed, 9 passed, 2 skipped in 0.42s"), with or without `=` rules.
_SUMMARY = re.compile(r"^[= ]*(\d+ [a-z]+(?:, \d+ [a-z]+)*) in [\d.]+s\b", re.MULTILINE)
_COUNT = re.compile(r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed)\b")
_COUNT_KEY = {"passed": "passed", "failed": "failed", "skipped": "skipped", "error": "errors",
              "errors": "errors", "xfailed": "skipped", "xpassed": "passed"}


# Returns: the counts pytest's closing summary line reports ({"passed", "failed", "skipped",
#   "errors"}: the keys it names, xfailed counted as skipped, xpassed as passed; passed and
#   failed are 0 when it does not name them, as that line names every outcome that occurred),
#   from the last such line of output; {} when there is none (another runner, no summary).
def counts_from_output(output: str) -> dict:
    found: dict = {}
    for m in _SUMMARY.finditer(output or ""):
        got: dict = {}
        for n, word in _COUNT.findall(m.group(1)):
            got[_COUNT_KEY[word]] = got.get(_COUNT_KEY[word], 0) + int(n)
        found = {"passed": 0, "failed": 0, **got} if got else found
    return found
