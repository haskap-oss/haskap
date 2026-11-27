# adapters/kimi_cli_adapter/shim/haskap_kimi_acp.py
# Purpose: Starts Kimi CLI's ACP server (`kimi acp`, the pinned kimi_cli's own command, run by
#   its own CLI on the orchestrator's arguments unchanged) with Haskap's configuration, agent
#   file and MCP servers as its defaults. `kimi acp` takes none of Kimi CLI's own options
#   (its root command returns before reading them when a subcommand is named, and its ACP
#   server creates each session with KimiCLI.create's defaults: the default config.toml of its
#   share folder, its bundled default agent, only the ACP client's MCP servers), so the options
#   a hosted Kimi CLI's terminal is given (adapters/_shared/host_agents.py: --config-file,
#   --agent-file, --mcp-config-file, --afk, --add-dir) are given here as those defaults instead,
#   each exactly as Kimi CLI's root command passes it to KimiCLI.create:
#   * its configuration: Haskap's config.toml (its one provider at Haskap's proxy, Haskap's
#     check its PreToolUse hook on Shell, its telemetry off), read-only;
#   * its agent file: Haskap's (its own web tools off; as an orchestrator's agent, its Agent tool
#     and sub-agents off too);
#   * its MCP servers: Haskap's alone (its web tools and ask tool), as for its terminal, whose
#     orchestrator's --mcp-config is dropped: an ACP client's own servers are not started;
#   * --afk (no one is there to approve a tool or answer a question: Haskap's check decides);
#   * --add-dir folders: added to each session's folders, as its root command adds them.
#   And Kimi Code's sign-in is not asked for: its ACP server refuses every session without a
#   Kimi Code login (ACPServer._check_auth), whatever provider its configuration names; Haskap's
#   configuration signs in to Haskap's proxy (the run's grant, its OPENAI_API_KEY override), so
#   there is no Kimi Code login to check.
#   It runs inside Haskap's grant guard (adapters/_shared/injail/grant_run.py, which starts this
#   script), so the grant stays in this process and every program it starts runs without it.
# Used by: the Kimi CLI wrapper adapters/_shared/host_agents.py writes for an interactive host
#   (Gas City's ACP sessions: `kimi --yolo --no-thinking acp`):
#   python grant_run.py [--checked-shell ...] haskap_kimi_acp.py HASKAP-OPTIONS -- KIMI-ARGS

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

# Haskap's options that take a value, as its root command names them.
VALUED = ("--config-file", "--agent-file", "--mcp-config-file", "--add-dir")


# Returns: ({option: [values]} of Haskap's options, whether --afk is among them, the
#   orchestrator's arguments after "--").
# Errors: SystemExit for an option Haskap does not give, or no "--".
def split(argv: list[str]) -> tuple[dict[str, list[str]], bool, list[str]]:
    if "--" not in argv:
        raise SystemExit("haskap_kimi_acp: Haskap's options end with --")
    at = argv.index("--")
    own, theirs = argv[:at], argv[at + 1:]
    got: dict[str, list[str]] = {k: [] for k in VALUED}
    afk, i = False, 0
    while i < len(own):
        a = own[i]
        if a in VALUED and i + 1 < len(own):
            got[a].append(own[i + 1])
            i += 2
        elif a == "--afk":
            afk, i = True, i + 1
        else:
            raise SystemExit(f"haskap_kimi_acp: {a} is not an option Haskap gives here")
    for k in ("--config-file", "--agent-file", "--mcp-config-file"):
        if len(got[k]) != 1:
            raise SystemExit(f"haskap_kimi_acp: Haskap gives one {k}")
    return got, afk, theirs


# Makes Haskap's options the defaults of every session Kimi CLI's ACP server creates (see the
# header).
def install(got: dict[str, list[str]], afk: bool) -> None:
    from kimi_cli.acp import server
    from kimi_cli.app import KimiCLI

    config = Path(got["--config-file"][0])
    agent = Path(got["--agent-file"][0])
    mcp = [json.loads(Path(got["--mcp-config-file"][0]).read_text(encoding="utf-8"))]
    added = [Path(d) for d in got["--add-dir"]]
    create = KimiCLI.create

    async def created(session, **kw):
        if added:
            _add_dirs(session, added)
        kw["config"] = kw.get("config") or config
        kw["agent_file"] = kw.get("agent_file") or agent
        # (Haskap's alone: the ACP client's own servers are not started.)
        kw["mcp_configs"] = mcp
        kw["afk"] = kw.get("afk") or afk
        return await create(session, **kw)

    KimiCLI.create = staticmethod(created)
    server.ACPServer._check_token_usable = staticmethod(lambda: None)


# Adds ``dirs`` to ``session``'s folders outside its working folder, as Kimi CLI's root command
# does for --add-dir.
def _add_dirs(session, dirs: list[Path]) -> None:
    from kaos.path import KaosPath

    from kimi_cli.utils.path import is_within_directory

    work = session.work_dir.canonical()
    changed = False
    for d in dirs:
        path = KaosPath.unsafe_from_local_path(d).canonical()
        if is_within_directory(path, work) or str(path) in session.state.additional_dirs:
            continue
        session.state.additional_dirs.append(str(path))
        changed = True
    if changed:
        session.save_state()


def main() -> None:
    got, afk, theirs = split(sys.argv[1:])
    install(got, afk)
    # Kimi CLI itself on the orchestrator's arguments, as `python -m kimi_cli` runs it.
    sys.argv = ["kimi", *theirs]
    runpy.run_module("kimi_cli", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
