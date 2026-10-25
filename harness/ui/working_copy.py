# harness/ui/working_copy.py
# Purpose: The run page's view of a paused run's working copy, and its Locate and Restore actions.
# Used by: harness.ui.server.
#
# The run page's half of a paused run's working copy (harness.runtime.workcopy_state).
# A resume continues in the working copy that holds the run's work. When it is not where
# it was (moved, deleted, or a copy_root changed), nothing is started: a resume request
# is answered with why (blocks_resume), and the run page offers Locate (point to the
# moved folder) and Restore (the verified snapshot, into a new folder) through action().
# action() is reached only through POST /api/run/<id>/working-copy, which the server
# answers after its Host, same-site and owner-session checks (Handler.do_POST).

from __future__ import annotations

import contextlib
import threading
import time
from pathlib import Path

from harness.ui import reader

# One locate or restore at a time: two tabs asking to restore get one copy.
_LOCK = threading.Lock()
# The page asks often; a quick status (files only) is kept briefly.
_CACHE: dict[str, tuple[float, dict]] = {}
_TTL = 3.0


# Returns workcopy_state.status of run_dir, with the place the current configuration's
# copy_root puts the run's origin repository as the default path.
# Inputs: full=False checks files only (no git).
# Errors: through workcopy_state (for example a run with no recorded copy).
def status(config, run_dir: Path, *, full: bool = True) -> dict:
    from harness.runtime import repo_copy, workcopy_state

    origin = workcopy_state.recorded(run_dir)["copy"].get("origin") or ""
    default = (Path(config.resolved_copy_root) / repo_copy.key_for(Path(origin))
               if origin else None)
    return workcopy_state.status(run_dir, default_path=default, full=full)


# Builds the run page's working-copy panel.
# Returns: None when the copy is not missing; else {"state": "missing", "recorded_path",
#   "reason", "can_restore", "restore_reason", "candidates", "restore_into"}. A status
#   that cannot be checked is shown as missing.
# Side effects: Uses and refreshes the per-run quick status cache (files only, kept _TTL seconds).
def panel(config, run_dir: Path) -> dict | None:
    key = str(run_dir)
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < _TTL:
        st = hit[1]
    else:
        try:
            st = status(config, run_dir, full=False)
        except Exception as exc:  # noqa: BLE001 - a panel, never a reason the page fails
            st = {"state": "missing", "reason": f"it could not be checked: {exc}",
                  "can_restore": False, "restore_reason": "", "recorded_path": ""}
        _CACHE[key] = (time.monotonic(), st)
    if st.get("state") != "missing":
        return None
    from harness.runtime import repo_copy

    origin = st.get("origin") or ""
    where = (Path(config.resolved_copy_root) if origin else None)
    return {"state": "missing", "recorded_path": st.get("recorded_path", ""),
            "reason": st.get("reason", ""), "can_restore": bool(st.get("can_restore")),
            "restore_reason": st.get("restore_reason", ""), "candidates": st.get("candidates", 0),
            "restore_into": str(where / f"{repo_copy.key_for(Path(origin))}-restored-"
                                f"{Path(run_dir).name}") if where else ""}


# Returns panel() for a run that could be resumed and has not been: not running, with a
# resumable outcome, and whose latest checkpoint is not already applied or ended;
# otherwise None.
def panel_for(config, run_dir: Path, live: dict) -> dict | None:
    from harness.record import checkpoints, statuses

    status_ = (live.get("outcome") or {}).get("status")
    if live.get("running") or status_ not in statuses.RESUMABLE | statuses.RESUMABLE_WITH_APPROVAL:
        return None
    decided = None
    with contextlib.suppress(Exception):     # a panel, never a reason the page fails
        latest = checkpoints.latest(Path(run_dir))
        if latest is not None:
            decided = (checkpoints.state_of(Path(run_dir), latest["checkpoint_id"])
                       or {}).get("state")
    if decided in ("applied", "ended"):
        return None
    return panel(config, run_dir)


# Drops run_dir's cached quick status.
def forget(run_dir: Path) -> None:
    _CACHE.pop(str(run_dir), None)


