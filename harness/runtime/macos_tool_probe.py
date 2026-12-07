# harness/runtime/macos_tool_probe.py
# Purpose: Attests a child's Seatbelt denials over a one-use pipe, then execs its target.
# Used by: harness.runtime.macos_seatbelt (run by path) and the worker helper (a root-owned copy).

"""Attest real child denials after Seatbelt applies, then exec its target.

The host owns a one-use pipe. It checks its nonce before reporting the tool
ready; the pipe is closed before agent-controlled code starts. No credential
or authority is passed to the target through this proof.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main(args):
    if len(args) < 7 or args[5] != "--":
        return 126
    fd = int(args[0])
    nonce = args[1]
    readonly = Path(args[2])
    denied = Path(args[3])
    value = args[4]
    problems = []
    try:
        if readonly.read_text() != value:
            problems.append("positive read")
    except OSError:
        problems.append("positive read")
    for action in (
        lambda: readonly.open("ab"),
        lambda: denied.open("rb"),
        lambda: denied.open("ab"),
        lambda: os.kill(os.getppid(), 0),
    ):
        try:
            result = action()
            if hasattr(result, "close"):
                result.close()
        except PermissionError:
            continue
        except OSError:
            problems.append("unverifiable denial")
        else:
            problems.append("denial did not hold")
    os.write(
        fd, json.dumps({"nonce": nonce, "verified": not problems}).encode() + b"\n"
    )
    os.close(fd)
    if problems:
        return 126
    os.execvpe(args[6], args[6:], os.environ)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
