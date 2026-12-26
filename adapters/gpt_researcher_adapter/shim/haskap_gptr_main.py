# adapters/gpt_researcher_adapter/shim/haskap_gptr_main.py
# Purpose: GPT Researcher's own command line (cli.py, unmodified) with the MCP servers a run is
#   given: its command line takes no MCP settings, so this runs cli.py as it is, with its
#   GPTResearcher given ``mcp_configs`` (GPT Researcher's documented parameter: its MCP
#   retriever then asks those servers beside its other retrievers, by MCP_STRATEGY). The
#   servers are read from HASKAP_GPTR_MCP, a JSON list in GPT Researcher's own config format,
#   checked and written by the runner. A local server (a command) is started by GPT
#   Researcher's MCP client inside the jail, its command checked first by Haskap's safety
#   check (risk_client, on the run's risk socket): one refused is left out, and why is
#   printed; a remote one is reached through the run's one way out, which allows exactly the
#   hosts the run was given. With no servers, cli.py runs exactly as it would on its own.
#   The person's account keys a run needs (ModelsLab's, for its "modelslab" pictures) are read
#   from the file HASKAP_GPTR_ACCOUNTS names (written by the runner in the run's scratch, mode
#   0600) into this process's own environment, where GPT Researcher reads them; they are never
#   in the jail's environment.
#   It has GPT Researcher say as each of its steps begins (haskap_gptr_steps). Given "uvicorn" in
#   place of cli.py it runs its web app's server the same way (the "app" entry point).
# Used by: adapters/gpt_researcher_adapter/runner.py (its argv, this folder on PYTHONPATH).

from __future__ import annotations

import json
import os
import runpy
import sys


# Returns: The MCP servers the run was given (HASKAP_GPTR_MCP), or [].
def configs() -> list[dict]:
    path = os.environ.get("HASKAP_GPTR_MCP", "")
    if not path:
        return []
    with open(path, encoding="utf-8") as fh:
        got = json.load(fh)
    return [c for c in got if isinstance(c, dict)] if isinstance(got, list) else []


# Makes every GPTResearcher this process creates take ``servers`` as its mcp_configs, unless
# its caller gave its own.
def give(servers: list[dict]) -> None:
    import gpt_researcher

    base = gpt_researcher.GPTResearcher

    class GPTResearcher(base):
        def __init__(self, *args, **kwargs):
            if servers and not kwargs.get("mcp_configs"):
                kwargs["mcp_configs"] = [dict(s) for s in servers]
            super().__init__(*args, **kwargs)

    GPTResearcher.__name__ = GPTResearcher.__qualname__ = base.__name__
    gpt_researcher.GPTResearcher = GPTResearcher
    import gpt_researcher.agent as agent_mod

    agent_mod.GPTResearcher = GPTResearcher


# Returns: ``servers`` with each local one whose command Haskap's safety check refuses left
#   out (why printed on standard error); remote ones as they are.
def checked(servers: list[dict]) -> list[dict]:
    import shlex

    shared = os.environ.get("HASKAP_SHARED", "")
    if shared and shared not in sys.path:
        sys.path.insert(0, shared)
    out = []
    for s in servers:
        if s.get("command"):
            import risk_client

            line = shlex.join([str(s["command"]), *map(str, s.get("args") or [])])
            ok, why = risk_client.ask(line, os.getcwd())
            if not ok:
                sys.stderr.write(f"Haskap refused MCP server {s.get('name')}'s command "
                                 f"({line}): {why}\n")
                continue
        out.append(s)
    return out


# Puts the account keys of the file HASKAP_GPTR_ACCOUNTS names into this process's environment.
def load_accounts() -> None:
    path = os.environ.pop("HASKAP_GPTR_ACCOUNTS", "")
    if not path:
        return
    # (The file is deleted as soon as it is read, before any agent or model code runs: the jail
    # can read its scratch, and the keys are in this process's own environment only.)
    try:
        with open(path, encoding="utf-8") as fh:
            got = json.load(fh)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    for k, v in (got.items() if isinstance(got, dict) else ()):
        if k == "MODELSLAB_API_KEY" and isinstance(v, str):
            os.environ[k] = v


def main(argv: list[str]) -> int:
    cli = argv[0]
    load_accounts()
    servers = checked(configs())
    if servers:
        give(servers)
    import haskap_gptr_steps

    haskap_gptr_steps.say_steps()
    sys.argv = [cli, *argv[1:]]
    if cli == "uvicorn":
        # As `python -m uvicorn`, from the folder it runs in.
        sys.path.insert(0, os.getcwd())
        haskap_gptr_steps.say_copies("utils")
        runpy.run_module(cli, run_name="__main__", alter_sys=True)
        return 0
    haskap_gptr_steps.say_copies("backend.utils")
    runpy.run_path(cli, run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
