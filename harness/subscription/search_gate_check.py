# harness/subscription/search_gate_check.py
# Purpose: Checks that Haskap's search hook answers in the runtime's sandbox before a session is granted search.
# Used by: harness.subscription.codex_runtime, harness.subscription.kimi_runtime (``check`` at session
#   start, ``late`` when answering a hook's question).
# The Kimi Code CLI and Codex run Haskap's ``PreToolUse`` hook (``search_gate_hook``)
# before each search and send nothing it blocks, but both let the call run when the
# hook cannot start, is killed or times out: the hook fails open. Under strict search
# limits a session is therefore granted search
# only after ``check`` passes: the hook's own command, run in the runtime's own
# sandbox, asked twice about a made-up search, followed Haskap's yes (exit 0) and its
# no (exit 2). Neither runtime calls its hook without a model turn, so the check runs
# the hook as the runtime would, not through the runtime. Not covered (said in
# ``routes.ENFORCEMENT``): a hook that passed and later fails to start, is killed or
# stalls past the runtime's time limit lets that one call run; the runtimes then stop
# the turn under strict limits and turn search off for the session.

from __future__ import annotations

import json
import shlex
import subprocess
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from harness.runtime import file_lock
from harness.runtime.run_env import subprocess_env

# The check's session directories are named so; never a runtime's session id.
PREFIX = "haskap-check-"
# The most one question of the check may take (the hook's start in its
# sandbox, its question, Haskap's answer and its exit).
CHECK_SECONDS = 20.0
# How long before the hook stops waiting (``search_gate_hook.WAIT_SECONDS``)
# Haskap stops answering yes: a later yes could be read by no hook, and the
# search would be counted although nothing was sent.
LATE_MARGIN_SECONDS = 5.0
REFUSAL = "Haskap's start check: this search is refused."


# Whether the hook that wrote ``ask`` has stopped, or is within
# ``LATE_MARGIN_SECONDS`` of stopping, waiting for an answer; True when ``ask``
# cannot be read. A late question gets no yes, so no search is counted for it.
def late(ask: Path, now: float | None = None) -> bool:
    from harness.subscription import search_gate_hook

    try:
        age = (time.time() if now is None else now) - ask.stat().st_mtime
    except OSError:
        return True
    return age > search_gate_hook.WAIT_SECONDS - LATE_MARGIN_SECONDS


# Runs the hook once with a made-up search on stdin and answers its question.
# Inputs: ``answer`` is written once the hook asks; a question that is not the one
#   sent gets ``REFUSAL`` instead.
# Returns: (asked, exit code, last 300 characters of stderr); the exit code is None
#   (and stderr "") when the hook outlived ``timeout`` and was killed.
# Side effects: Starts the hook process in a new session with a minimal environment;
#   writes the answer file atomically.
def _ask(argv: list[str], here: Path, sid: str, call: str, *, tool_name: str, id_key: str,
         answer: str, timeout: float) -> tuple[bool, int | None, str]:
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", start_new_session=True,
                            env=subprocess_env({"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                                               harness_tools=False))
    asked = False
    try:
        try:
            proc.stdin.write(json.dumps({"session_id": sid, "tool_name": tool_name, id_key: call,
                                         "tool_input": {"query": "Haskap start check"}}))
            proc.stdin.close()
        except OSError:
            pass
        deadline = time.monotonic() + timeout
        ask, out = here / f"ask-{call}.json", here / f"answer-{call}"
        while time.monotonic() < deadline and proc.poll() is None and not asked:
            try:
                q = json.loads(ask.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                time.sleep(0.02)
                continue
            asked = q.get("tool_call_id") == call and q.get("tool_name") == tool_name
            tmp = out.with_suffix(".tmp")
            tmp.write_text(answer if asked else REFUSAL, encoding="utf-8")
            tmp.replace(out)
        rc = proc.wait(timeout=max(0.1, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        return asked, None, ""
    err = (proc.stderr.read() if proc.stderr else "") or ""
    return asked, rc, err.strip()[-300:]


# Checks the hook, run as ``command`` inside ``jail`` (the runtime's sandbox), with a
# yes question then a no question in a fresh session directory under ``gate_root``.
# Inputs: ``tool_name`` and ``id_key`` name the search and its call id as the
#   runtime does.
# Returns: "" when the hook followed both answers; otherwise the reason in plain words.
# Errors: Does not raise; any failure becomes the reason.
# Side effects: Starts the hook twice; removes its session directory afterwards.
def check(command: str, gate_root: Path, *, tool_name: str, id_key: str,
          jail: Callable[[list[str]], list[str]] | None = None,
          timeout: float = CHECK_SECONDS) -> str:
    try:
        argv = shlex.split(command)
    except ValueError:
        argv = []
    if not argv:
        return "Haskap's search hook has no command"
    sid = PREFIX + uuid.uuid4().hex[:16]
    here = Path(gate_root) / sid
    try:
        here.mkdir(parents=True, exist_ok=True, mode=0o700)
        argv = jail(argv) if jail is not None else argv
        for call, answer, want in (("check-yes", "allow", 0), ("check-no", REFUSAL, 2)):
            asked, rc, err = _ask(argv, here, sid, call, tool_name=tool_name, id_key=id_key,
                                  answer=answer, timeout=timeout)
            if rc is None:
                return f"Haskap's search hook did not finish within {int(timeout)} s"
            if not asked:
                return ("Haskap's search hook did not start or did not ask (exit "
                        f"{rc}{': ' + err if err else ''})")
            if rc != want:
                return (f"Haskap's search hook answered {'yes' if want == 0 else 'no'} with exit "
                        f"{rc}, not {want}")
    except Exception as exc:  # noqa: BLE001 - any failure of the check: no search
        return f"Haskap's search hook could not be checked ({type(exc).__name__}: {exc})"[:300]
    finally:
        file_lock.rmtree(here, ignore_errors=True)
    return ""
