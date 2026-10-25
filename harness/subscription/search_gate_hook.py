# harness/subscription/search_gate_hook.py
# Purpose: Standalone PreToolUse hook that asks Haskap, through files, whether a runtime's web search may run.
# Used by: copied into the runtime's home and configured as its hook by harness.subscription.kimi_server and
#   harness.subscription.codex_runtime (``GATE_HOOK``); harness.subscription.search_gate_check reads
#   ``WAIT_SECONDS``.
# The Kimi Code CLI's ``PreToolUse`` hook for ``WebSearch``, and Codex's for its
# standalone search (``codex_runtime.GATE_TOOL``). The runtime runs it inside its
# sandbox as ``python3 -I search_gate_hook.py <gate root>`` with the hook's JSON on
# stdin (``session_id``, ``tool_name``, the call id as ``tool_call_id`` or
# ``tool_use_id``, ``tool_input``). It writes the question to
# ``<gate root>/<session id>/ask-<call id>.json`` and waits for ``answer-<call id>``
# beside it (``allow`` or a reason), which Haskap decides against the session's
# allowance and the run's searches (``kimi_runtime.AcpRuntime._gate``,
# ``codex_runtime.AppServer._gate``). Exit 0 lets the search run; exit 2 with the
# reason on stderr blocks it. Everything else (no session directory, no answer in
# time, an unreadable question, any error of its own) also exits 2: both pinned
# runtimes were seen to let a call run on any other exit code. Standard library
# only: it runs under the system Python, isolated (``-I``).

from __future__ import annotations

import json
import os
import re
import sys
import time

WAIT_SECONDS = 60.0
POLL_SECONDS = 0.02


# Writes ``reason`` to stderr and returns the blocking exit code.
# Returns: 2.
def _block(reason: str) -> int:
    sys.stderr.write(reason.strip() + "\n")
    return 2


# Asks about the search described on stdin and waits up to ``WAIT_SECONDS``.
# Inputs: ``argv[1]`` is the gate root. Session and call ids must match
#   ``[A-Za-z0-9_.:-]{1,200}`` (and the session not be ``.`` or ``..``).
# Returns: 0 only for an ``allow`` answer; 2 for every other outcome.
# Errors: File errors writing the question propagate (``run`` turns them into 2).
# Side effects: Writes the question file atomically (``.tmp`` then ``os.replace``);
#   writes the block reason to stderr.
def main(argv: list[str]) -> int:
    if len(argv) != 2:
        return _block("Haskap's search gate was started without its directory.")
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return _block("Haskap's search gate could not read the search it was asked about.")
    sid = str(data.get("session_id") or "")
    # The Kimi Code CLI names the call ``tool_call_id``; Codex ``tool_use_id``.
    cid = str(data.get("tool_call_id") or data.get("tool_use_id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", sid) or not re.fullmatch(
            r"[A-Za-z0-9_.:-]{1,200}", cid) or sid in (".", ".."):
        return _block("Haskap's search gate did not recognise this session or call.")
    here = os.path.join(argv[1], sid)
    if not os.path.isdir(here):
        return _block("Web search is not allowed in this session.")
    name = cid.replace(":", "_")
    ask = os.path.join(here, f"ask-{name}.json")
    tmp = ask + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"tool_call_id": cid, "tool_name": str(data.get("tool_name") or ""),
                   "tool_input": data.get("tool_input") if isinstance(
                       data.get("tool_input"), dict) else {}}, fh)
    os.replace(tmp, ask)
    answer = os.path.join(here, f"answer-{name}")
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        try:
            with open(answer, encoding="utf-8") as fh:
                said = fh.read().strip()
        except OSError:
            time.sleep(POLL_SECONDS)
            continue
        return 0 if said == "allow" else _block(said or "Haskap did not allow this search.")
    return _block("Haskap did not answer in time; the search was not run.")


# Runs ``main`` so that any exception of its own also blocks the search.
# Returns: ``main``'s exit code, or 2 on any exception (even when stderr fails).
def run(argv: list[str]) -> int:
    try:
        return main(argv)
    except BaseException as exc:  # noqa: BLE001 - every failure blocks the search
        try:
            return _block("Haskap's search gate failed (" + type(exc).__name__
                          + "); the search was not run.")
        except BaseException:  # noqa: BLE001 - not even stderr: still a block
            return 2


if __name__ == "__main__":
    sys.exit(run(sys.argv))
