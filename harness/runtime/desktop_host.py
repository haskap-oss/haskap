# harness/runtime/desktop_host.py
# Purpose: Says whether this backend runs behind a Haskap desktop app, and which address
#   that app's window actually uses for it.
# Used by: harness.ui.server (the address the setup page and sign-in emails name, Access &
#   devices, /api/meta), harness.access.mailer (the code email's wording).
#
# The desktop apps reach the backend in four ways:
#   - "container": the backend runs in the desktop's private Linux container in
#     Windows' local Docker engine. Its Dockerfile sets
#     HASKAP_DESKTOP_CONTAINER=1 and HASKAP_DESKTOP_PORT; scripts/desktop.py publishes that
#     port on the host's 127.0.0.1 only, and refuses a container whose published and
#     configured ports differ. The window opens http://127.0.0.1:<that port>/.
#   - "native": the Electron Mac host starts desktop/macos/runtime/launcher.py as a
#     local process, which sets HASKAP_NATIVE_DESKTOP=1; it serves on the Mac's own
#     127.0.0.1, and the window opens the URL the launcher's handshake names.
#   - "native-windows": the Electron Windows host starts desktop/windows/runtime/launcher.py
#     as a local process, which sets the same HASKAP_NATIVE_DESKTOP=1, on win32; it serves on
#     the PC's own 127.0.0.1, and the window opens the URL the launcher's handshake names.
#     Told apart from the Mac app here, so nothing it says names a Mac.
#   - "native-linux": the packaged Linux source runs with HASKAP_LINUX_DESKTOP=1
#     and names its own server port. Native Linux gateway support stays available.
# In each case the Electron host accepts only http://127.0.0.1:<port>
# (desktop/electron/policy.cjs backendURL); it refuses localhost and [::1].
#
# What this module decides changes wording and turns features off; it never lets a request
# in. Host, Origin, owner-session and peer checks are made exactly as without it, so a
# process that sets these variables itself gains nothing.

from __future__ import annotations

import os
import sys

CONTAINER_ENV = "HASKAP_DESKTOP_CONTAINER"
PORT_ENV = "HASKAP_DESKTOP_PORT"
NATIVE_ENV = "HASKAP_NATIVE_DESKTOP"
LINUX_ENV = "HASKAP_LINUX_DESKTOP"


# Returns: "native" for the Electron Mac host, "native-windows" for the Electron Windows host,
#   "native-linux" for packaged Linux, "container" for the private Linux container, "" for an
#   ordinary install (a browser on the computer that runs Haskap, or through the HTTPS gateway).
def kind() -> str:
    if os.environ.get(NATIVE_ENV) == "1":
        return "native-windows" if sys.platform == "win32" else "native"
    if os.environ.get(CONTAINER_ENV) == "1":
        return "container"
    if sys.platform == "linux" and os.environ.get(LINUX_ENV) == "1":
        return "native-linux"
    return ""


# Returns: The port the desktop window connects to: the container's published port
#   (HASKAP_DESKTOP_PORT, the same number as the container's own listening port), or the
#   server's own port for a native process. 0 when not behind a desktop app, or when the
#   container's published port is missing, malformed, or differs from server_port (a
#   misconfigured container whose address cannot be told from here).
def client_port(server_port: int) -> int:
    which = kind()
    if which in ("native", "native-windows", "native-linux"):
        return server_port if 1 <= server_port <= 65535 else 0
    if which == "container":
        raw = os.environ.get(PORT_ENV, "")
        if not raw.isdigit():
            return 0
        port = int(raw)
        return port if 1024 <= port <= 65535 and port == server_port else 0
    return 0


# Returns: The origin the desktop window opens, "http://127.0.0.1:<client_port>", or ""
#   when not behind a desktop app (or its port cannot be told).
def client_origin(server_port: int) -> str:
    port = client_port(server_port)
    return f"http://127.0.0.1:{port}" if port else ""


# Returns: Why browser access from other devices (harness.runtime.remote_access) cannot
#   work here, or "" when it can. While it is not ready it works nowhere (not_ready). In the container the gateway would have to run inside it
#   and its port is not published; the Mac and Windows apps' native processes have no Linux
#   host network for the gateway's `docker run --network host` to share.
def remote_access_unavailable() -> str:
    from harness.runtime import remote_access

    if not remote_access.offered():
        return remote_access.not_ready()
    which = kind()
    if which == "container":
        return ("Haskap runs inside the desktop app's private Linux container. Only the app on "
                "this computer can reach it, so browser access from another device is not "
                "available.")
    if which == "native":
        return ("The Haskap desktop app serves only its own window on this Mac. Browser access "
                "from another device is not available.")
    if which == "native-windows":
        return ("The Haskap desktop app serves only its own window on this PC. Browser access "
                "from another device is not available.")
    return ""


# Returns: The execution computer's name for the page, or "" when it has none worth
#   showing. In the container, the host name is the container's random id, which the
#   person never sees anywhere else; the page then says "the execution computer".
def display_host_name(host_name: str) -> str:
    return "" if kind() == "container" else host_name
