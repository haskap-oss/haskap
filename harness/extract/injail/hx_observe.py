# harness/extract/injail/hx_observe.py
# Purpose: The recorder an instrumented clone's observe-only patches write to. Each call
#   appends one JSON line to the file named by HX_OBSERVE_FILE: a branch arm taken, a prompt
#   rendered, the tools offered with their schemas and the model settings, or a sub-agent
#   call. With HX_OBSERVE_FILE unset every call does nothing. It never raises and never
#   returns anything the patched code could act on, so a patched program behaves the same.
# Used by: the patched copies made by harness.extract.clone (imported as
#   ``import hx_observe as _hx``; its folder is put on PYTHONPATH by harness.extract), inside
#   an entry's jail or under the upstream test suite. Standard library only: it runs under
#   the entry's own Python.

from __future__ import annotations

import json
import os
import threading
import time

_LOCK = threading.Lock()


# Appends one event (best effort: a recorder failure is swallowed, never the program's).
def _write(event: dict) -> None:
    path = os.environ.get("HX_OBSERVE_FILE")
    if not path:
        return
    try:
        line = json.dumps({**event, "pid": os.getpid(), "at": time.time()}, default=repr)
        with _LOCK, open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:  # noqa: BLE001, S110 - observing must never change the program
        pass


# A branch point ``site`` took ``arm`` (``detail``: anything worth keeping, e.g. a type name).
def arm(site: str, which: str, detail: str = "") -> None:
    _write({"ev": "arm", "site": site, "arm": which, "detail": detail})


# A prompt was rendered for ``role`` (system, user, ...) with this exact text.
def prompt(role: str, content) -> None:
    _write({"ev": "prompt", "role": role, "content": content})


# The model was offered ``tools`` (their full schemas) with ``settings`` and ``model``.
def offered(tools, settings=None, model: str = "") -> None:
    _write({"ev": "offered", "tools": tools, "settings": settings or {}, "model": model})


# A sub-agent ``name`` was called with ``inputs``.
def subagent(name: str, inputs=None) -> None:
    _write({"ev": "subagent", "name": name, "inputs": inputs})
