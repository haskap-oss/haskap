# adapters/godot_ai_adapter/shim/haskap_setup_mcp.py
# Purpose: Godot AI's `client_manage` tool (which AI apps on the person's computer use Godot AI, and
#   setting one up or taking it out) and its self-update, inside its host's jail: an MCP server
#   (stdio) that does neither itself. Each call only says what is wanted through the run's ask
#   socket; Haskap's sender on the person's computer (adapters/godot_ai_adapter/sender.py) works
#   it out with Godot AI's own code, shows the person exactly what would change and does it on
#   their yes; the tool answers with its words. `client_manage` takes what upstream's takes
#   (src/godot_ai/tools/client.py). The jail holds no file of the person's own.
# Used by: adapters/godot_ai_adapter/manifest.yaml (pack.mcp.godot-setup). Standard library only; the
#   protocol and the socket are adapters/_shared/injail/haskap_ask_mcp.py's.

from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "_shared" / "injail"))

import haskap_ask_mcp as base

# Haskap's senders for them (sender.py SENDERS).
CLIENTS, UPDATE = "godot-ai-clients", "godot-ai-update"
OPS = ("status", "configure", "remove")
TOOLS = [
    base._tool("client_manage", "AI apps that use Godot AI (Haskap)", (
        "Set up AI apps on the person's computer (Claude Code, Codex, Cursor, VS Code, Zed and "
        "others) to use Godot AI with their own Godot editor. Haskap runs Godot AI's own set-up, "
        "shows the person the exact file and change, and makes it only on their yes. Use it only "
        "when the task asks for it.\n\n"
        "Ops:\n"
        "  - status(): every supported app with id, display_name, status (configured, "
        "not_configured, configured_mismatch, error) and whether it is installed.\n"
        "  - configure(client): writes Godot AI's entry into that app's settings; `client` is an "
        "id that status() returns.\n"
        "  - remove(client): takes that entry out again."),
        {"op": {"type": "string", "enum": list(OPS)},
         "params": {"type": "object", "description": "configure and remove: {\"client\": id}."}},
        ("op",)),
    _update := base._tool("update_godot_ai", "Update Godot AI (Haskap)", (
        "Update Godot AI itself to its newest release on the person's computer. Haskap reads which "
        "release is newest, asks the person, and installs it for the next runs; this run stays on "
        "the version it started with. Use it only when the task asks for it."), {})]


# Returns: (the tool's text answer, whether it is an error), from Haskap.
def call(name: str, args: dict) -> tuple[str, bool]:
    if name == _update["name"]:
        doc = {"sender": UPDATE}
    elif name == "client_manage":
        op = str(args.get("op") or "")
        params = args.get("params") if isinstance(args.get("params"), dict) else {}
        if op not in OPS:
            return f"Unknown op {op!r}. Use one of: {', '.join(OPS)}.", True
        client = str(params.get("client") or args.get("client") or "")
        if op != "status" and not client:
            return f"{op} needs params.client: an id that op=status returns.", True
        doc = {"sender": CLIENTS, "do": op, "client": client}
    else:
        return f"There is no tool {name!r}.", True
    got = base.request({"op": "send", **doc})
    return str(got.get("text") or got.get("why") or "No answer came."), "why" in got


# Returns: The answer to one JSON-RPC message, or None for a notification.
def answer(msg: dict):
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        asked = (msg.get("params") or {}).get("protocolVersion")
        result = {"protocolVersion": asked if isinstance(asked, str) else base.PROTOCOL,
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "haskap-godot-ai-setup", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = msg.get("params") or {}
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        text, failed = call(str(params.get("name") or ""), args)
        result = {"content": [{"type": "text", "text": text}], "isError": failed}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": f"no method {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


if __name__ == "__main__":
    if not base.private():
        sys.exit(1)
    base.answer = answer
    sys.exit(base.serve())
