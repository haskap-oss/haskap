# adapters/copilot_cli_adapter/sender.py
# Purpose: GitHub's own MCP server for Copilot CLI's own runs, on the person's computer
#   (harness.entries.senders). Copilot CLI reaches that server with its GitHub sign-in, which never
#   enters a run's jail; here the person's GitHub token, connected on Copilot CLI's page, stays
#   outside it too. The tool in the jail only passes a request on (shim/haskap_github_mcp.py), and
#   each is sent from a jail of its own whose one way out reaches that server alone
#   (shim/haskap_github_post.py):
#   * a tool GitHub says only reads is called at the server's read-only address, which refuses
#     anything else itself;
#   * any other is first shown to the person, with all it is given, and sent only on their yes.
#   Its tools are those Copilot CLI has of that server (TOOLS), and those the task's `copilot:
#   --add-github-mcp-tool`, `--add-github-mcp-toolset` and `--enable-all-github-mcp-tools` add.
# Used by: harness.entries.senders (SENDERS, for Copilot CLI's runs),
#   tests/entries/test_copilot_github.py.

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_github_post.py"
HOST = "api.githubcopilot.com"
READS, ANY = "/mcp/readonly", "/mcp/"
PROTOCOL = "2025-06-18"
# How much of what a tool is given one question shows (harness.entries.ask_person.MAX_QUESTION).
PART = 3400
# The tools Copilot CLI has of it unasked, and the toolsets they are in (the pinned 1.0.119).
TOOLS = ("get_file_contents", "search_code", "search_repositories", "get_copilot_space",
         "list_copilot_spaces", "search_users", "list_branches", "list_commits", "get_commit",
         "issue_read", "list_issues", "search_issues", "pull_request_read", "list_pull_requests",
         "search_pull_requests", "actions_list", "actions_get", "get_job_logs",
         "list_workflow_runs", "list_workflows", "get_workflow_run_logs", "get_workflow")
TOOLSETS = ("repos", "users", "issues", "pull_requests", "actions", "copilot_spaces")
_NAME = re.compile(r"[A-Za-z0-9_-]{1,80}")
# {a run's folder: (the names of the tools that only read, the server's session at each address)}.
_RUNS: dict[str, tuple[set[str], dict[str, str]]] = {}
_LOCK = threading.Lock()


# Returns: The names in ``text`` (separated by commas).
# Errors: ValueError for one that is no tool's or toolset's.
def names(text) -> list[str]:
    out = [x.strip() for x in str(text or "").split(",") if x.strip()]
    if bad := [x for x in out if not _NAME.fullmatch(x)]:
        raise ValueError(f"{bad[0]!r} is no tool of GitHub's MCP server")
    return out


# Returns: The headers that choose the server's tools for the task's ``tools`` and ``toolsets``.
def chosen(tools: list[str], toolsets: list[str]) -> dict[str, str]:
    sets = ["all"] if "all" in toolsets else [*dict.fromkeys((*TOOLSETS, *toolsets))]
    return {"X-MCP-Toolsets": ",".join(sets), **({"X-MCP-Tools": ",".join(tools)} if tools else {})}


# Returns: The person's answer to calling ``tool`` with ``given``: every word of it is shown, in
#   parts of PART where it is long, each asked with the way to the next.
def asked(ctx, tool: str, given: dict) -> dict:
    shown = "\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                      for k, v in given.items()) or "(nothing)"
    parts = [shown[i:i + PART] for i in range(0, len(shown), PART)]
    at = 0
    while True:
        where = f" (part {at + 1} of {len(parts)})" if len(parts) > 1 else ""
        got = ctx.ask("Do this on GitHub with your account? GitHub Copilot CLI asks to use its "
                      f"tool {tool} with{where}:\n\n{parts[at]}",
                      ["Do it", "Don't do it", *(["Show the next part"] if where else [])])
        if not got.get("answered") or got.get("choice") != 2:
            return got
        at = (at + 1) % len(parts)


