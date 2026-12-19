# adapters/blender_mcp_adapter/shim/serve.py
# Purpose: The MCP server command Blender MCP gives its host agent, run inside the host's
#   jail: starts the pinned Blender (with its window on the run's virtual display) with MCP
#   for Blender's add-on loaded unmodified from the pinned source, which starts its own socket
#   bridge on 127.0.0.1 (the jail's own loopback), waits until the bridge answers, then runs
#   MCP for Blender's own MCP server (blender_mcp.server.main) over stdio, unmodified, from the
#   pinned source. Blender is stopped when the server ends.
#   Poly Haven (CC0, no account) is turned on with the add-on's own scene setting
#   (blendermcp_use_polyhaven, its "Use assets from Poly Haven" checkbox), as a person would.
#   Each other library and generator (Sketchfab, Poly Pizza, Hyper3D Rodin, Hunyuan3D, Meshy,
#   Tripo, World Labs, or all of the generators through MCP for Blender Premium) is turned on
#   the same way exactly when the person connected its account in the entry's Setup: Haskap
#   writes the connected keys to the pack's accounts file (pack.accounts_env) and this loads
#   them into Blender's environment under the variables the add-on reads each from
#   (BLENDERMCP_<SERVICE>_API_KEY, ADDON_NAMES). Nothing is turned on without the person's own
#   key: no trial or built-in key is ever used.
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
# (On Windows longer: Blender's first start in a fresh sandbox reads its 1.3 GB as the virus
# scanner looks at each file.)
START_TIMEOUT = 180.0 if sys.platform == "win32" else 60.0
# The pack's accounts file under the host's home (manifest pack.accounts_env).
ACCOUNTS_FILE = ".blender-mcp/accounts.env"
# Each service's scene switch in the add-on, and the variables of the person's account that
# turn it on (all of them present).
SERVICES = (
    ("blendermcp_use_sketchfab", ("BLENDERMCP_SKETCHFAB_API_KEY",)),
    ("blendermcp_use_polypizza", ("BLENDERMCP_POLYPIZZA_API_KEY",)),
    ("blendermcp_use_hyper3d", ("BLENDERMCP_HYPER3D_API_KEY",)),
    ("blendermcp_use_hunyuan3d", ("BLENDERMCP_HUNYUAN3D_SECRET_ID",
                                  "BLENDERMCP_HUNYUAN3D_SECRET_KEY")),
    ("blendermcp_use_meshy", ("BLENDERMCP_MESHY_API_KEY",)),
    ("blendermcp_use_tripo", ("BLENDERMCP_TRIPO_API_KEY",)),
    ("blendermcp_use_worldlabs", ("BLENDERMCP_WORLDLABS_API_KEY",)),
)
# Each account's variable (harness.entries.accounts, the service's common name) and the one
# MCP for Blender's add-on reads it from (addon.py _get_config_value).
ADDON_NAMES = {
    "SKETCHFAB_API_KEY": "BLENDERMCP_SKETCHFAB_API_KEY",
    "POLYPIZZA_API_KEY": "BLENDERMCP_POLYPIZZA_API_KEY",
    "HYPER3D_API_KEY": "BLENDERMCP_HYPER3D_API_KEY",
    "TENCENTCLOUD_SECRET_ID": "BLENDERMCP_HUNYUAN3D_SECRET_ID",
    "TENCENTCLOUD_SECRET_KEY": "BLENDERMCP_HUNYUAN3D_SECRET_KEY",
    "TENCENTCLOUD_INTL": "BLENDERMCP_HUNYUAN3D_INTL",
    "MESHY_API_KEY": "BLENDERMCP_MESHY_API_KEY",
    "TRIPO_API_KEY": "BLENDERMCP_TRIPO_API_KEY",
    "TRIPO_DOMAIN": "BLENDERMCP_TRIPO_DOMAIN",
    "WORLDLABS_API_KEY": "BLENDERMCP_WORLDLABS_API_KEY",
}
# The generators MCP for Blender Premium serves (addon.py PREMIUM_INTEGRATIONS).
PREMIUM = ("blendermcp_use_meshy", "blendermcp_use_hyper3d", "blendermcp_use_hunyuan3d",
           "blendermcp_use_tripo", "blendermcp_use_worldlabs")
