# harness/experiments.py
# Purpose: Haskap's Experiments: Crews (working with people you trust, each on their own Haskap),
#   voice calls in a group chat and custom entries (the person's own programs in the Catalog:
#   harness.custom_entries), the parts still being shaped, off until the person turns them on: on
#   the install-size step of the desktop app's first start (or `./setup.sh --experiments`), or
#   later in Settings, System, Experiments. Turning them on is at once and downloads nothing:
#   what voice calls need (their voices, the stage's tools) is downloaded the first time the
#   person starts a call, once they say yes to its size (harness.voice.call_route.ready). While
#   they are off, the page shows none of them (no Crews section, no Make it a crew, no voice
#   call button, no Custom tab in the Catalog), Haskap does not speak of them, and their routes
#   refuse (harness.ui.experiments_routes). Turning them off keeps everything of the person's
#   and what calls downloaded.
# Used by: harness.install and harness.runtime.toolchain_install (the "experiments" component),
#   harness.setup_cli (--experiments), harness.setup_sizes (what the first call downloads),
#   harness.ui.server (meta, the gate), harness.ui.experiments_routes,
#   harness.custom_entries.registry (whether a custom entry may be listed or used),
#   tests/installation/test_experiments.py.

from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path

from harness.runtime import file_lock

ID = "experiments"
NAME = "Experiments: Crews, voice calls and custom entries"
FEATURE = "Crews, voice calls in a group chat and custom entries, still being shaped"


# Where whether they are on is kept: with the person's settings.
def _marker() -> Path:
    from harness.paths import config_dir

    return config_dir() / "experiments.json"


# Returns: Whether the person turned the experiments on (and did not turn them off since).
def on() -> bool:
    try:
        return json.loads(_marker().read_text(encoding="utf-8")).get("on") is True
    except (OSError, ValueError, AttributeError):
        return False


# Returns: What is said to who asks for one of them while they are off, in the person's language.
def refusal() -> str:
    from harness.ui.words import tr

    return tr("Crews, voice calls and custom entries are Experiments: turn them on in Settings, "
              "System, Experiments.")


def _mark(value: bool) -> None:
    p = _marker()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"on": value, "at": round(time.time(), 3)}), encoding="utf-8")
    file_lock.replace(tmp, p)


# Returns: What the first voice call downloads, whatever is on this computer: the voices and the
#   stage's tools, in bytes (for the install-size step and Settings; voice input's own engine
#   comes with every install size). ``where``: the computer whose voice wheels are counted
#   (harness.voice.speech.here(), default).
def call_bytes(where: str | None = None) -> int:
    from harness.voice import speech, stage

    total = 0
    with contextlib.suppress(Exception):
        total += sum(f[3] for f in speech.wanted(speech.declared(), where))
    with contextlib.suppress(Exception):
        total += stage.size()
    return total


# Turns the experiments on, at once: nothing is downloaded. Returns: A line for the person.
def turn_on() -> str:
    _mark(True)
    return ("Experiments are on: Crews (Settings, Crews), voice calls in a group chat and custom "
            "entries (the Catalog, under Custom). Voice calls download their voices the first "
            "time you start one.")


# Turns the experiments off: they are hidden and refused again; everything of the person's stays.
def turn_off() -> None:
    _mark(False)


# Starts Crews' connection when the experiments are on and the person turned Crews on
#   (harness.crews.node; ``state`` the server's, as its start gives it); stops it when they are
#   off. Never raises.
def started(state=None) -> None:
    with contextlib.suppress(Exception):
        from harness.crews import node as crews_node

        if on():
            crews_node.start_current(**({"state": state} if state is not None else {}))
        else:
            crews_node.stop_current()


# Returns: Their state for Settings, System: {"on", "name", "feature", "call_bytes" (what the
#   first voice call still downloads on this computer; 0 once it did)}.
def state() -> dict:
    from harness.voice import speech

    st: dict = {}
    with contextlib.suppress(Exception):
        st = speech.state()
    return {"on": on(), "name": NAME, "feature": FEATURE,
            "call_bytes": int(st.get("total") or 0) if st.get("state") not in ("ready", None) else 0}
