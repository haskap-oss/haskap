# adapters/bambooai_adapter/shim/haskap_bamboo_steps.py
# Purpose: Has BambooAI (unmodified) say on its output as each of its steps begins, one plain line
#   each, which Haskap's live graph reads (manifest.yaml signals): with its web output manager it
#   sends its own progress (its turns, cells, look-ups, figures, rewrite and replay) to its page
#   alone. The lines are printed from the events it makes for that page (BambooAI._emit), its new
#   kernel (the data loaded into it) and its report's number checks.
# Used by: shim/haskap_bamboo_run.py and shim/haskap_bamboo_app.py, inside the jail.

from __future__ import annotations

import functools

LOADING = "Loading your data"
CHECKING = "Checking the report's numbers"


# Says ``line`` on its output, at once.
def say(line: str) -> None:
    print(line, flush=True)


# Returns: The line for event ``ev`` of its session's stream, or "" for one that begins no step.
def line_of(ev: dict) -> str:
    kind = ev.get("type")
    if ev.get("turn") == "figures" and kind in ("turn_start", "cell_start"):
        return "Drawing the report's figures" if kind == "turn_start" else ""
    if kind == "turn_start":
        return ("Rewriting the report in plain language" if ev.get("rewrite") else
                "Reviewing its own work" if ev.get("review") else "Choosing its next action")
    if kind == "lookup_start":
        return "Searching the web" if ev.get("kind") == "search" else "Reading a source"
    return {"cell_start": "Running a notebook cell",
            "replay_start": "Running its cells again in a fresh process"}.get(kind, "")


# Has ``owner.name`` print the line ``of`` gives for its arguments each time it begins.
# Side effects: Wraps it in this process.
def _before(owner, name: str, of) -> None:
    call = getattr(owner, name)

    @functools.wraps(call)
    def wrapped(*args, **kwargs):
        line = of(*args)
        if line:
            say(line)
        return call(*args, **kwargs)

    setattr(owner, name, wrapped)


# Has each of its steps say that it begins, in this process.
def say_steps() -> None:
    from analyst import report
    from bambooai.bambooai import BambooAI

    _before(BambooAI, "_emit", lambda _self, ev: line_of(ev))
    _before(BambooAI, "_new_kernel", lambda _self: LOADING)
    _before(report, "guard_technical", lambda *_a: CHECKING)
    _before(report, "guard_rewrite", lambda *_a: CHECKING)
