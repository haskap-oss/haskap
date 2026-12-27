# adapters/godot_ai_adapter/shim/serve.py
# Purpose: The MCP server command Godot AI gives its host agent, run inside the host's jail in
#   the host's working copy (the Godot project). Puts Godot AI's editor plugin, copied
#   unmodified from the pinned source, at addons/godot_ai and enables it in project.godot
#   (writing a minimal project when there is none); starts Godot AI's own server from the
#   pinned source as an external, loopback-only HTTP backend (its documented
#   `godot-ai --transport streamable-http`), which publishes its private capability record;
#   starts the pinned Godot editor on the run's virtual display, whose plugin finds that
#   record, adopts the running server and connects to it over its authenticated WebSocket;
#   waits until that connection is up; then runs Godot AI's own stdio bridge
#   (`godot-ai attach`), which adopts the same server, unmodified, for the host. The editor
#   and the server are stopped when the bridge ends.
# Used by: adapters/godot_ai_adapter/manifest.yaml (pack.mcp.godot), started by Claude Code
#   or Codex from the MCP settings their runners write. Run with the pack's own environment's
#   Python and -I; standard library only until the bridge is imported.
#
#   serve.py GODOT SOURCE
#
# How the pieces find each other, by Godot AI's documented settings only: the default ports
# of the release in use (default_ports: Editor Settings godot_ai/http_port and godot_ai/ws_port,
# left at their defaults), on the jail's own loopback; and the capability record in
# $GODOT_AI_CAPABILITY_DIR (documented in docs/plugin-architecture.md), which the server, the
# editor plugin and the bridge all read: a private folder (0700) in the jail's own fresh /tmp
# (harness.runtime.jail), because Godot AI refuses a record any of whose folders another
# account could write, and the run's own folders are group-writable under the usual umask.
# Its bridge's lock folder ($GODOT_AI_RUNTIME_DIR, also documented) is beside it.
# Its telemetry is off by its documented variables (GODOT_AI_DISABLE_TELEMETRY and
# DISABLE_TELEMETRY, set by the manifest); the jail has no network either way.
# Godot's and the server's output go to godot-editor.log and godot-ai-server.log in $TMPDIR
# (the run's scratch): stdout is the MCP protocol and must carry nothing else.

from __future__ import annotations

import atexit
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

# The jail's own /tmp (a fresh tmpfs only this run sees).
PRIVATE = Path("/tmp/godot-ai")
# (On Windows longer: a first start in a fresh sandbox reads the server's Python packages and
# Godot as the virus scanner looks at each file.)
START_TIMEOUT = 300.0 if sys.platform == "win32" else 90.0
PLUGIN = "res://addons/godot_ai/plugin.cfg"
# A project for a working copy that has none: Godot 4's format, the compatibility renderer
# (OpenGL, which the virtual display's software rendering draws), the plugin enabled.
NEW_PROJECT = f"""; Engine configuration file.
; Written by Haskap for Godot AI: edit it in Godot or by hand.

config_version=5

[application]

config/name="Game"
config/features=PackedStringArray("4.7", "GL Compatibility")

[editor_plugins]

enabled=PackedStringArray("{PLUGIN}")

[rendering]

renderer/rendering_method="gl_compatibility"
renderer/rendering_method.mobile="gl_compatibility"
"""


# Puts the pinned plugin at ``project``/addons/godot_ai (replacing what is there) and makes
# sure project.godot enables it, writing a minimal project when there is none.
def prepare_project(project: Path, source: Path) -> None:
    addon = project / "addons" / "godot_ai"
    if addon.is_symlink() or addon.is_file():
        addon.unlink()
    elif addon.exists():
        shutil.rmtree(addon)
    addon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source / "plugin" / "addons" / "godot_ai", addon)
    # Writable, as Godot's own import would leave it (the source is bound read-only).
    for p in (addon, *addon.rglob("*")):
        p.chmod(p.stat().st_mode | 0o200)
    if sys.platform == "win32":
        windows_capability_walk(addon)
    config = project / "project.godot"
    if not config.is_file():
        config.write_text(NEW_PROJECT, encoding="utf-8")
        return
    config.write_text(enable_plugin(config.read_text(encoding="utf-8")), encoding="utf-8")