# Checks, through git, whether the run's working copy lets a resume start.
# Returns: None when it does; else the answer a resume request gets ({"ok": False,
#   "started": False, "kind": "working_copy", "error", ...} with "recovery" and
#   "working_copy" when the copy is missing). A status that cannot be verified blocks. A copy
#   another run works in blocks only when the resume cannot have one of its own (its verified
#   snapshot restored, harness.cli._resume_copy_outside): "kind" "working_copy_busy", the
#   holder said as "run <id>" for harness.ui.run_naming.named_text.
def blocks_resume(config, run_dir: Path) -> dict | None:
    from harness.runtime import repo_copy, workcopy_state

    try:
        st = status(config, run_dir)
    except Exception as exc:  # noqa: BLE001 - unverifiable is not verified
        return {"ok": False, "started": False, "kind": "working_copy",
                "error": f"The run's working copy could not be verified: {exc}"}
    if st["state"] == "present" and repo_copy.is_in_use(Path(st["path"])) is not False:
        holder = repo_copy.holder_words(Path(st["path"]))
        if holder == f"run {Path(run_dir).name}":
            return None        # its own process, still stopping: said by the caller
        why = workcopy_state.restorable(Path(run_dir))
        if not why:
            return None
        return {"ok": False, "started": False, "kind": "working_copy_busy",
                "error": (f"This run's working copy is in use: {holder} is working in it, and "
                          "the copy cannot be made again in a folder of its own "
                          f"({why}). Nothing was started."),
                "recovery": "Continue this run once that run has finished."}
    if st["state"] != "missing":
        return None
    return {"ok": False, "started": False, "kind": "working_copy",
            "error": "This run's working copy, which holds its unfinished work, is not where it "
                     "was. Nothing was started.",
            "recovery": ("Locate the moved folder, or restore the verified snapshot into a new "
                         "folder, then continue." if st.get("can_restore")
                         else "Locate the moved folder, then continue."),
            "working_copy": {k: st.get(k) for k in ("reason", "recorded_path", "can_restore",
                                                    "restore_reason")}}


# Locates a moved working copy (body["path"]) or restores the verified snapshot into a
# new folder under copy_root, for body["action"] "locate" or "restore".
# Returns: {"ok": True, "action", "path"} after the action; {"ok": True, "already": True,
#   "path"} when the copy is not missing; {"ok": False, "error", ...} for an unknown run
#   or action and for every error (none is raised).
# Side effects: workcopy_state records the action on the paused run and writes the
#   restored copy; holds _LOCK so concurrent requests make one copy; clears the cache.
def action(config, runs_root: Path, run_id: str, body: dict) -> dict:
    from harness.runtime import workcopy_state

    found = reader.find_run([("live", Path(runs_root))], run_id)
    if found is None:
        return {"ok": False, "error": "no run with that id in the live runs directory"}
    run_dir = found[1]
    what = str(body.get("action") or "")
    if what not in ("locate", "restore"):
        return {"ok": False, "error": f"no action {what!r}"}
    with _LOCK:
        try:
            st = status(config, run_dir)
            if st["state"] != "missing":
                forget(run_dir)
                return {"ok": True, "already": True, "path": st.get("path", "")}
            if what == "locate":
                rec = workcopy_state.locate(run_dir, str(body.get("path") or ""), by="you")
            else:
                rec = workcopy_state.restore(run_dir, copy_root=config.resolved_copy_root,
                                             by="you")
        except workcopy_state.StateError as exc:
            return {"ok": False, "error": str(exc),
                    "kind": "input" if what == "locate" else "working_copy"}
        except PermissionError as exc:
            where = exc.filename or "the copy folder"
            return {"ok": False, "error": f"Haskap may not write to {where}. Nothing was changed; "
                    "make that folder writable for your account, then try again.",
                    "kind": "working_copy"}
        except OSError as exc:
            where = f" ({exc.filename})" if exc.filename else ""
            return {"ok": False, "error": f"The working copy could not be written{where}: "
                    f"{exc.strerror or exc}. Nothing was changed.", "kind": "working_copy"}
        except Exception as exc:  # noqa: BLE001 - an answer, not a crash
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            forget(run_dir)
    return {"ok": True, "action": rec["action"], "path": rec["path"]}
