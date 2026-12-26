# adapters/jcode_adapter/asking.py
# Purpose: What jcode's senders (sender.py) share: the request one of its tools handed over from
#   its jail, a question that shows the person every word of what would be sent or done (a long one
#   in parts), and the record of what was asked and decided, in the run's scratch.
# Used by: adapters/jcode_adapter/{person_browser,google_account,feedback}.py.

from __future__ import annotations

import json
import os
import threading

# The longest request taken, as the bridge and Gmail take none longer.
MAX_CHARS = 128 * 1024 * 1024
# How much of a text one question shows.
PART = 3000


# Requests still coming in parts, by the run's folder of senders and their id: [their parts].
_COMING: dict[tuple[str, str], list[str]] = {}
_LOCK = threading.Lock()


# Takes the request ``req``: itself, or one part of one too long for the ask socket
# ({"part": {"id", "last", "text"}}, sent one after the other by shim/haskap_send.mjs).
# Returns: The whole request, or None when more of it is to come.
# Errors: ValueError when it is not a request, or longer than MAX_CHARS.
def request(req: dict, ctx) -> dict | None:
    part = req.get("part")
    if part is None:
        return req
    if not isinstance(part, dict) or not isinstance(part.get("text"), str):
        raise ValueError("it is not a request")  # noqa: TRY004 - the tool's input, read
    key = (str(ctx.folder), str(part.get("id")))
    with _LOCK:
        parts = _COMING.setdefault(key, [])
        parts.append(part["text"])
        held = sum(len(t) for k, ts in _COMING.items() if k[0] == key[0] for t in ts)
        if held > MAX_CHARS:
            for k in [k for k in _COMING if k[0] == key[0]]:
                del _COMING[k]
            raise ValueError("it is longer than 128 MB")
        if not part.get("last"):
            return None
        del _COMING[key]
    # (A character of two halves may have been cut between two parts.)
    doc = json.loads("".join(parts).encode("utf-16", "surrogatepass").decode("utf-16", "replace"))
    if not isinstance(doc, dict):
        raise ValueError("it is not a request")  # noqa: TRY004 - the tool's input, read
    return doc


# Asks the person ``head`` with ``choices`` (the last one: no), ``body`` shown whole: a long one a
# part at a time, each with a choice to see the next.
# Returns: (the choice's index, or None when the person did not answer, and why they did not).
def show(ctx, head: str, body: str, choices: list[str]) -> tuple[int | None, str]:
    from harness.ui.words import tr

    parts = [body[i:i + PART] for i in range(0, len(body), PART)] or [""]
    more = tr("Show the rest")
    for n, part in enumerate(parts, 1):
        last = n == len(parts)
        said = head if len(parts) == 1 else "{}\n\n{}".format(
            head, tr("(Part {n} of {total})", n=n, total=len(parts)))
        got = ctx.ask(f"{said}\n\n{part}".strip(), choices if last else [more, choices[-1]])
        if not got.get("answered"):
            return None, str(got.get("why") or "no answer came")
        if last:
            return got.get("choice"), ""
        if got.get("choice") != 0:
            return len(choices) - 1, ""
    return None, ""


# Adds ``doc`` to the run's record ``name`` of what was asked and decided.
def keep(ctx, name: str, doc: dict) -> None:
    ctx.folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(ctx.folder / name, os.O_WRONLY | os.O_CREAT | os.O_APPEND
                 | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with open(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, ensure_ascii=False) + "\n")