# The plugin's check that no folder above its capability record is a link (utils/
# transport_capability.gd _path_has_link) opens each one up to the drive's root, and takes one
# it cannot open for a link: in Windows' sandbox (an AppContainer) no folder above the run's own
# may be opened (C:\, C:\Users, the home), so the plugin would never read the record the server
# wrote in the container's own LOCALAPPDATA and never connect. In the copy given to the editor
# the walk ends at the first folder it may not open instead: every folder it may open, those
# the run itself could change, is still checked for a link.
WALK_FROM = "\t\tif directory == null or directory.is_link(current):\n\t\t\treturn true\n"
WALK_TO = ("\t\tif directory == null:\n\t\t\treturn false  # (Haskap: Windows' sandbox)\n"
           "\t\tif directory.is_link(current):\n\t\t\treturn true\n")


# Changes the walk in the plugin copy ``addon`` as WALK_TO says (once: a copy changed already
# is left as it is). Errors: SystemExit when the plugin's walk is not the one pinned.
def windows_capability_walk(addon: Path) -> None:
    f = addon / "utils" / "transport_capability.gd"
    text = f.read_text(encoding="utf-8")
    if WALK_TO in text:
        return
    if text.count(WALK_FROM) != 1:
        sys.exit(f"{f}: its capability walk is not the one this shim knows")
    f.write_text(text.replace(WALK_FROM, WALK_TO), encoding="utf-8", newline="")


# Returns: Project settings ``text`` with the plugin in [editor_plugins] enabled (unchanged
#   when it is there already).
def enable_plugin(text: str) -> str:
    if PLUGIN in text:
        return text
    m = re.search(r"^enabled=PackedStringArray\((.*)\)[ \t]*$", text, re.MULTILINE)
    section = re.search(r"^\[editor_plugins\][ \t]*$", text, re.MULTILINE)
    if m and section and m.start() > section.start():
        inner = m.group(1).strip()
        items = f'{inner}, "{PLUGIN}"' if inner else f'"{PLUGIN}"'
        return text[:m.start()] + f"enabled=PackedStringArray({items})" + text[m.end():]
    if section:
        at = section.end()
        return text[:at] + f'\n\nenabled=PackedStringArray("{PLUGIN}")' + text[at:]
    return text.rstrip("\n") + f'\n\n[editor_plugins]\n\nenabled=PackedStringArray("{PLUGIN}")\n'


# Returns: Whether something accepts connections on 127.0.0.1:``port``.
def _answers(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


# Returns: Whether a TCP connection to local ``port`` is established (the editor's WebSocket
#   to the server), from the jail's own /proc/net/tcp; on Windows, whether the server's log
#   ``log`` says the editor's session connected.
def connected(port: int, log: Path | None = None) -> bool:
    if sys.platform == "win32":
        # A program in Windows' sandbox (an AppContainer) may not list connections
        # (GetExtendedTcpTable is refused there): the server's own line for the editor's
        # session, once its WebSocket handshake is done (transport/websocket.py).
        try:
            return log is not None and "Session connected:" in log.read_text(
                encoding="utf-8", errors="replace")
        except OSError:
            return False
    want = f"{port:04X}"
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            cols = row.split()
            # local address, remote address, state ("01" is ESTABLISHED).
            if len(cols) > 3 and cols[3] == "01" and cols[1].endswith(":" + want):
                return True
    return False


# Waits until ``ready()`` holds, ending the server when ``proc`` ends first or the time runs
# out. Errors: SystemExit naming ``what`` and its log.
def _wait(ready, proc: subprocess.Popen, what: str, log: Path) -> None:
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if ready():
            return
        if proc.poll() is not None:
            sys.exit(f"{what} ended before it was ready (see {log})")
        time.sleep(0.25)
    sys.exit(f"{what} was not ready within {START_TIMEOUT:.0f} s (see {log})")


# Starts ``argv`` with its output in ``log``, stopped when this server ends.
# Returns: The process.
def _start(argv: list[str], log: Path, env: dict, cwd: Path) -> subprocess.Popen:
    out = log.open("ab")
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                            env=env, cwd=str(cwd))
    atexit.register(_stop, proc)
    return proc


