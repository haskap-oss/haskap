# adapters/_shared/injail/haskap_tools_mcp.py
# Purpose: The tools a person gave their saved agent (custom entries), inside the agent's jail: an
#   MCP server (stdio) that asks Haskap, over the run's ask socket (HASKAP_ASK_SOCKET:
#   harness.entries.ask_person), which tools there are and to run one of them. Haskap runs it in a
#   sandbox of its own (harness.host.given_tools) and what it made comes back as the answer.
#   Nothing here reaches the network.
# Used by: adapters/_shared/ask_tool.py (named to the host agent as its MCP server
#   "haskap-tools"). Standard library only, run with the system python and -I.
#
#   python3 -I haskap_tools_mcp.py

import os
import sys

# (python -I leaves the script's own folder out.)
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
import haskap_ask_mcp as base


# Returns: The answer to one JSON-RPC message, or None for a notification.
def answer(msg):
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        asked = (msg.get("params") or {}).get("protocolVersion")
        result = {"protocolVersion": asked if isinstance(asked, str) else base.PROTOCOL,
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "haskap-tools", "version": "1"}}
    elif method == "tools/list":
        got = base.request({"op": "tools", "do": "list"})
        result = {"tools": got.get("tools") if isinstance(got.get("tools"), list) else []}
    elif method == "tools/call":
        params = msg.get("params") or {}
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        got = base.request({"op": "tools", "do": "call", "name": str(params.get("name") or ""),
                            "arguments": args})
        text = str(got.get("text") or got.get("why") or "No answer came.")
        result = {"content": [{"type": "text", "text": text}], "isError": not got.get("ok")}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": f"no method {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


if __name__ == "__main__":
    if not base.private():
        sys.exit(2)
    # (The same loop, each call on a thread of its own, with these answers.)
    base.answer = answer
    sys.exit(base.serve())
