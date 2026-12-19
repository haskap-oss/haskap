# adapters/strix_adapter/shim/haskap_strix_tui.py
# Purpose: Strix's interactive mode (its Bubble Tea terminal interface, what `strix -t <target>`
#   starts without -n) in a real terminal the pinned ttyd serves on the jail's loopback, opened
#   from the run's page (Haskap's preview). Without arguments: ttyd, for one browser tab, running
#   this file again with "strix" and Strix's own arguments; it ends when that tab's terminal
#   ends (Strix quit, as closing its terminal ends it) or the run is stopped. With "strix":
#   Strix's own `strix` command (strix.interface.main, unmodified, from its pinned source), its
#   terminal interface's program found where Strix's own frozen builds keep it (sys._MEIPASS/
#   strix/bin/strix-tui: the project's release build of it, from its v1.7.1 wheel), every other
#   resource there being its pinned source's own.
# Used by: adapters/strix_adapter/runner.py (its interactive entry point).
#
#   python haskap_strix_tui.py                  (HASKAP_STRIX_TUI names ttyd, port and args)
#   python haskap_strix_tui.py strix ARGS...

from __future__ import annotations

import json
import os
import sys


# Runs Strix's own command with ``args``, its terminal interface found under ``meipass``.
def strix(args: list[str], meipass: str) -> None:
    import runpy

    sys._MEIPASS = meipass  # type: ignore[attr-defined]
    sys.argv = ["strix", *args]
    runpy.run_module("strix.interface.main", run_name="__main__", alter_sys=True)


# Returns: ttyd's exit status once it has ended (the run stopped: SIGTERM, SIGHUP or SIGINT,
#   passed on to it).
def serve(spec: dict) -> int:
    import signal
    import subprocess

    argv = [spec["ttyd"], "--interface", "127.0.0.1", "--port", str(spec["port"]),
            # Its keys reach Strix; one browser tab, whose terminal is Strix's (closing it
            # ends Strix, as closing a terminal does).
            "--writable", "--once", "--max-clients", "1",
            "--client-option", "titleFixed=Strix",
            "--client-option", "disableLeaveAlert=true",
            sys.executable, os.path.abspath(__file__), "strix", *spec["args"]]
    ttyd = subprocess.Popen(argv, stdin=subprocess.DEVNULL)

    def stop(_sig, _frame):
        if ttyd.poll() is None:
            ttyd.terminate()

    # (Windows has no SIGHUP; its console's Ctrl+Break is SIGBREAK there.)
    for name in ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    return ttyd.wait()


def main(argv: list[str]) -> int:
    spec = json.loads(os.environ.get("HASKAP_STRIX_TUI") or "{}")
    if argv[:1] == ["strix"]:
        strix(argv[1:], spec["meipass"])
        return 0
    return serve(spec)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
