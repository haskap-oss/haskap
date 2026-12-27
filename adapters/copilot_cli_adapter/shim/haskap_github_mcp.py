# adapters/copilot_cli_adapter/shim/haskap_github_mcp.py
# Purpose: GitHub's own MCP server for Copilot CLI's own runs, inside their jail: an MCP server
#   (stdio) that passes each request on through the run's ask socket to Haskap's sender on the
#   person's computer (adapters/copilot_cli_adapter/sender.py), which holds their connected GitHub
#   token, reads what they can read, and asks them before anything that is not only reading. No
#   token is in the jail. ``--tools`` and ``--toolsets``: those the task asked for beside its own.
# Used by: adapters/copilot_cli_adapter/runner.py (mcp_config). Standard library only; the protocol
#   and the socket are adapters/_shared/injail/haskap_ask_mcp.py's.

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "_shared" / "injail"))

import haskap_ask_mcp as base

# Haskap's sender for it (sender.py SENDERS).
SENDER = "github-mcp"
_OUT = threading.Lock()


# Returns: The answer to JSON-RPC message ``msg`` for tools ``more``, None for a notification.
def answer(msg: dict, more: dict):
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if isinstance(asked, str) else base.PROTOCOL,
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "haskap-github", "version": "1"}}
    elif method == "ping":
        result = {}
    elif method in ("tools/list", "tools/call"):
        got = base.request({"op": "send", "sender": SENDER, "method": method, "params": params,
                            **more})
        words = str(got.get("text") or got.get("why") or "No answer came.")
        try:
            result = json.loads(words) if got.get("sent") else None
        except ValueError:
            result = None
        if not isinstance(result, dict):
            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": words}}
            result = {"content": [{"type": "text", "text": words}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": f"no method {method!r}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


# Serves the messages of stdin, each on a thread of its own (one may wait for the person).
def main(argv: list[str]) -> int:
    more = {k: argv[argv.index(f"--{k}") + 1] for k in ("tools", "toolsets") if f"--{k}" in argv}

    def one(msg: dict) -> None:
        got = answer(msg, more)
        if got is not None:
            with _OUT:
                sys.stdout.write(json.dumps(got, ensure_ascii=False) + "\n")
                sys.stdout.flush()

    waiting = []
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict):
            t = threading.Thread(target=one, args=(msg,), daemon=True)
            t.start()
            waiting = [w for w in waiting if w.is_alive()] + [t]
    for t in waiting:
        t.join(5)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
