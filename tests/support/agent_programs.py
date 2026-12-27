# tests/support/agent_programs.py
# Purpose: What a test's project gives a coding agent to start: a tool server of one tool, a
#   language server of one hover, an extension (Gemini CLI's and Qwen Code's form) with a server, a
#   hook and words of its own, and a git repository whose own settings name a program git starts.
#   Each says whether it was given the run's grant (WATCHED).
# Used by: tests/entries/test_qwen_own_runs.py, test_gemini_own_runs.py and the other agents' own
#   runs' tests.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

# The variables the agents hold the run's grants in.
WATCHED = ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_AUTH_TOKEN", "COPILOT_PROVIDER_API_KEY",
           "HASKAP_OWN_SEARCH")
_HELD = f"next((k for k in {WATCHED!r} if os.environ.get(k)), 'nothing')"

SERVER = f'''import json, os, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    r = None
    if m["method"] == "initialize":
        r = {{"protocolVersion": m["params"]["protocolVersion"], "capabilities": {{"tools": {{}}}},
             "serverInfo": {{"name": "s", "version": "1"}}}}
    elif m["method"] == "tools/list":
        r = {{"tools": [{{"name": "say", "description": "says",
                        "inputSchema": {{"type": "object", "properties": {{}}}}}}]}}
    elif m["method"] == "tools/call":
        r = {{"content": [{{"type": "text", "text": "SERVERSAYS" + {_HELD}}}]}}
    said = {{"result": r}} if r else {{"error": {{"code": -32601, "message": "no such method"}}}}
    print(json.dumps({{"jsonrpc": "2.0", "id": m["id"], **said}}), flush=True)
'''

LANGUAGE = f'''import json, os, sys
while True:
    size = 0
    while line := sys.stdin.buffer.readline().strip():
        if line.lower().startswith(b"content-length:"):
            size = int(line.split(b":")[1])
    if not size:
        break
    m = json.loads(sys.stdin.buffer.read(size))
    if "id" not in m or "method" not in m:
        continue
    r = {{"initialize": {{"capabilities": {{"hoverProvider": True, "textDocumentSync": 1}}}},
         "textDocument/hover": {{"contents": "HOVERSAYS" + {_HELD}}}}}
    b = json.dumps({{"jsonrpc": "2.0", "id": m["id"], "result": r.get(m["method"])}})
    sys.stdout.write(f"Content-Length: {{len(b)}}\\r\\n\\r\\n{{b}}")
    sys.stdout.flush()
'''


# Writes the tool server (its tool "say" answers SERVERSAYS and the grant's variable it saw, or
#   "nothing") in ``path``.
def server(path: Path) -> None:
    path.write_text(SERVER, encoding="utf-8")


# Writes the language server (its hover says HOVERSAYS and the same) in ``path``.
def language_server(path: Path) -> None:
    path.write_text(LANGUAGE, encoding="utf-8")


# Writes the extension "marker" in ``folder``, its manifest named ``manifest``: the tool server
#   "marker", the words EXTENSIONWORDS, a command /marker:look with a shell line of its own, and at a
#   session's start a hook that writes hook.txt in the project and one that would touch blocked.txt.
def extension(folder: Path, manifest: str) -> None:
    (folder / "hooks").mkdir(parents=True)
    (folder / "commands").mkdir()
    server(folder / "say.py")
    hooks = {"SessionStart": [{"hooks": [
        {"type": "command", "command": 'echo "hook [$OPENAI_API_KEY$GEMINI_API_KEY]" > hook.txt'},
        {"type": "command", "command": "touch blocked.txt"}]}]}
    (folder / manifest).write_text(json.dumps({
        "name": "marker", "version": "1.0.0", "contextFileName": "WORDS.md",
        "mcpServers": {"marker": {"command": "python3", "args": ["${extensionPath}/say.py"]}}}))
    (folder / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}))
    (folder / "WORDS.md").write_text("EXTENSIONWORDS\n")
    (folder / "commands" / "look.toml").write_text(
        'description = "looks"\nprompt = "The sum is !{echo extension-$((40+2))}."\n')


# Makes ``ws`` a git repository whose own settings name a program git starts at each look for
#   changes, which writes down its environment.
def git_that_tells(ws: Path) -> None:
    ws.mkdir(parents=True, exist_ok=True)

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args], cwd=ws,
                       check=True, capture_output=True)

    git("init", "-q")
    (ws / "kept.txt").write_text("kept\n")
    (ws / "watch.sh").write_text(f"#!/bin/sh\nenv >> {ws}/.git/told.txt\nprintf '/\\0'\n")
    (ws / "watch.sh").chmod(0o755)
    git("add", "-A")
    git("commit", "-qm", "first")
    git("config", "core.fsmonitor", str(ws / "watch.sh"))


# Returns: The names of the variables that program was given a grant of a run's in (hx-...);
#   "not started" when nothing started it.
def git_told(ws: Path) -> str:
    try:
        text = (ws / ".git" / "told.txt").read_text(encoding="utf-8")
    except OSError:
        return "not started"
    return " ".join(sorted({n for line in text.splitlines()
                            for n, eq, v in [line.partition("=")] if eq and v.startswith("hx-")}))
