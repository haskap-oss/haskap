# adapters/_shared/injail/signed_in_mcp.py
# Purpose: Stands, in a run's jail, for a remote tool server the person signed in to: an MCP server
#   (stdio) that passes each request on through the run's ask socket to Haskap's sender on the person's
#   computer (adapters/_shared/signed_in_mcp.py), which holds the sign-in. No token is in the jail.
#   signed_in_mcp.py <the sender's name> <the server's address>
# Used by: adapters/_shared/signed_in_mcp.py (server). Standard library only; the socket is
#   haskap_ask_mcp.py's.

from __future__ import annotations

import json
import os
import sys
import threading

sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out

import haskap_ask_mcp as base

_OUT = threading.Lock()


# Returns: The answer to JSON-RPC message ``msg`` for the server at ``url``, None for a notification.
def answer(msg: dict, sender: str, url: str):
    method, mid = str(msg.get("method") or ""), msg.get("id")
    if mid is None or not method:
        return None
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    got = base.request({"op": "send", "sender": sender, "server": url, "method": method, "params": params})
    words = str(got.get("text") or got.get("why") or "No answer came.")
    try:
        result = json.loads(words) if got.get("sent") else None
    except ValueError:
        result = None
    if isinstance(result, dict):
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "tools/call":
        return {"jsonrpc": "2.0", "id": mid,
                "result": {"content": [{"type": "text", "text": words}], "isError": True}}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": words}}


# Serves the messages of stdin, each on a thread of its own (one may wait for the person).
def main(sender: str, url: str) -> int:

    def one(msg: dict) -> None:
        got = answer(msg, sender, url)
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
    sys.exit(main(*sys.argv[1:3]))
