# harness/ui/token_pause.py
# Purpose: Labels a run paused at a token limit as a token pause, not as an agent out of requests.
# Used by: harness.ui.pause_words, harness.ui.reader, harness.ui.server, harness.ui.troubleshooting.
#
# A call stopped at a token limit (harness.subscription.token_enforcement) pauses the
# run as an agent at its request bound does (status escalated_request_bound, a
# request_bound checkpoint), so it is resumable and nothing moves to a backup. Which
# limit stopped it is the checkpoint's failure code: a request too large for its
# model's window, or the task's token usage limit. phase() gives the run's phase that
# label, so the run list and the run header do not say the agent used all its requests.

from __future__ import annotations

import contextlib
from pathlib import Path

from harness.subscription.token_enforcement import CONTEXT_CODE, RUN_INPUT_CODE

STATUS = "escalated_request_bound"
LABEL = {CONTEXT_CODE: "Paused: a request is too large for its model",
         RUN_INPUT_CODE: "Paused: the task's token usage limit is reached"}
NEXT = ("Its work is saved. Resume goes on from there; if the same limit would stop it "
        "again, raise the Task token usage limit in Settings → Execution first, or give "
        "the agent a model with a larger window.")


# Returns the failure code (a key of LABEL) of the latest checkpoint of run_dir when it
# is a request_bound checkpoint stopped at a token limit; "" otherwise, including when
# run_dir is None or the checkpoint cannot be read (errors are suppressed).
def code_of(run_dir: Path | str | None) -> str:
    if run_dir is None:
        return ""
    from harness.record import checkpoints

    content: dict = {}
    with contextlib.suppress(Exception):   # a label, never a reason the page fails
        content = (checkpoints.latest(Path(run_dir)) or {}).get("content") or {}
    if content.get("kind") != "request_bound":
        return ""
    code = str((content.get("failure") or {}).get("code") or "")
    return code if code in LABEL else ""


# Returns ph with the token pause's "label", "next" and "token_limit" (its code) when
# status is STATUS and the run's checkpoint names a token limit; otherwise ph unchanged.
def phase(run_dir, status: str, ph: dict) -> dict:
    if status != STATUS or not isinstance(ph, dict):
        return ph
    code = code_of(run_dir)
    return {**ph, "label": LABEL[code], "next": NEXT, "token_limit": code} if code else ph


__all__ = ("LABEL", "code_of", "phase")
