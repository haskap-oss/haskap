# adapters/_shared/kept_only.py
# Purpose: A folder an entry keeps between its runs holds only what its adapter names. An earlier
#   version of Haskap gave a run the whole folder to write, so what is there beside that may be a
#   run's: plugins, hooks or instructions every later run would start with. It is moved aside,
#   never deleted, and the run says so.
# Used by: adapters/openhands_adapter/runner.py.

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path

from harness.runtime import anchored

# The folder of the home that is kept in (no run is given it), and the file of a run's scratch that
# says what was moved (sealed: LaunchPlan.sealed).
ASIDE, SAID = "set-aside", "haskap-set-aside.json"


# Moves all that is in the folder ``rel`` of the entry's home ``home``, but what is named in ``names``, aside,
#   and notes it in ``scratch`` (said).
# Returns: The note, () where nothing was moved.
# Errors: OSError when something cannot be moved.
def only(home: Path, rel: str, names, scratch: Path) -> tuple[Path, ...]:
    extra = [n for n in anchored.names_in(home, rel) if n not in names]
    if not extra:
        return ()
    n = 1
    while os.path.lexists(Path(home) / ASIDE / str(n)):
        n += 1
    to, moved = anchored.folder(home, f"{ASIDE}/{n}"), []
    with anchored.own_way(home, f"{rel}/x") as (folder, _):
        for name in extra:
            # (Another run that begins now may have moved it.)
            with contextlib.suppress(FileNotFoundError):
                if sys.platform == "win32":
                    os.rename(Path(home) / rel / name, to / name)
                else:
                    with contextlib.suppress(OSError):    # (A folder of its may let nobody move it.)
                        anchored.own_mode(Path(home) / rel, name)
                    os.rename(name, to / name, src_dir_fd=folder)
                moved.append(name)
    if not moved:
        return ()
    anchored.put_bytes(scratch, SAID, json.dumps([str(to), moved]).encode())
    return (Path(scratch) / SAID,)


# Returns: What a run says of what ``only`` moved as it began, "" for nothing.
def said(scratch: Path) -> str:
    try:
        to, moved = json.loads(anchored.read_bytes(scratch, SAID, 1 << 20) or b"null") or ("", [])
        shown = ", ".join(ascii(str(n))[1:-1][:60] for n in moved[:8])
    except (OSError, ValueError, TypeError):
        return ""
    return (f" An earlier run had left things in its kept folder that this one did not start with ({shown}"
            f"{', ...' if len(moved) > 8 else ''}): they are kept in {to}.") if moved else ""
