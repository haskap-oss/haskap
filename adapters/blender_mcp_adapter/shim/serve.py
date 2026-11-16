# adapters/blender_mcp_adapter/shim/serve.py
# Purpose: The MCP server command Blender MCP gives its host agent, run inside the host's
#   jail: starts the pinned Blender (with its window on the run's virtual display) with MCP
#   for Blender's add-on loaded unmodified from the pinned source, which starts its own socket
#   bridge on 127.0.0.1 (the jail's own loopback), waits until the bridge answers, then runs
#   MCP for Blender's own MCP server (blender_mcp.server.main) over stdio, unmodified, from the
#   pinned source. Blender is stopped when the server ends.
#   Poly Haven (CC0, no account) is turned on with the add-on's own scene setting
#   (blendermcp_use_polyhaven, its "Use assets from Poly Haven" checkbox), as a person would;
#   its hosts are the pack's network.hosts. Every other library and generator stays off.
# Used by: adapters/blender_mcp_adapter/manifest.yaml (pack.mcp.blender), started by Claude
#   Code from the --mcp-config its runner writes. Run with the pack's own environment's Python
#   and -I; standard library only until the server is imported.
#
#   serve.py BLENDER SOURCE
#
# Blender's output goes to blender.log in $TMPDIR (the run's scratch): stdout is the MCP
# protocol and must carry nothing else.

from __future__ import annotations

import atexit
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

PORT = 9876
START_TIMEOUT = 60.0
# Loads the add-on from its file under the name it is installed by, registers it, and turns
# on its Poly Haven setting in every scene; its own timer then starts the bridge once
# Blender's window is up (its auto-start default).
LOAD = ("import importlib.util as u, sys, bpy; "
        "s = u.spec_from_file_location('blender_mcp_addon', "
        "{path!r}); m = u.module_from_spec(s); sys.modules['blender_mcp_addon'] = m; "
        "s.loader.exec_module(m); m.register(); "
        "[setattr(c, 'blendermcp_use_polyhaven', True) for c in bpy.data.scenes]")


# Returns: Whether something accepts connections on 127.0.0.1:``port``.
def _answers(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


# Starts Blender with the add-on and waits for its bridge.
# Returns: The Blender process. Errors: SystemExit when Blender ends or does not answer.
def start_blender(blender: str, source: Path, log: Path) -> subprocess.Popen:
    addon = source / "addon.py"
    out = log.open("ab")
    proc = subprocess.Popen([blender, "--factory-startup", "--python-expr",
                             LOAD.format(path=str(addon))],
                            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
    atexit.register(_stop, proc)
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            sys.exit(f"Blender ended before its MCP bridge started (see {log})")
        if _answers(PORT):
            return proc
        time.sleep(0.25)
    sys.exit(f"Blender's MCP bridge did not answer within {START_TIMEOUT:.0f} s (see {log})")


# Stops Blender, then kills it if it lingers.
def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.exit("usage: serve.py BLENDER SOURCE")
    blender, source = argv[0], Path(argv[1])
    log = Path(os.environ.get("TMPDIR") or "/tmp") / "blender.log"
    start_blender(blender, source, log)
    sys.path.insert(0, str(source / "src"))
    from blender_mcp.server import main as serve

    sys.argv = ["mcp-for-blender"]
    serve()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
