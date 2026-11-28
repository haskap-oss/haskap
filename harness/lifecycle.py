# harness/lifecycle.py
# Purpose: Owns a metered run's records from its first event to its last, however it ends.
# Used by: harness.cli, harness.agents.spec, harness.github.drafts (a drafting call's
#   own record).
#
# A run (`harness run`, `resume`) and a spec turn (`harness spec`, the UI's
# turns) share one frame, Metered.session, so both get SIGTERM handling and
# neither can leave a log with a start and no end:
#   * the SIGTERM handler is installed before the start event is written, so a
#     stop after the run exists becomes a task cancellation the caller can
#     record;
#   * the egress proxy is open for the whole session (self.proxy), and its calls
#     stay readable after it closes (self.proxy_calls);
#   * the start event is written inside the scope whose exit writes run_end,
#     exactly once;
#   * a heartbeat (harness.record.heartbeat) runs for the whole session, so a
#     reader can tell a working process from one that died.
# What each ending means (an interrupted ticket, a failed plan, a spec refusal)
# stays with the caller, which records it before leaving the session.

from __future__ import annotations

import asyncio
import contextlib
import signal
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

from harness.record import events
from harness.record.audit import AuditLog
from harness.record.budget import Ledger
from harness.record.observability import TraceLog, Tracer


# Makes SIGTERM cancel the current asyncio task for the duration of the block,
# as asyncio's runner does for Ctrl+C, so the stop reaches every call in flight
# and the run can still write its record.
# Inputs: terminated receives True when SIGTERM arrives.
# Side effects: Installs a loop signal handler and marks the loop; removes both
#   on exit, so a second SIGTERM while the record is written ends the process.
#   Does nothing when an outer block already handles it or the loop has no
#   signal support (not the main thread).
@contextlib.contextmanager
def stop_on_sigterm(terminated: list[bool]) -> Iterator[None]:
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    if getattr(loop, "_haskap_stop_on_sigterm", False):
        # An outer frame already turns SIGTERM into a cancellation of this
        # task's ancestor; installing again would remove it on the way out.
        yield
        return

    # Records the signal and cancels the task that entered the block.
    def on_sigterm() -> None:
        terminated.append(True)
        task.cancel()

    try:
        loop.add_signal_handler(signal.SIGTERM, on_sigterm)
    except (NotImplementedError, RuntimeError, ValueError):
        # Not the main thread, or no signal support: SIGTERM keeps its default.
        yield
        return
    loop._haskap_stop_on_sigterm = True
    try:
        yield
    finally:
        loop._haskap_stop_on_sigterm = False
        loop.remove_signal_handler(signal.SIGTERM)


# Returns: 128 plus SIGTERM's number when terminated is non-empty, else plus
#   SIGINT's (the shell's convention).
def interrupted_exit_code(terminated: list[bool]) -> int:
    return 128 + (signal.SIGTERM if terminated else signal.SIGINT)


# One run's record and meters: its audit log, trace log and ledger. Created per
# run; session() is the frame, end() writes run_end at most once.
class Metered:
    # Opens the run's audit log and tracer and creates its (empty) trace file.
    def __init__(self, *, runs_root: Path, run_id: str, ledger: Ledger) -> None:
        self.runs_root, self.run_id, self.ledger = Path(runs_root), run_id, ledger
        self.audit = AuditLog(self.runs_root, run_id)
        self.tracer = Tracer(TraceLog(self.runs_root, run_id))
        # Present from the start, empty until a span lands: a run refused or
        # stopped before any model call is still a whole record to archive.
        self.tracer.log.path.touch(exist_ok=True)
        self.terminated: list[bool] = []
        self.proxy = None
        self.proxy_calls: list = []
        self._ended = False
        self._t0 = time.monotonic()

    # Writes the run_end event with the ledger summary and active seconds, once.
    # Side effects: Calls the ledger's abandon() first when it has one, so calls
    #   still holding money become unresolved (at the larger of the hold and what
    #   the proxy saw spent). Later calls do nothing.
    def end(self) -> None:
        if not self._ended:
            abandon = getattr(self.ledger, "abandon", None)
            if abandon is not None:
                abandon()
            self.audit.record(events.RunEnd(
                spend=events.Spend(**self.ledger.summary()),
                active_seconds=round(time.monotonic() - self._t0, 1)))
            # Marked only once run_end is written: a failed write is tried again by a
            # later call.
            self._ended = True

    # The run's frame: starts a heartbeat, turns SIGTERM into cancellation, opens
    # the egress proxy, records start inside it, and writes run_end once however
    # the body ends.
    # Returns: An async context manager yielding this Metered.
    # Side effects: Writes audit records and the heartbeat; sets self.proxy and,
    #   on exit, self.proxy_calls.
    @contextlib.asynccontextmanager
    async def session(self, start: events.AuditEvent) -> AsyncIterator[Metered]:
        from harness.record.heartbeat import Heartbeat
        from harness.runtime.proxy import egress

        # Alive from before the first record to after the last: a reader that
        # sees a heartbeat marked ended and no outcome knows the process is
        # gone, and one that stops hearing it knows the same within minutes.
        beat = Heartbeat(self.runs_root / self.run_id, self.run_id).start()
        with stop_on_sigterm(self.terminated):
            try:
                with egress(runs_root=self.runs_root, run_id=self.run_id,
                            ledger=self.ledger) as proxy:
                    self.proxy = proxy
                    self.audit.record(start)
                    yield self
            finally:
                # Read once the proxy has stopped: a request it ended then,
                # still waiting on a provider, is among them.
                if self.proxy is not None:
                    self.proxy_calls = list(self.proxy.state.calls)
                try:
                    try:
                        self.end()
                    finally:
                        beat.stop()
                finally:
                    # The logs' held descriptors, closed now rather than whenever the
                    # garbage collector reaches this object (a process that runs many runs,
                    # a test worker, would hold them meanwhile). A later record reopens.
                    self.audit.close()
                    self.tracer.log.close()


# Returns: The stage a failure came from (its stage or haskap_stage attribute,
#   the latter stamped by harness.agents.sdk_stages as it passes a traced role
#   call), searching an ExceptionGroup's members; None when none names one.
def stage_of(exc: BaseException) -> str | None:
    stage = getattr(exc, "stage", None) or getattr(exc, "haskap_stage", None)
    if stage:
        return str(stage)
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            if (found := stage_of(inner)):
                return found
    return None


# Returns: How many round_start records the audit entries hold for ticket_id.
def rounds_started(entries: list[dict], ticket_id: str) -> int:
    return sum(1 for e in entries
               if e.get("event") == "round_start" and e.get("ticket_id") == ticket_id)
