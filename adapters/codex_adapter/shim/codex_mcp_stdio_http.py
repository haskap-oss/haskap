# adapters/codex_adapter/shim/codex_mcp_stdio_http.py
# Purpose: On Windows, how Codex reaches its MCP servers (Haskap's web and ask tools, a skill
#   pack's) from Haskap's sandbox. Codex starts a stdio MCP server on named pipes it names
#   "\\.\pipe\codex-mcp-<uuid>", which a program in an AppContainer may not make, so no stdio
#   server of Codex's starts there; Codex reaches an MCP server over HTTP (MCP's streamable
#   HTTP transport) too. This program runs in Codex's sandbox: for each server it serves
#   127.0.0.1:<its port> with Haskap's own HTTP bridge (codex_mcp_http.serve, the one Haskap's
#   Codex sessions use on Windows), whose connection to the tool is here the server itself,
#   started by this program with ordinary pipes (a fresh one at each initialize), then starts
#   Codex (the command after ``--``) as its own child, with this program's standard input,
#   output and error, and ends with it, with its exit status. A post must carry the bearer token
#   in codex_mcp_http.TOKEN_ENV, which Codex is given too.
#   SPEC (a JSON file): {"servers": {name: {"port", "command", "args", "cwd", "env": {variable:
#   the variable of this program's environment holding its value}, "pass": [variable...]}},
#   "drop": [variable...]}. Values are read from the
#   environment so the jail rewrites a place it names as it rewrites every variable. SPEC may be
#   that JSON itself (a hosted Codex session's step adds its folder's own servers to Haskap's:
#   adapters/_shared/injail/project_session.py).
#   A server is started with BASE and the variables its "pass" names of this program's
#   environment, never the run's grant (``drop``) or the bridge's token, and its own variables.
# Used by: adapters/codex_adapter/runner.py (_windows_mcp, mcp_http_program), copied with
#   codex_mcp_http.py and mcp_bridge.py into a sealed folder of the run's scratch and started as
#   ``python -I codex_mcp_stdio_http.py SPEC -- ARGV...``; by a hosted Codex session's step
#   (project_session._with_served) where Codex is given none of Haskap's servers. Standard
#   library only.

from __future__ import annotations

import json
import os
import subprocess
import sys

# What of its own environment a server is given besides its own variables and those the spec
# names to pass (as Codex gives a stdio server a few of its own): what a Windows program needs
# to start, its home and temporary folders, and what Haskap's jail gives every Python and Node
# program there (windows_jail.with_helpers).
BASE = ("SystemRoot", "windir", "ComSpec", "PATH", "PATHEXT", "SystemDrive", "HOME",
        "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR", "LANG",
        "PYTHONPATH", "NODE_OPTIONS")


# One server process standing for the tool server's socket codex_mcp_http connects to: what it
# writes is a message to the server, what it reads the server's output.
class _Server:
    def __init__(self, spec: dict, drop) -> None:
        given = {k.upper() for k in (*BASE, *(spec.get("pass") or ()))}
        env = {k: v for k, v in os.environ.items() if k.upper() in given and k not in drop}
        env.update({k: os.environ.get(v, "") for k, v in (spec.get("env") or {}).items()})
        self.proc = subprocess.Popen([spec["command"], *spec.get("args", [])],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     cwd=spec.get("cwd") or None, env=env)

    def makefile(self, _mode: str = "rb"):
        return self.proc.stdout

    def sendall(self, data: bytes) -> None:
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except ValueError as exc:
            raise OSError(str(exc)) from exc

    def close(self) -> None:
        for f in (self.proc.stdin, self.proc.stdout):
            try:
                f.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[2] != "--":
        sys.stderr.write("usage: codex_mcp_stdio_http.py SPEC -- ARGV...\n")
        return 64
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    import codex_mcp_http
    import mcp_bridge

    if argv[1].startswith("{"):
        spec = json.loads(argv[1])
    else:
        with open(argv[1], encoding="utf-8") as f:
            spec = json.load(f)
    token = os.environ.get(codex_mcp_http.TOKEN_ENV, "")
    if len(token) < 32:
        sys.stderr.write(f"codex_mcp_stdio_http.py: no token in {codex_mcp_http.TOKEN_ENV}\n")
        return 64
    servers = spec.get("servers") or {}
    drop = {*spec.get("drop", ()), codex_mcp_http.TOKEN_ENV}
    # codex_mcp_http connects to a server's socket by its path: here each "path" is a server's
    # name, and the connection that server's own process.
    mcp_bridge._windows_connect = lambda name: _Server(servers[name], drop)
    running = [codex_mcp_http.serve(name, int(s["port"]), token) for name, s in servers.items()]
    child = subprocess.Popen(argv[3:])
    code = child.wait()
    for server in running:
        server.shutdown()
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
