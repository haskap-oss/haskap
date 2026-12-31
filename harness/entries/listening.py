# harness/entries/listening.py
# Purpose: Has the entries that take the person's words from a messaging service look for new ones (jcode's
#   ambient mode: what they write to it in Telegram, in Discord or by email). An adapter says so with
#   home_listen(home), called again and again on this computer while Haskap runs, one call at a time:
#   it asks the services the person connected and returns whether there are new words, which its next
#   scheduled run is then started with at once. Whose words count is the adapter's to check, by their id.
#   Off for everyone together with opening Haskap from another device (harness.runtime.remote_access:
#   READY): until then no adapter is called, no thread started and nothing asked.
# Used by: harness.ui.server (UIState's run-control loop), tests/entries/test_jcode_replies.py.

from __future__ import annotations

import sys
import threading
from pathlib import Path

from harness.runtime import remote_access

# The look that goes on for each entry, and the entries whose words nobody has taken up yet.
_LOOKS: dict[str, threading.Thread] = {}
_HEARD: set[str] = set()


# One look of entry ``e``.
def _look(e, fn, home: Path) -> None:
    try:
        if remote_access.offered() and fn(home):
            _HEARD.add(e.id)
    except Exception as exc:  # noqa: BLE001 - the next look tries again
        print(f"entry {e.id} listening: {type(exc).__name__}: {exc}", file=sys.stderr)


# Begins a look for each installed entry that listens and has none going on.
# Returns: Whether the person wrote something new to one since the last call.
def tick() -> bool:
    if not remote_access.offered():
        _HEARD.clear()
        return False
    from harness.entries import setup

    for e in setup.every_entry(naming=("scheduled",)):
        if not any(getattr(p, "scheduled", False) for p in e.manifest.entry_points):
            continue
        home, going = setup.home_path(e), _LOOKS.get(e.id)
        if home is None or (going is not None and going.is_alive()) or not setup._installed(e):
            continue
        fn = getattr(setup._adapter_module(e), "home_listen", None)
        if fn is not None:
            _LOOKS[e.id] = threading.Thread(target=_look, args=(e, fn, home), daemon=True,
                                            name=f"listen-{e.id}")
            _LOOKS[e.id].start()
    heard = bool(_HEARD)
    _HEARD.clear()
    return heard
