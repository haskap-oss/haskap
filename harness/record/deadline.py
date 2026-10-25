# harness/record/deadline.py
# Purpose: A wall-clock ceiling on a run, beside the cost ceiling in harness.record.budget.
# Used by: harness.cli, harness.pipeline.
# The budget bounds cost; this bounds time. A provider that hangs rather than errors
# spends no tokens, so a cost ceiling never notices it. Two ceilings bound different
# things: per role, `asyncio.timeout` around each role call in harness.agents.sdk_stages
# (it catches a hang inside one role and raises, taking the provider-failure path);
# per run, this class, checked between stages by harness.pipeline and harness.cli
# (it escalates with reason "deadline" rather than raising, so work already charged
# and recorded is kept). STALL_SECONDS in harness.ui.reader only marks a run "stalled"
# on the page; it bounds nothing.

from __future__ import annotations

import time
from collections.abc import Callable


# Wall-clock ceiling for one run, measured from construction plus the active time of the
# runs this one continues (`used`). `expired()` is a question, not an exception: callers
# decide to escalate. `clock` is injectable so tests do not depend on real time.
class Deadline:
    # Inputs: seconds is the ceiling; clock returns monotonic seconds; used is the active
    #   time already spent by the runs this one continues (time paused between runs is not
    #   in it), so a resume does not restart the ceiling.
    def __init__(
        self, seconds: float, *, clock: Callable[[], float] = time.monotonic,
        used: float = 0.0,
    ) -> None:
        self._clock = clock
        self._seconds = float(seconds)
        self._started = clock()
        # Active time the runs this one continues already used. A resume is
        # the same task continued: a fresh clock on every resume would make
        # the ceiling a ceiling per process, not per task. Time spent paused
        # between runs is not in it.
        self._used = float(used)

    # The ceiling in seconds.
    @property
    def seconds(self) -> float:
        return self._seconds

    # The active seconds carried in from the runs this one continues.
    @property
    def used_before(self) -> float:
        return self._used

    # Returns: Seconds used: the earlier runs' active time plus this process's time since construction.
    def elapsed(self) -> float:
        return self._used + (self._clock() - self._started)

    # Returns: Seconds left before the ceiling (negative once past it).
    def remaining(self) -> float:
        return self._seconds - self.elapsed()

    # Returns: True when no time remains (a ceiling of 0 is expired at once).
    def expired(self) -> bool:
        # `<= 0`, so a ceiling of zero is expired immediately rather than
        # meaning "no ceiling". A caller that wants no ceiling passes no
        # Deadline at all; a zero here is a misconfiguration, and reading it
        # as "unlimited" is how a ceiling silently stops being one.
        return self.remaining() <= 0

    # Returns: The escalation text, naming both the elapsed and the ceiling seconds (and the
    #   carried-in seconds when there are any).
    def detail(self) -> str:
        carried = (f", {self._used:.0f}s of it in the runs this one continues"
                   if self._used else "")
        return (
            f"wall-clock ceiling reached: {self.elapsed():.0f}s elapsed of "
            f"{self._seconds:.0f}s{carried}"
        )
