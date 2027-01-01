# Taking codes and keys out of a long line takes a time that grows with the line, not with its square: a run's own
# output is such a text, and an agent writes it.

import time

import pytest

from harness.record import redaction


@pytest.mark.parametrize("line", ["Your sign-in code is " + "123456 " * 40_000,
                                  "verification code: " + "481920, " * 40_000,
                                  "login\n" + " " * 140_000 + "123456 " * 20_000,
                                  "verification code: " + "\n".join(["481920 x"] * 40_000)],
                         ids=["a cue", "a list", "after many spaces", "many lines"])
def test_a_long_line_of_numbers_is_done_soon(line):
    start = time.monotonic()
    redaction.redact(line)
    assert time.monotonic() - start < 2    # (About 0.05 s; each number looking at the rest of the line took 9 s.)
