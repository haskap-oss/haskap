# adapters/_shared/injail/agent_start.py
# Purpose: Starts an agent in its jail on Windows, in the place of the shell that starts it
#   elsewhere (`exec "$@" > "$HASKAP_STREAM"`): closes its own process to the other programs of
#   the jail (confine.protect_process: it holds the run's grant in its environment, for the agent
#   alone, and stays while the agent runs; the agent's own process is closed by the jail's
#   launcher, harness.runtime.windows_private), installs a project's OpenCode plugin packages or
#   pi packages first when it is told to (HASKAP_OC_INSTALL, HASKAP_PI_INSTALL:
#   package_install.py; a pi package that failed ends it, as on Linux), then runs the agent with the
#   arguments it is given, its output kept whole in the file $HASKAP_STREAM names, its status
#   its own. Run as `agent_start.py PROGRAM ARGS...`.
# Used by: adapters/claude_code_adapter/runner.py (streamed: Claude Code and the agents started
#   as it is), adapters/opencode_adapter/runner.py, adapters/pi_adapter/runner.py. Standard
#   library only.

from __future__ import annotations

import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import confine

INSTALL = "HASKAP_OC_INSTALL"
PI_INSTALL = "HASKAP_PI_INSTALL"


# Returns: The agent's status; 65, saying why, when it could not be started as it must be.
def main(argv: list[str]) -> int:
    if not confine.protect_process():
        sys.stderr.write("Haskap could not close the agent's process to its commands; "
                         "nothing was run.\n")
        return 65
    env = dict(os.environ)
    spec = env.pop(INSTALL, "")
    if spec:
        import package_install

        try:
            env.update(package_install.opencode_env(json.loads(spec)))
        except Exception as exc:  # noqa: BLE001 - said, never hidden
            sys.stderr.write(f"Haskap could not install the project's packages ({exc})\n")
            return 65
    pi = env.pop(PI_INSTALL, "")
    if pi:
        import package_install

        try:
            out = package_install.install(json.loads(pi))
        except Exception as exc:  # noqa: BLE001 - said, never hidden
            out = {"failed": {"": str(exc)}}
        if out.get("failed"):
            sys.stderr.write("Haskap could not install the project's packages: "
                             f"{json.dumps(out)}\n")
            return 65
    with open(env["HASKAP_STREAM"], "wb") as out:
        return subprocess.call(argv, stdout=out, env=env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
