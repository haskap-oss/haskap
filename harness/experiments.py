# harness/experiments.py
# Purpose: Haskap's Experiments: Crews (working with people you trust, each on their own Haskap),
#   voice calls in a group chat and custom entries (the person's own programs in the Catalog:
#   harness.custom_entries), the parts still being shaped, installed only when the
#   person chooses them: on the install-size step of the desktop app's first start (or
#   `./setup.sh --experiments`), or later from Settings, System, Experiments. Installing them
#   downloads what voice calls speak and show with (the pinned voices: harness.voice.speech; the
#   stage's drawing and slide tools: harness.voice.stage; voice input first when it is missing)
#   and marks them installed; Crews and custom entries need no download of their own. Until they are
#   installed, and after Turn off, the page shows none of them (no Crews section, no Make it a crew,
#   no voice call button, no Custom tab in the Catalog), Haskap does not speak of them, and their
#   routes refuse (harness.ui.experiments_routes). Turn off keeps what was downloaded and everything
#   of the person's, so turning them on again is at once.
# Used by: harness.install and harness.runtime.toolchain_install (the "experiments" component),
#   harness.setup_cli (--experiments), harness.setup_sizes (its part and size), harness.ui.server
#   (meta, the gate), harness.ui.experiments_routes, harness.custom_entries.registry (whether a
#   custom entry may be listed or used), tests/installation/test_experiments.py.

from __future__ import annotations

import contextlib
import json
import threading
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


# Returns: Whether the person turned the experiments on (installed them, and did not turn them
#   off since).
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


# Returns: What installing them downloads, in bytes (the voices and the stage's tools that are
#   not on this computer yet; 0 once both are).
def download_bytes() -> int:
    from harness.voice import speech, stage

    total = 0
    with contextlib.suppress(Exception):
        if speech.find() is None:
            total += sum(f[3] for f in speech.wanted(speech.declared()))
    with contextlib.suppress(Exception):
        if stage.find() is None:
            total += sum(int(p.get("size") or 0)
                         for p in (stage.declared().get("packages") or {}).values())
    return total


# Returns: What they download in all, whatever is on this computer (for the install-size step).
#   ``where``: the computer whose voice wheels are counted (harness.voice.speech.here(), default).
def total_bytes(where: str | None = None) -> int:
    from harness.voice import speech, stage

    total = 0
    with contextlib.suppress(Exception):
        total += sum(f[3] for f in speech.wanted(speech.declared(), where))
    with contextlib.suppress(Exception):
        total += sum(int(p.get("size") or 0)
                     for p in (stage.declared().get("packages") or {}).values())
    return total


# Installs the experiments: voice input when it is missing, then the voices and the stage's tools
#   (each checked against its pin), then marks them on. ``progress(done_bytes)`` is called as
#   files arrive.
# Returns: A line for the person.  Errors: harness.runtime.toolchain_install.InstallError and
#   what the installers raise; nothing is marked on then.
def install(progress=None) -> str:
    from harness.runtime import toolchain_install
    from harness.voice import runtime as voice_runtime
    from harness.voice import speech, stage

    if voice_runtime.find() is None:
        toolchain_install.INSTALLERS["voice"]()
    speech.install(progress)
    stage.install(progress)
    _mark(True)
    return ("Experiments are on: Crews (Settings, Crews), voice calls in a group chat and custom "
            "entries (the Catalog, under Custom).")


# Turns the experiments off: they are hidden and refused again; what was downloaded stays.
def turn_off() -> None:
    _mark(False)


# Turns them on again without a download when everything they need is on this computer.
# Returns: Whether they are on now.
def turn_on_if_installed() -> bool:
    if download_bytes() == 0:
        _mark(True)
    return on()


# The install Settings, System started (start_install): {"state": installing | failed, "done",
# "total", "error"}; empty when none ran in this process.
_JOB: dict = {}
_JOB_MU = threading.Lock()


# Starts installing the experiments in the background for Settings, System (its progress in
#   state()), then turns Crews' connection on when the person had turned Crews on. Returns:
#   False when an install is running already.
def start_install(state=None) -> bool:
    with _JOB_MU:
        if _JOB.get("state") == "installing":
            return False
        _JOB.clear()
        _JOB.update(state="installing", done=0, total=download_bytes(), error="")

    def progress(n: int) -> None:
        with _JOB_MU:
            _JOB["done"] = max(int(_JOB.get("done") or 0), int(n))

    def run() -> None:
        try:
            install(progress)
            with _JOB_MU:
                _JOB.clear()
            started(state)
        except Exception as exc:  # noqa: BLE001 - said on the card, never lost
            with _JOB_MU:
                _JOB.update(state="failed", error=f"{exc}"[:300])

    threading.Thread(target=run, name="experiments-install", daemon=True).start()
    return True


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


# Returns: Their state for Settings, System: {"on", "download_bytes", "name", "feature", "job"
#   (the install running or failed here, or {})}.
def state() -> dict:
    with _JOB_MU:
        job = dict(_JOB)
    return {"on": on(), "download_bytes": download_bytes(), "name": NAME, "feature": FEATURE,
            "job": job}