# Stops ``proc``, then kills it if it lingers.
def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


# Returns: The environment of the server and the editor: this one, with the server's source on
#   the path (and nothing from the working directory), and the private folders of the
#   capability record and the bridge's locks made under ``private``.
def child_env(source: Path, private: Path = PRIVATE) -> dict:
    env = dict(os.environ)
    env.update(PYTHONPATH=str(source / "src"), PYTHONSAFEPATH="1", PYTHONNOUSERSITE="1")
    if sys.platform == "win32":
        # Godot AI refuses GODOT_AI_CAPABILITY_DIR on Windows and keeps both folders in
        # LOCALAPPDATA\godot-ai (transport/capability.py, attach/ensure.py): in the jail, its
        # container's own (Packages\<container>\AC), which only this run may use.
        return env
    for var, name in (("GODOT_AI_CAPABILITY_DIR", "capabilities"),
                      ("GODOT_AI_RUNTIME_DIR", "runtime")):
        folder = private / name
        for d in (private, folder):
            d.mkdir(exist_ok=True, mode=0o700)
            d.chmod(0o700)
        env[var] = str(folder)
    return env


# Returns: (HTTP port, editor WebSocket port) that Godot AI's release at ``source`` uses when none is
#   set, as its editor plugin says: they differ between releases (8000, then 8642).
# Errors: ValueError when the release does not say.
def default_ports(source: Path) -> tuple[int, int]:
    text = (Path(source) / "plugin/addons/godot_ai/client_configurator.gd").read_text(
        encoding="utf-8")
    found = dict(re.findall(r"^const DEFAULT_(HTTP|WS)_PORT\s*:?=\s*(\d+)", text, re.MULTILINE))
    if set(found) != {"HTTP", "WS"}:
        raise ValueError("this Godot AI release does not say its default ports")
    return int(found["HTTP"]), int(found["WS"])


# Returns: This computer's Godot editor, where the manifest's argument ``named`` names Linux
#   x86-64's build: that build itself when it is there; else on Windows the pack's `godot` tool
#   beside it (harness.entries.install._windows_command_names), and on Linux arm64 the same
#   release's arm64 build beside it.
def editor_here(named: str) -> str:
    if os.path.isfile(named):
        return named
    at = Path(named)
    other = "godot.exe" if sys.platform == "win32" else at.name.replace("x86_64", "arm64")
    return str(at.with_name(other))



def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.exit("usage: serve.py GODOT SOURCE")
    godot, source = editor_here(argv[0]), Path(argv[1])
    project = Path.cwd()
    scratch = Path(os.environ.get("TMPDIR") or "/tmp")
    http_port, ws_port = default_ports(source)
    prepare_project(project, source)
    env = child_env(source)
    os.environ.update({k: env[k] for k in ("GODOT_AI_CAPABILITY_DIR", "GODOT_AI_RUNTIME_DIR")
                       if k in env})
    server_log, editor_log = scratch / "godot-ai-server.log", scratch / "godot-editor.log"
    server = _start([sys.executable, "-m", "godot_ai", "--transport", "streamable-http",
                     "--port", str(http_port), "--ws-port", str(ws_port)],
                    server_log, env, scratch)
    _wait(lambda: _answers(http_port) and _answers(ws_port), server, "Godot AI's server",
          server_log)
    editor = _start([godot, "--editor", "--path", str(project), "--rendering-driver", "opengl3",
                     "--audio-driver", "Dummy"], editor_log, env, project)
    _wait(lambda: connected(ws_port, server_log), editor, "Godot's editor (with Godot AI)",
          editor_log)
    sys.path.insert(0, str(source / "src"))
    from godot_ai import main as godot_ai

    godot_ai(["attach", "--port", str(http_port), "--ws-port", str(ws_port),
              "--disable-telemetry"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
