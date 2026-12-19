# harness/runtime/socket_path.py
# Purpose: How long a Unix socket's path may be on this computer, and the plain refusal when the
#   path a service would listen at is longer: Linux keeps 108 bytes for it (107 and the final
#   NUL), macOS 104 (103), and a run's private folder on a Mac (under /var/folders/...) is deep,
#   so a service's socket there could be too long where the same run fits on Linux. And the
#   short folder Haskap's sockets are made in (SHORT_DIR).
# Used by: harness.runtime.proxy_socket (the model proxy relay), harness.entries.risk_service,
#   meter_service, ask_person, rendered_skills, agent_jails and signin_hold, and
#   harness.subscription.zai_gate (the hosts gate a run's way out is: harness.entries.way_out)
#   (each checks before it binds on macOS); for SHORT_DIR also harness.entries.run, intercept and
#   rehost_tools, harness.host.cli, harness.extract, harness.haskap_agents.tools,
#   harness.runtime.switchgate and windows_jail, and harness.subscription.kimi_server; tests/entries/test_entry_services_macos.py.

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# The longest Unix socket path each system accepts (sun_path, minus its final NUL).
LINUX_MAX, DARWIN_MAX = 107, 103
# Where a socket's own folder is made: /tmp, which is short, and never TMPDIR (a test root's or a
#   person's, any depth); on Windows, which has no /tmp, this user's local application data, which
#   only they may read.
SHORT_DIR = (os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) if sys.platform == "win32" \
    else "/tmp"


# Returns: The longest Unix socket path this computer accepts.
def max_path() -> int:
    return DARWIN_MAX if sys.platform == "darwin" else LINUX_MAX


# Refuses, on macOS only, a socket path longer than macOS takes, saying so in words (bind's own
#   error says only "AF_UNIX path too long"); elsewhere it does nothing, so a Linux service binds
#   exactly as before.
# Errors: ValueError naming the path, its length and the limit.
def check_mac(path: Path | str) -> None:
    if sys.platform != "darwin":
        return
    n = len(os.fsencode(str(path)))
    if n > DARWIN_MAX:
        raise ValueError(f"the socket {path} would be {n} bytes long, and macOS takes at most "
                         f"{DARWIN_MAX} for a Unix socket's path: the run's private folder is "
                         "too deep (start it in a shorter folder, such as one made under /tmp)")


# Refuses (check_mac), before anything is made, the socket ``name`` a service would bind in a
#   new folder made by tempfile.mkdtemp(prefix=``prefix``, dir=``parent``) (eight random
#   characters after the prefix; the system's temporary folder when ``parent`` is None).
# Errors: ValueError as check_mac.
def check_mac_in(parent: Path | str | None, prefix: str, name: str) -> None:
    if sys.platform != "darwin":
        return
    check_mac(Path(parent if parent is not None else tempfile.gettempdir())
              / (prefix + "x" * 8) / name)
