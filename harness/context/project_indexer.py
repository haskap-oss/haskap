# harness/context/project_indexer.py
# Purpose: Keeps the project context index up to date in the background of the UI server: a first build after start, a pass soon after each change, and a slow periodic pass.
# Used by: harness.ui.server, harness.context.planner_context.
# The Indexer is a daemon thread over harness.context.project_index.Index.scan. Its first pass
# starts when the server starts and runs in bounded steps (BUDGET_S each, then it yields), so
# startup is not delayed and the index state says how far it is ("building", indexed of
# known). wake() asks for a pass soon (DEBOUNCE_S after the last wake, so a burst of changes
# costs one pass); without a wake it passes every EVERY_S. Page reads never scan: only these
# passes and a turn's own freshness check (harness.context.project_context) write the index.
# A pass reads records only, asks no model or provider and runs no git; an error is printed
# and the next pass tries again.

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

EVERY_S = 60.0
DEBOUNCE_S = 2.0
BUDGET_S = 2.0
# The pause between two bounded steps of one pass.
YIELD_S = 0.05


# Returns: The run roots of a configuration as the index reads them:
#   [("live", runs root), ("archive", archive root)].
def roots_of(config) -> list[tuple[str, Path]]:
    return [("live", Path(config.runs_root)), ("archive", Path(config.resolved_archive_root))]


# The background indexer of one UI server (module description). state is the UIState: its
# tickets_root and roots ([(label, path)]) are read at each pass.
class Indexer:
    # Not started.
    def __init__(self, state, *, every: float = EVERY_S, debounce: float = DEBOUNCE_S,
                 budget_s: float = BUDGET_S) -> None:
        self.state, self.every, self.debounce, self.budget_s = state, every, debounce, budget_s
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._index = None
        self.passes = 0
        self.last: dict | None = None
        self.error = ""

    # Starts the thread once; its first pass runs at once.
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="project-context-index",
                                            daemon=True)
            self._thread.start()

    # Asks for a pass soon (after a change: a message, a run, a move, Trash, ...).
    def wake(self) -> None:
        self._wake.set()

    # Stops the thread after the step in progress; waits up to wait seconds for it to end.
    def stop(self, wait: float = 0.0) -> None:
        self._stop.set()
        self._wake.set()
        if wait and self._thread is not None:
            self._thread.join(wait)

    # Returns: The index state (Index.state) with "passes", "last" (the last step's scan
    #   answer) and "error" (the last pass's error, "").
    def status(self) -> dict:
        idx = self._index
        base = idx.state() if idx is not None else {
            "ready": False, "indexed": 0, "known": 0, "building": True, "fts": False,
            "problem": ""}
        return {**base, "passes": self.passes, "last": self.last, "error": self.error}

    # Runs one whole pass: bounded steps until nothing in scope is stale or it is stopped.
    # Returns: the last step's scan answer.
    def run_pass(self) -> dict:
        from harness.context.project_index import Index

        if self._index is None:
            self._index = Index.open(Path(self.state.tickets_root))
        out: dict = {}
        while not self._stop.is_set():
            out = self._index.scan(Path(self.state.tickets_root), list(self.state.roots),
                                   budget_s=self.budget_s)
            self.last = out
            if out.get("pending", 0) <= 0:
                break
            time.sleep(YIELD_S)
        self.passes += 1
        return out

    # Passes until stopped: the first at once, then after a wake (debounced) or every EVERY_S.
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_pass()
                self.error = ""
            except Exception as exc:  # noqa: BLE001 - the next pass tries again
                self.error = f"{type(exc).__name__}: {exc}"
                print(f"project context index: {self.error}", file=sys.stderr)
            self._wake.wait(self.every)
            if self._stop.is_set():
                break
            if self._wake.is_set():
                # Debounce: further wakes within the window join this pass.
                while not self._stop.is_set():
                    self._wake.clear()
                    if not self._wake.wait(self.debounce):
                        break
            self._wake.clear()
        if self._index is not None:
            self._index.close()
