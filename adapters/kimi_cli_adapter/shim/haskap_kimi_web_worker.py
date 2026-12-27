# adapters/kimi_cli_adapter/shim/haskap_kimi_web_worker.py
# Purpose: Runs one session worker of Kimi CLI's web interface (`kimi web`: its own module
#   kimi_cli.web.runner.worker, unchanged, on the session the web server gives it) with
#   Haskap's agent file as the default of the session it creates. The worker takes none of Kimi
#   CLI's own options: it creates its session with KimiCLI.create's defaults (the config.toml and
#   MCP configuration of its share folder, which are Haskap's there, read-only, and its bundled
#   default agent). Its agent file is the one default Haskap gives here: Haskap's
#   (HASKAP_KIMI_AGENT_FILE: its default agent and sub-agents with its own web tools off, as for
#   its print mode), exactly as its root command passes --agent-file to KimiCLI.create; and
#   the folders HASKAP_KIMI_ADD_DIRS names (the person's Library files, read-only) added to each
#   session's workspace scope, as its root command's --add-dir does (haskap_kimi_acp._add_dirs).
#   It runs under Haskap's grant guard, started by grant_run.py, which the web server's own
#   guard hands each worker on to (grant_guard.hand_on), so the grant is read in this process
#   only and every program it starts (its commands, hooks, background tasks, MCP servers) runs
#   without it, in a Landlock domain of its own.
# Used by: adapters/kimi_cli_adapter/runner.py (its "web" entry point: grant_run.py --hand-on
#   kimi_cli.web.runner.worker=<this file>):
#   python grant_run.py haskap_kimi_web_worker.py SESSION_ID

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path

AGENT_ENV = "HASKAP_KIMI_AGENT_FILE"
DIRS_ENV = "HASKAP_KIMI_ADD_DIRS"


# Makes ``agent`` the default agent file of every session this worker creates, with ``added``
# folders in its workspace scope.
def install(agent: Path, added: list[Path] = ()) -> None:
    from kimi_cli.app import KimiCLI

    create = KimiCLI.create

    async def created(session, **kw):
        if added:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from haskap_kimi_acp import _add_dirs

            _add_dirs(session, list(added))
        kw["agent_file"] = kw.get("agent_file") or agent
        return await create(session, **kw)

    KimiCLI.create = staticmethod(created)


def main() -> None:
    agent = os.environ.get(AGENT_ENV, "")
    if not agent or not Path(agent).is_file():
        raise SystemExit("haskap_kimi_web_worker: Haskap's agent file is not given")
    import json

    added = [Path(d) for d in json.loads(os.environ.get(DIRS_ENV) or "[]")]
    install(Path(agent), added)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from haskap_kimi_start import with_values

    # (Its MCP servers' variables: see haskap_kimi_start.)
    with_values()
    # Its worker module on the session it is given, as `python -m kimi_cli.web.runner.worker`.
    sys.argv = ["kimi_cli.web.runner.worker", *sys.argv[1:]]
    runpy.run_module("kimi_cli.web.runner.worker", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
