# adapters/hermes_agent_adapter/startup/sitecustomize.py
# Purpose: Haskap's guard in every process of Hermes Agent that holds the run's grant (its chat,
#   its gateway and its session workers, each started with HASKAP_GRANT in its environment):
#   imported by Python at start-up (its PYTHONPATH names this folder first, read-only in its
#   jail), it installs grant_guard.confine_others(), so every program such a process starts
#   without the grant (its code execution's kernel, its browser code's harness, a terminal
#   command, an MCP server) runs in a Landlock domain of its own and cannot read a holder's
#   /proc environ or memory (on Windows each holder is closed to them, and such a program is
#   given none of the run's other grants either). A process without the grant (a command's own Python, its kernel)
#   is left as it is. Hermes Agent's own files are never changed.
# Used by: adapters/hermes_agent_adapter/runner.py (PYTHONPATH). Standard library only.

import os
import sys


def _guard() -> None:
    names = [n.strip() for n in (os.environ.get("HASKAP_CLIENT_ONLY") or "").split(",")
             if n.strip()]
    shared = os.environ.get("HASKAP_SHARED") or ""
    if not shared or not any(n in os.environ for n in names):
        return
    # Haskap's in-jail helpers, last on the path: what Hermes imports stays its own.
    if shared not in sys.path:
        sys.path.append(shared)
    import grant_guard

    # (Its search's address holds the run's search grant.)
    grant_guard.confine_others(also=("SEARXNG_URL",))


_guard()
