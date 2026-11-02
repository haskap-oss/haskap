# dev/tools/dev_ui.py
# Purpose: Serves the Haskap UI on isolated development state, with a stand-in owner sign-in.
# Used by: make dev (Makefile); no importer.
#
# The module docstring below is kept: main() uses its first line as the
# argparse description (--help).
"""The UI on isolated development state.

    make dev            # or: .venv/bin/python scripts/dev_ui.py [--port 8780] [--fresh]

The state is under ``.dev-state/`` in the checkout (gitignored): its own
configuration, saved keys, sign-ins, runs and conversations, empty until set
there. The process cannot read the real saved keys or sign-ins,
cannot connect beyond 127.0.0.1 except to the npm registry
(``harness.runtime.isolation``). Model calls fail closed unless they go to a
local stand-in. For a scripted walkthrough with simulated agents, use
``make demo``.

Signing in is the product's own sign-in: the stand-in owner (enrolled once)
with its test password, then a code "emailed" to a simulated mailbox page on a
port the system assigns (``tests/support/mailbox_standin.py``); the address is
printed at start. No email is sent.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


# Isolates this process under .dev-state/ (emptied first with --fresh),
# enrolls the stand-in owner, starts the simulated mailbox and runs
# `harness ui` in trial mode on --port.
# Returns: harness.cli.main()'s exit status.
# Side effects: Changes the working directory to the checkout; writes
#   .dev-state/.
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8780)
    ap.add_argument("--fresh", action="store_true", help="start from empty state")
    args = ap.parse_args()
    state = ROOT / ".dev-state"
    if args.fresh:
        shutil.rmtree(state, ignore_errors=True)
    sys.path.insert(0, str(ROOT))
    from harness.runtime.isolation import isolate_process, isolated_config

    isolate_process(state)
    config = isolated_config(state)
    print(f"Isolated development state in {state}: no real keys, sign-ins or providers.",
          flush=True)
    mailbox = stand_in_sign_in(args.port)
    from tests.support import signin

    print(f"Sign in as {signin.OWNER_EMAIL} with the test password {signin.OWNER_PASSWORD!r}; "
          f"the code arrives in the simulated mailbox at {mailbox}", flush=True)
    from harness import cli

    os.chdir(ROOT)
    return cli.main(["--config", str(config), "--tickets-root", str(state / "tickets"),
                     "--mode", "trial", "ui", "--port", str(args.port)])


# Enrolls the stand-in owner (once: the owner and sessions stay across starts)
# and starts the simulated mailbox on a port the system assigns.
# Returns: The mailbox address.
def stand_in_sign_in(port: int) -> str:
    from tests.support import signin
    from tests.support.mailbox_standin import Mailbox

    signin.enroll()
    return Mailbox(0).base


if __name__ == "__main__":
    raise SystemExit(main())
