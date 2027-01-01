# harness/entries/desktop_helpers.py
# Purpose: What an entry offers on the person's own desktop, outside its runs (a key that works in every window,
#   an icon, a meter for a status bar): each is off until they switch it on in the entry's Setup, and then
#   runs in Haskap's own process while Haskap does. What there is, its words and its work are its adapter's
#   (the module "desktop" of its folder); here is what the person chose, kept between starts, and that
#   it is started, told of a change and stopped. While nothing is on, none of an adapter's is loaded.
# Used by: harness/ui/server.py (tick, stop), harness/ui/entry_setup_routes.py (view, take),
#   tests/entries/test_desktop_helpers.py.
#
# Kept in <config dir>/entry-desktop.json: {<entry id>: its choices}. One Haskap on this computer runs them: the
# one that holds <state dir>/entry-desktop.lock.
#
# An adapter's module "desktop" has:
#   choices(got) -> its choices as it can use them, for what was kept (anything, or nothing);
#   any_on(choices) -> whether anything of them runs;
#   take(choices, body) -> the choices after a change in the Setup; ValueError with words for the person;
#   view(choices, now) -> the rows of the Setup: [{"id", "name", "about", "on": bool, "state": what is so,
#     "busy": what it waits for, "problem", "choice": id with "choices": [{"id", "name", "about"}], "many":
#     [{"id", "name", "on"}] with "many_name", "buttons": [{"id", "name"}], "notes", "code": [{"name", "text"}]}]
#     (each but the first three left out, or empty, when there is none);
#   Helpers(state, entry, choices): what runs, with set(choices), press(button), now() and close().

from __future__ import annotations

import importlib
import json
import os
import sys
import threading

from harness.ui.words import tr

NAME, LOCK, SAVES = "entry-desktop.json", "entry-desktop.lock", "entry-desktop-settings.lock"
_GUARD = threading.RLock()
# What runs here, by its entry, and the lock that says so.
_RUNS: dict[str, object] = {}
_HELD: int | None = None
# The choices last read, and the file they were read from, as it was.
_READ: tuple = (None, {})


# Returns: The adapter's module of ``entry``, or None for one without (or not on this kind of computer). (A custom
#   entry's code never runs here.)
def _module(entry):
    if sys.platform != "linux" or getattr(entry, "custom", False) \
            or not (entry.adapter_dir / "desktop.py").is_file():
        return None
    return importlib.import_module(f"adapters.{entry.adapter_dir.name}.desktop")


# Returns: What is kept, by entry.
def _kept() -> dict:
    global _READ
    from harness import paths

    at = paths.config_dir() / NAME
    try:
        s = os.stat(at)
    except OSError:
        return {}
    was = (str(at), s.st_ino, s.st_mtime_ns, s.st_size)
    if _READ[0] != was:
        try:
            got = json.loads(at.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            got = None
        _READ = (was, got if isinstance(got, dict) else {})
    return _READ[1]


# Returns: Whether this Haskap is the one that runs them.
def _mine() -> bool:
    global _HELD
    import fcntl

    from harness import paths

    if _HELD is None:
        folder = paths.state_dir()
        folder.mkdir(parents=True, exist_ok=True)
        fd = os.open(folder / LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        _HELD = fd
    return True


# Starts what is on and does not run, and stops what is off. Called every few seconds by the server.
def tick(state) -> None:
    kept = _kept()
    if not kept and not _RUNS:
        return
    from harness.entries import registry, setup

    with _GUARD:
        for entry_id in {*kept, *_RUNS}:
            e = registry.get(entry_id)
            mod = _module(e) if e is not None and setup._installed(e) else None
            chosen = mod.choices(kept.get(entry_id)) if mod is not None else None
            if chosen is None or not mod.any_on(chosen):
                _stop(entry_id)
            elif entry_id not in _RUNS and _mine():
                _RUNS[entry_id] = mod.Helpers(state, e, chosen)


def _stop(entry_id: str) -> None:
    global _HELD
    runs = _RUNS.pop(entry_id, None)
    if runs is not None:
        runs.close()
    if not _RUNS and _HELD is not None:
        os.close(_HELD)
        _HELD = None


# Stops all of it, as Haskap ends.
def stop() -> None:
    with _GUARD:
        for entry_id in list(_RUNS):
            _stop(entry_id)


# Returns: The rows of ``entry``'s Setup for them, None for an entry without.
def view(entry) -> list[dict] | None:
    mod = _module(entry)
    if mod is None:
        return None
    runs = _RUNS.get(entry.id)
    return mod.view(mod.choices(_kept().get(entry.id)), runs.now() if runs is not None else {})


# Does what the person changed or pressed in the Setup (``body``: the adapter's take, or {"row", "button"}).
# Returns: The rows after it, None for an entry without. Errors: ValueError, its words the person's.
def take(state, entry, body: dict) -> list[dict] | None:
    from harness import paths
    from harness.runtime import private_json

    mod = _module(entry)
    if mod is None:
        return None
    if isinstance(body.get("button"), str):
        runs = _RUNS.get(entry.id)
        if runs is not None:
            runs.press(body["button"])
        return view(entry)
    with _GUARD:
        with private_json.locked(SAVES):
            kept = dict(_kept())
            chosen = mod.take(mod.choices(kept.get(entry.id)), body)
            private_json.write_json(paths.config_dir() / NAME, {**kept, entry.id: chosen})
        runs = _RUNS.get(entry.id)
        if runs is not None and mod.any_on(chosen):
            runs.set(chosen)
        tick(state)
        if mod.any_on(chosen) and entry.id not in _RUNS:
            return [{**r, "busy": "", "problem": tr("Another Haskap on this computer runs it.") if r.get("on") else ""}
                    for r in view(entry)]
    return view(entry)