# Loads the add-on from its file under the name it is installed by, registers it, and turns
# on its Poly Haven setting in every scene; its own timer then starts the bridge once
# Blender's window is up (its auto-start default).
# On Windows, first: Blender's own Python making a private folder (os.mkdir with mode 0o700,
# as tempfile.mkdtemp does for the add-on's downloads) with the access list it inherits, as
# Haskap's jail does for every Python it starts (harness.entries.install.JAIL_HOOK_LINE).
# Since 3.12.4 such a folder gets an access list of its own, naming only the user, which the
# jail's AppContainer may then not open.
WINDOWS_MKDIR = ("import os; _mkdir = os.mkdir; "
                 "os.mkdir = lambda path, mode=0o777, *, dir_fd=None: _mkdir("
                 "path, 0o777 if mode == 0o700 else mode, dir_fd=dir_fd); ")
LOAD = ((WINDOWS_MKDIR if sys.platform == "win32" else "")
        + "import importlib.util as u, sys, bpy; "
        "s = u.spec_from_file_location('blender_mcp_addon', "
        "{path!r}); m = u.module_from_spec(s); sys.modules['blender_mcp_addon'] = m; "
        "s.loader.exec_module(m); m.register(); "
        "[setattr(c, k, v) for c in bpy.data.scenes for k, v in {settings!r}.items()]")


# Returns: The person's connected keys from the pack's accounts file in ``home`` ({} when
#   none is connected), each line NAME=VALUE as Haskap writes it.
def connected_keys(home: Path) -> dict[str, str]:
    try:
        text = (home / ACCOUNTS_FILE).read_text(encoding="utf-8")
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        name, sep, value = line.partition("=")
        if sep and value and (name in ADDON_NAMES or name.startswith("BLENDERMCP_")
                              or name == "FAL_KEY"):
            out[ADDON_NAMES.get(name, name)] = value
    return out


# Returns: (the variables Blender's add-on reads, the scene settings to turn on) for the
#   connected ``keys``: Poly Haven always; each service whose account is connected; Hyper3D
#   Rodin on fal.ai when only the person's fal.ai account is (its "fal.ai" mode, the fal key as
#   its key); Hunyuan3D's official API (with its international setting when the account says
#   so); Tripo's domain; every Premium generator when a Premium licence is connected.
def settings_for(keys: dict[str, str]) -> tuple[dict[str, str], dict[str, object]]:
    env = dict(keys)
    scene: dict[str, object] = {"blendermcp_use_polyhaven": True}
    if "BLENDERMCP_HYPER3D_API_KEY" not in env and env.get("FAL_KEY"):
        env["BLENDERMCP_HYPER3D_API_KEY"] = env["FAL_KEY"]
        scene["blendermcp_hyper3d_mode"] = "FAL_AI"
    env.pop("FAL_KEY", None)
    for setting, names in SERVICES:
        if all(env.get(n) for n in names):
            scene[setting] = True
    if scene.get("blendermcp_use_hunyuan3d"):
        scene["blendermcp_hunyuan3d_mode"] = "OFFICIAL_API"
        if env.pop("BLENDERMCP_HUNYUAN3D_INTL", "").strip().lower() in ("yes", "y", "true", "1"):
            scene["blendermcp_hunyuan3d_intl_pro"] = True
    domain = env.pop("BLENDERMCP_TRIPO_DOMAIN", "").strip().lower().lstrip(".")
    if scene.get("blendermcp_use_tripo") and domain in ("ai", "com"):
        scene["blendermcp_tripo_domain"] = domain
    if env.get("BLENDERMCP_PREMIUM_LICENSE_KEY") and env.get("BLENDERMCP_PREMIUM_INSTANCE_ID"):
        scene.update({s: True for s in PREMIUM})
    return env, scene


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
    keys, scene = settings_for(connected_keys(Path(os.environ.get("HOME") or "/nonexistent")))
    proc = subprocess.Popen([blender, "--factory-startup", "--python-expr",
                             LOAD.format(path=str(addon), settings=scene)],
                            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                            env={**os.environ, **keys})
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
