# adapters/strix_adapter/shim/haskap_strix_tui.py
# Purpose: Strix's interactive mode (its Bubble Tea terminal interface, what `strix -t <target>`
#   starts without -n), in the run's terminal (adapters/_shared/terminal.py): Strix's own `strix`
#   command (shim/haskap_strix.py), its terminal interface's program found where Strix's own
#   frozen builds keep it (sys._MEIPASS/strix/bin/strix-tui: the project's release build of it,
#   from its v1.7.1 wheel), every other resource there being its pinned source's own.
# Used by: adapters/strix_adapter/runner.py (its interactive entry point).
#
#   python haskap_strix_tui.py MEIPASS ARGS...

from __future__ import annotations

import sys

import haskap_strix

if __name__ == "__main__":
    sys._MEIPASS = sys.argv[1]  # type: ignore[attr-defined]
    haskap_strix.main(sys.argv[2:])
