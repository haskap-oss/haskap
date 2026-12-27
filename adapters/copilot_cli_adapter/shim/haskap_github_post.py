# adapters/copilot_cli_adapter/shim/haskap_github_post.py
# Purpose: Sends one MCP request to GitHub's own MCP server and keeps its answer, in the jail of
#   its own that Haskap's sender gives it (adapters/copilot_cli_adapter/sender.py): its one way out
#   reaches that server alone. HASKAP_GITHUB_REQUEST holds the request ({"path", "headers",
#   "message"}: in no file, as the run could change one after the person said yes) and GH_TOKEN the
#   person's token; it writes answer.json ({"status", "session", "message" or "error"}) in the
#   folder it is given.
# Used by: adapters/copilot_cli_adapter/sender.py. Standard library only.

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

HOST = "api.githubcopilot.com"


# Returns: The JSON-RPC answer in ``body``, which may be an event stream; None for none.
def message(body: str, stream: bool) -> dict | None:
    parts = [body] if not stream else [
        "\n".join(line[5:].lstrip() for line in event.splitlines() if line.startswith("data:"))
        for event in body.replace("\r\n", "\n").split("\n\n")]
    for part in parts:
        try:
            doc = json.loads(part)
        except ValueError:
            continue
        if isinstance(doc, dict) and ("result" in doc or "error" in doc):
            return doc
    return None


def main(work: Path) -> int:
    ask = json.loads(os.environ["HASKAP_GITHUB_REQUEST"])
    req = urllib.request.Request(
        f"https://{HOST}{ask['path']}", json.dumps(ask["message"]).encode(), method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "Haskap",
                 "Accept": "application/json, text/event-stream",
                 "Authorization": f"Bearer {os.environ['GH_TOKEN']}", **ask["headers"]})
    try:
        with urllib.request.urlopen(req, timeout=100) as r:
            body = r.read().decode("utf-8", "replace")
            out = {"status": r.status, "session": r.headers.get("Mcp-Session-Id") or "",
                   "message": message(body, "event-stream" in (r.headers.get("Content-Type")
                                                               or ""))}
    except urllib.error.HTTPError as exc:
        out = {"status": exc.code, "error": exc.read(2000).decode("utf-8", "replace")}
    except OSError as exc:
        out = {"status": 0, "error": str(getattr(exc, "reason", exc))}
    (work / "answer.json").write_text(json.dumps(out), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
