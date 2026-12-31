# adapters/hermes_agent_adapter/startup/sitecustomize.py
# Purpose: Haskap's guard in every process of Hermes Agent that holds the run's grant (its chat,
#   its gateway and its session workers, each started with HASKAP_GRANT in its environment):
#   imported by Python at start-up (its PYTHONPATH names this folder first, read-only in its
#   jail), it installs grant_guard.confine_others(), so every program such a process starts
#   without the grant (its code execution's kernel, its browser code's harness, a terminal
#   command, an MCP server) runs in a Landlock domain of its own and cannot read a holder's
#   /proc environ or memory (on Windows each holder is closed to them, and such a program is
#   given none of the run's other grants either). A process without the grant (a command's own Python, its kernel)
#   is left as it is. A line such a process runs through the shell itself (what the person types
#   after "!" in its terminal, its dashboard or its Webapp, which its hook does not see) is first
#   checked by Haskap, as a command is. What its agent installed with pip for this project
#   (HASKAP_PROJECT_EXTRAS: a run wrote it) is named to its agent's own programs alone, last: here to
#   its code execution's kernel and to such a line, by its terminal's bash to each command; never to
#   a process that holds the grant. With HASKAP_HERMES_LIFE, its Modal and Daytona backends work
#   as haskap_away.py says. Hermes Agent's own files are never changed.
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
    _agents_programs(names)
    if os.environ.get("HASKAP_HERMES_LIFE"):
        import haskap_away

        haskap_away.install()


# Returns: ``env`` with the packages of the run's project after all it names.
def _with_project(env: dict) -> dict:
    own = os.environ.get("HASKAP_PROJECT_EXTRAS")
    out = dict(env)
    for name, part in (("PATH", "bin"), ("PYTHONPATH", "site-packages")) if own else ():
        had = [p for p in (out.get(name) or "").split(os.pathsep) if p]
        place = os.path.join(own, part)
        out[name] = os.pathsep.join([*had, *(() if place in had else (place,))])
    return out


# Has each line this process runs through the shell checked before it is run, and gives it and its
# code execution's kernel (HERMES_RPC_TOKEN in its environment) the project's packages.
def _agents_programs(grants: list[str]) -> None:
    import subprocess

    from risk_client import ask

    init = subprocess.Popen.__init__

    def __init__(self, *args, **kw):
        line = args[0] if args else kw.get("args")
        if kw.get("shell") and isinstance(line, str):
            allowed, reason = ask(line, str(kw.get("cwd") or os.getcwd()))
            if not allowed:
                raise PermissionError(f"Haskap's safety check did not allow this command: {reason}")
        given = kw.get("env")
        if given is not None and (kw.get("shell") or "HERMES_RPC_TOKEN" in given) \
                and not any(n in given for n in grants):
            kw["env"] = _with_project(given)
        init(self, *args, **kw)

    subprocess.Popen.__init__ = __init__


_guard()