# Returns: The server's answer to ``method`` with ``params``, sent to ``path`` of it with
#   ``headers`` from a jail of its own.
# Errors: ValueError saying why there is none.
def post(ctx, token: str, path: str, headers: dict, method: str, params: dict) -> dict:
    from harness.entries import senders

    sessions = _RUNS[str(ctx.folder)][1]
    work = ctx.work("github")

    def once(message: dict, extra: dict) -> dict:
        (work / "answer.json").unlink(missing_ok=True)
        request = json.dumps({"path": path, "headers": {**headers, **extra}, "message": message})
        last, _ = ctx.jailed(["/usr/bin/python3", "-I", str(SHIM), str(work)],
                             env={**jail_env(work, token),
                                  "HASKAP_GITHUB_REQUEST": request}, ro=[HERE / "shim"],
                             rw=[work], chdir=work, hosts=(HOST,))
        try:
            return json.loads((work / "answer.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            why = str(last.get("reason") or last.get("output") or "")[-300:].strip()
            raise ValueError(f"GitHub could not be asked ({why or 'no reason given'})") from None

    def more() -> dict:
        return {"MCP-Protocol-Version": PROTOCOL,
                **({"Mcp-Session-Id": sessions[path]} if sessions[path] else {})}

    try:
        if path not in sessions:
            got = once({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
                "protocolVersion": PROTOCOL, "capabilities": {},
                "clientInfo": {"name": "Haskap", "version": "1"}}}, {})
            _checked(got)
            sessions[path] = got.get("session") or ""
            once({"jsonrpc": "2.0", "method": "notifications/initialized"}, more())
        return _checked(once({"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                             more()))
    except ValueError:
        sessions.pop(path, None)
        raise
    finally:
        senders.done(work)


# Returns: The result in the server's answer ``got``.  Errors: ValueError with its words.
def _checked(got: dict) -> dict:
    doc = got.get("message")
    if isinstance(doc, dict) and isinstance(doc.get("result"), dict):
        return doc["result"]
    if got.get("status") in (401, 403):
        raise ValueError("GitHub did not take the token connected on GitHub Copilot CLI's page "
                         f"({got['status']}): {str(got.get('error') or '')[:300]}")
    said = (doc or {}).get("error") if isinstance(doc, dict) else got.get("error")
    raise ValueError(f"GitHub's MCP server answered {got.get('status')}: {str(said or '')[:600]}")


# Returns: The environment of the jail a request is sent from.
def jail_env(work: Path, token: str) -> dict[str, str]:
    from harness.entries import broker

    way = f"http://127.0.0.1:{broker.PROXY_PORT}"
    return {"HOME": str(work), "TMPDIR": str(work), "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1", "GH_TOKEN": token, "HTTPS_PROXY": way,
            "https_proxy": way, "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost"}


# Returns: Every tool of the server at ``path`` with ``headers``.
def _listed(ctx, token: str, path: str, headers: dict) -> list[dict]:
    out, cursor = [], None
    for _ in range(50):
        got = post(ctx, token, path, headers, "tools/list", {"cursor": cursor} if cursor else {})
        out += [t for t in got.get("tools") or () if isinstance(t, dict)]
        cursor = got.get("nextCursor")
        if not cursor:
            break
    return out


# Returns: {"sent", "text"} for a request of GitHub's tools in the run of ``ctx``: ``req`` holds its
#   "method", "params", and the "tools" and "toolsets" the task adds. "text" is the result as JSON.
def github(req: dict, ctx) -> dict:
    from harness.entries import accounts

    token = accounts.env_for(ctx.entry.manifest).get("GH_TOKEN") or ""
    if not token:
        return {"sent": False, "text": "GitHub is not connected on GitHub Copilot CLI's page."}
    params = req.get("params") if isinstance(req.get("params"), dict) else {}
    try:
        tools, sets = names(req.get("tools")), names(req.get("toolsets"))
        headers = chosen(tools, sets)
        with _LOCK:
            reads, _ = _RUNS.setdefault(str(ctx.folder), (set(), {}))
        if req.get("method") == "tools/list" or not reads:
            # (With nothing added it has only tools that read.)
            path = ANY if tools or sets else READS
            got = _listed(ctx, token, path, headers)
            if not sets:
                got = [t for t in got if t.get("name") in (*TOOLS, *tools)]
            reads |= {str(t.get("name")) for t in got if path == READS
                      or (t.get("annotations") or {}).get("readOnlyHint") is True}
            if req.get("method") == "tools/list":
                return {"sent": True, "text": json.dumps({"tools": got}, ensure_ascii=False)}
        if req.get("method") != "tools/call":
            return {"sent": False, "text": "That is not a request of a tool."}
        tool = str(params.get("name") or "")
        given = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        [tool] = names(tool) or [""]
        if tool not in reads:
            said = asked(ctx, tool, given)
            if not said.get("answered") or said.get("choice") != 0:
                return {"sent": False, "text": (
                    "The person chose not to do this on GitHub: nothing was sent."
                    if said.get("answered") else
                    f"The person did not answer ({said.get('why') or 'no answer came'}): nothing "
                    "was sent.")}
        got = post(ctx, token, READS if tool in reads else ANY, headers, "tools/call",
                   {"name": tool, "arguments": given})
    except ValueError as exc:
        return {"sent": False, "text": str(exc)}
    return {"sent": True, "text": json.dumps(got, ensure_ascii=False)}


SENDERS = {"github-mcp": github}
