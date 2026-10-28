# dev/tools/demo_ui.py
# Purpose: Serves the real UI with scripted agents and local stand-ins for GitHub and email, starting empty.
# Used by: make demo-empty (Makefile); no importer.
#
# The module docstring below is kept: main() uses its first line as the
# argparse description (--help).
"""The real UI with no provider keys and no GitHub account.

    make demo-empty               # or: .venv/bin/python scripts/demo_ui.py [--port 8766]

Stand-ins, labelled on every page (tests/support/standin.py):

  * the model: agents answer from a script. Whatever you type, the spec agent
    asks one question and then writes a ticket for the demo repository's
    pagination bug, and the builders fix that bug;
  * GitHub: a local bare repository, `acme/widgets`, with its API answered from
    it. Connect with the placeholder token the demo prints (any token of
    GitHub's shape works); nothing is sent anywhere;
  * email: signing in is the product's own sign-in (the demo owner's email
    address and password, then a code emailed to that address). The demo
    sends no email: the code lands in a simulated mailbox page on this
    computer.

Everything else is the product: the UI server, the sandboxed spec turns and
runs, the target's real test suite, reviews, the final checks and publishing
to the local repository. Data goes under --data (a fresh temporary directory
by default); nothing touches your real configuration, runs or clones.

Two switches, for trying the other outcomes, while the demo is running:

  * `touch .demo/<id>/hold`   builders wait until the file is removed (time to press Stop);
  * `touch .demo/<id>/block`  reviewers block every change.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

BANNER = ("DEMO: scripted agents and a local stand-in for GitHub. No model is called and "
          "nothing leaves this machine.")


# Starts the demo UI (tests.support.standin.start_ui()) on --port with data
# under --data (a new temporary directory by default), prints how to sign in
# and connect, and serves until interrupted.
# Returns: 0.
# Side effects: Sets LITELLM_LOCAL_MODEL_COST_MAP; writes the data directory
#   and .demo/<id>/.
def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--data", type=Path, default=None,
                   help="where the demo keeps its repository, config and runs")
    args = p.parse_args()
    data = (args.data or Path(tempfile.mkdtemp(prefix="haskap-demo-"))).resolve()
    data.mkdir(parents=True, exist_ok=True)
    # Inside the checkout: the agents run in the sandbox, which hides /tmp and
    # most of $HOME but can read the checkout.
    switches = ROOT / ".demo" / data.name

    # Before anything imports litellm: its bundled cost map, never a download
    # (tests.support.standin.isolate does the rest).
    import os

    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    from tests.support import standin

    ui = standin.start_ui(data, switches, port=args.port, demo=BANNER, mailbox=True)
    print(f"Haskap demo on {ui['base']}  (loopback only)")
    print(f"  open      {ui['base']}")
    print(f"  sign in   {ui['owner_email']} with the demo password {ui['owner_password']!r},")
    print(f"            then the code from the simulated mailbox: {ui['mailbox_url']}")
    print(f"  data      {data}")
    print(f"  switches  {switches}/hold, {switches}/block")
    print(f"  token     {standin.TOKEN}   (a placeholder: paste it when connecting GitHub)")
    print("  then choose acme/widgets and describe any change.")
    print("  ctrl-c to stop", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        ui["httpd"].shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
