# adapters/trivy_adapter/shim/haskap_trivy_plugin.py
# Purpose: Runs inside Trivy's jail (with the system's python3, standard library only) when the task
#   names a Trivy plugin: runs the COMMAND given, printing what it prints and keeping it as a file of
#   the run's outputs, since a plugin's result is what it prints. A scan gives its report to a plugin
#   only by the name it is installed under, so with --install the plugin (its name in Trivy's index,
#   or its address) is installed first, unless it is, and "{plugin}" in COMMAND is that name.
# Used by: adapters/trivy_adapter/runner.py (_plugin): python3 -I haskap_trivy_plugin.py FILE
#   [--install TRIVY PLUGIN] -- COMMAND ...
# Exit code: the command's own (or the installation's, when it failed).

from __future__ import annotations

import re
import subprocess
import sys

# How Trivy says the name of the plugin it installed, or had (pkg/plugin/manager.go).
INSTALLED = re.compile(r'installed\s+name="?([^"\s]+)')


# Installs ``plugin`` with Trivy's program ``trivy``, unless it is.
# Returns: (its exit code, the name the plugin is installed under, "" when Trivy does not say).
def install(trivy: str, plugin: str) -> tuple[int, str]:
    got = subprocess.run([trivy, "plugin", "install", "--", plugin], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", check=False)
    print(got.stdout + got.stderr, file=sys.stderr, flush=True)
    named = INSTALLED.findall(got.stdout + got.stderr)
    return got.returncode, named[-1] if named else ""


def main(argv: list[str]) -> int:
    print("Haskap: Trivy gets the plugin ready and runs it", flush=True)
    opts, command = argv[1:argv.index("--")], argv[argv.index("--") + 1:]
    if opts:
        code, name = install(*opts[1:3])
        if code or not name:
            return code or 1
        command = [a.replace("{plugin}", name) for a in command]
    with open(argv[0], "wb") as kept:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE)
        while data := proc.stdout.read1(65536):
            kept.write(data)
            kept.flush()
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        code = proc.wait()
    if not code:
        print("\nHaskap: The plugin's result is written", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
