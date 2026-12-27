# adapters/kimi_cli_adapter/shim/haskap_kimi_web.py
# Purpose: Starts Kimi CLI's web server (`kimi web`, unchanged) with the key its page must bring: its own
#   --auth-token, whose value it is given here, inside its process, from KIMI_WEB_SESSION_TOKEN. (On its command
#   line, or in the words it prints as it starts, a command of the run could read it; its own server drops that
#   variable when the option is not given.) The person's page brings it: Haskap's preview opens the page
#   with it (harness/entries/terminal_words.py).
# Used by: adapters/kimi_cli_adapter/runner.py (its "web" entry point), under Haskap's grant guard:
#   python grant_run.py --hand-on ... haskap_kimi_web.py web --no-open --port 5494

from __future__ import annotations

import os
import runpy
import sys

KEY_ENV = "KIMI_WEB_SESSION_TOKEN"


def main() -> None:
    key = os.environ.get(KEY_ENV, "")
    if not key:
        raise SystemExit("haskap_kimi_web: its page's key is not given")
    import uvicorn
    from kimi_cli.utils import server

    # What it prints as it starts names the key, and so would its line for each request.
    server.print_banner = lambda *_a, **_kw: None
    serve = uvicorn.run
    uvicorn.run = lambda *a, **kw: serve(*a, **{**kw, "log_level": "warning", "access_log": False})
    sys.argv = ["kimi_cli", *sys.argv[1:], "--auth-token", key]
    # As `python -m kimi_cli`: the working folder first on the path, not this script's.
    sys.path[0] = os.getcwd()
    runpy.run_module("kimi_cli", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
