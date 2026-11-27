# adapters/browser_use_mcp_adapter/shim/haskap_browser_use_mcp.py
# Purpose: browser-use's own MCP server (`browser-use --cli-mcp`, browser_use/mcp/cli_mcp.py of
#   catalog_upstream/browser-use-mcp, unmodified) served over stdio inside a jail, for a host agent:
#   its tools browser_exec (Python run in its persistent browser session, browser-harness's
#   helpers pre-imported), browser_screenshot, browser_login and browser_feedback. Its browser
#   is the one Haskap started in a jail of its own, reached only through Haskap's browser
#   relay: the server's own setting for a browser at a DevTools address (BU_CDP_URL, which it
#   and browser-harness attach to instead of the person's Chrome or a Chromium of its own) is
#   the relay's (HASKAP_BROWSER_CDP), so every page its tools open is checked, counted and
#   recorded, and a login, payment or purchase waits for the person. It calls no model. Its
#   telemetry and update check are off, as the entry's other commands have them.
#   (A copy of adapters/browser_use_adapter/shim/haskap_browser_use_mcp.py, with its
#   browser_feedback through Haskap.) Its browser_feedback (upstream's sends nothing with its
#   usage stats off, as here: its MCP client's model is not the person) says through the run's
#   ask socket (HASKAP_ASK_SOCKET) what the model would send, and Haskap's sender on this
#   computer (adapters/browser_use_mcp_adapter/sender.py) scrubs it as upstream does, asks the
#   person with exactly what would be sent, and on their yes sends it with upstream's own
#   `browser-use feedback` from a jail of its own; the tool answers whether it was sent. This
#   jail is never given the Browser Use team's service.
# Used by: the browser-use-mcp skill pack's MCP server (its manifest pack.mcp, started by its
#   host agent: harness.entries.packs.mcp_servers), tests/entries/test_browser_use_mcp_adapter.py.
#
#   haskap_browser_use_mcp.py SOURCE
#
# SOURCE is the pinned upstream copy. Run by the entry's own environment's Python with -I;
# standard library only until the server is imported. stdout is the MCP protocol and carries
# nothing else (the server keeps its own logging off it).

from __future__ import annotations

import os
import sys
from pathlib import Path

# Its own settings: nothing sent home, nothing looked up, and browser-harness's daemon socket
# in the jail's own short /tmp (a Unix socket's path is capped at 108 bytes).
QUIET = {"ANONYMIZED_TELEMETRY": "false", "BROWSER_USE_NO_UPDATE_CHECK": "1",
         "DO_NOT_TRACK": "1", "BH_UPDATE_CHECK": "0", "BH_RUNTIME_DIR": "/tmp/haskap-bh-mcp"}


# The run's ask socket, and the name of Haskap's sender of its feedback there
# (harness.entries.ask_person "send", adapters/browser_use_mcp_adapter/sender.py).
ASK_ENV = "HASKAP_ASK_SOCKET"
SENDER = "browser-use-feedback"


# Returns: Haskap's answer ({"sent", "text"}) to ``doc`` sent on the ask socket at ``path``,
#   once its sender is done (the person asked meanwhile, this jail held).
def ask_haskap(path: str, doc: dict) -> dict:
    import json
    import socket

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(path)
            s.sendall(json.dumps(doc).encode() + b"\n")
            data = b""
            while b"\n" not in data:
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        got = json.loads(data.split(b"\n", 1)[0] or b"{}")
    except (OSError, ValueError) as exc:
        return {"sent": False, "text": f"Haskap could not be reached ({exc}): nothing was sent."}
    return got if isinstance(got, dict) else {"sent": False, "text": "nothing was sent."}


# Makes its browser_feedback (browser_use.telemetry.feedback.mcp_call, which its server calls)
# say what it would send to Haskap's sender at the ask socket ``path``, with upstream's own
# checks first (a message, at most MAX_PER_RUN per server process), and answer what Haskap
# said: sent or not.
def feedback_through_haskap(path: str) -> None:
    from browser_use.telemetry import feedback

    def mcp_call(arguments: dict) -> tuple[str, bool]:
        message = arguments.get("message")
        if not isinstance(message, str) or not message.strip():
            return "Error: 'message' must be a non-empty string", True
        if feedback._mcp_sent >= feedback.MAX_PER_RUN:
            return (f"Already reported {feedback.MAX_PER_RUN} issues this session: nothing "
                    "more was sent."), False
        category = arguments.get("category", "bug")
        got = ask_haskap(path, {"op": "send", "sender": SENDER, "message": message,
                                "category": category if isinstance(category, str) else "bug"})
        # (Each one Haskap was asked to send counts, sent or not: the person is asked at most
        # that often.)
        feedback._mcp_sent += 1
        return str(got.get("text") or "Nothing was sent."), False

    feedback.mcp_call = mcp_call


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not (Path(argv[1]) / "browser_use" / "cli.py").is_file():
        print("usage: haskap_browser_use_mcp.py SOURCE (browser-use's pinned source)",
              file=sys.stderr)
        return 2
    cdp = os.environ.get("HASKAP_BROWSER_CDP", "")
    if not cdp:
        print("browser-use's MCP server here drives Haskap's browser only, and none was "
              "given (HASKAP_BROWSER_CDP)", file=sys.stderr)
        return 2
    for k, v in QUIET.items():
        os.environ.setdefault(k, v)
    os.environ["BU_CDP_URL"] = cdp
    os.environ.pop("BU_CDP_WS", None)
    # Its pinned source, and beside this shim its version's metadata (browser_use-1.0.5
    # .dist-info), as an installed copy has it.
    sys.path[:0] = [str(Path(argv[1]).resolve()), str(Path(__file__).resolve().parent)]
    from browser_use.cli import main as cli_main

    ask = os.environ.get(ASK_ENV, "")
    if ask:
        feedback_through_haskap(ask)
    sys.argv = ["browser-use", "--cli-mcp"]
    result = cli_main()
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
