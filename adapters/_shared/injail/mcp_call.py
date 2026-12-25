# adapters/_shared/injail/mcp_call.py
# Purpose: One tool of an MCP server called with no agent, inside an entry's jail: starts the server
#   (stdio), asks it for that tool with the given arguments, and writes what it answered: its text
#   to answer.md, its pictures and other files beside it in files/. The server is started for this
#   one call and ended after it.
# Used by: harness.custom_entries.confined (the way of working "call" of a custom entry with MCP
#   servers). Standard library only, run with the system python and -I.
#
#   python3 -I mcp_call.py CALL.json OUTPUTS WHY
#     CALL.json  {"command": [the server], "env": {more variables}, "tool", "arguments", "seconds"}
#     OUTPUTS    the folder the answer goes in
#     WHY        a file for what went wrong, when it did (exit status 3)

import base64
import json
import os
import re
import subprocess
import sys
import threading

PROTOCOL = "2025-06-18"
KINDS = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp",
         "image/svg+xml": "svg", "audio/wav": "wav", "audio/mpeg": "mp3",
         "application/pdf": "pdf", "application/json": "json", "text/csv": "csv"}


# What the call could not do, in words.
class CallError(Exception):
    pass


# Sends request ``method`` as number ``mid`` to server ``proc`` and waits for its answer (what else
#   it says meanwhile is passed over; a request of its own is refused).
# Returns: The result. Errors: CallError.
def ask(proc, mid, method, params):
    say(proc, {"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
    for line in proc.stdout:
        try:
            got = json.loads(line)
        except ValueError:
            continue
        if not isinstance(got, dict):
            continue
        if "method" in got:
            if got.get("id") is not None:
                say(proc, {"jsonrpc": "2.0", "id": got["id"],
                           **({"result": {}} if got["method"] == "ping" else {"error": {
                               "code": -32601, "message": "not offered"}})})
            continue
        if got.get("id") != mid:
            continue
        if got.get("error"):
            err = got["error"]
            raise CallError(str(err.get("message") if isinstance(err, dict) else err))
        return got.get("result") or {}
    raise CallError("the server ended before it answered")


# Writes message ``msg`` to server ``proc``. Errors: CallError when it has ended.
def say(proc, msg):
    try:
        proc.stdin.write(json.dumps(msg).encode() + b"\n")
        proc.stdin.flush()
    except OSError as exc:
        raise CallError("the server ended before it answered") from exc


# Writes the content ``rows`` of a tool's answer into folder ``out``. Returns: its text.
def kept(rows, out):
    said, n = [], 0
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        inner = row.get("resource") if isinstance(row.get("resource"), dict) else row
        text = row.get("text") if row.get("type") == "text" else inner.get("text")
        if isinstance(text, str):
            said.append(text)
            continue
        raw = row.get("data") or inner.get("blob")
        if isinstance(raw, str):
            n += 1
            kind = str(inner.get("mimeType") or "")
            name = re.sub(r"[^A-Za-z0-9._-]", "_", str(inner.get("uri") or "").rpartition("/")[2])
            name = f"{n}-{name[-60:]}" if name.strip("._") else f"{n}.{KINDS.get(kind, 'bin')}"
            os.makedirs(os.path.join(out, "files"), exist_ok=True)
            with open(os.path.join(out, "files", name), "wb") as fh:
                fh.write(base64.b64decode(raw))
            said.append(f"(a file: files/{name})")
        elif row.get("uri"):
            said.append(str(row["uri"]))
    return "\n\n".join(said)


# The command. Returns: its exit status: 0 answered, 3 not.
def main(argv):
    with open(argv[0], encoding="utf-8") as fh:
        call = json.load(fh)
    out, why = argv[1], argv[2]
    proc = subprocess.Popen(call["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            env={**os.environ, **(call.get("env") or {})})
    ends = threading.Timer(float(call.get("seconds") or 1800), proc.kill)
    ends.daemon = True
    ends.start()
    problem = ""
    try:
        ask(proc, 1, "initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                    "clientInfo": {"name": "haskap", "version": "1"}})
        say(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        got = ask(proc, 2, "tools/call", {"name": call["tool"],
                                          "arguments": call.get("arguments") or {}})
        text = kept(got.get("content"), out)
        if not text and got.get("structuredContent") is not None:
            text = json.dumps(got["structuredContent"], ensure_ascii=False, indent=1)
        if got.get("isError"):
            problem = text or "the tool says it failed"
        else:
            with open(os.path.join(out, "answer.md"), "w", encoding="utf-8") as fh:
                fh.write(text or "(it answered with nothing)")
    except (CallError, OSError, ValueError) as exc:
        problem = str(exc) or type(exc).__name__
    finally:
        ends.cancel()
        proc.stdin.close()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
    if problem:
        with open(why, "w", encoding="utf-8") as fh:
            fh.write(problem[:20000])
        sys.stderr.write(problem[:2000] + "\n")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
