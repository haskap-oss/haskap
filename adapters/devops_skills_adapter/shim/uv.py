#!/usr/bin/env python3
# adapters/devops_skills_adapter/shim/uv.py
# Purpose: The `uv` its plugin-eval plugin's commands run (`uv run plugin-eval certify|compare|eval|
#   score ...`, from the plugin's folder): that CLI on the pack's pinned environment
#   (run_plugin_eval.py beside it), in place of the one uv would build in the read-only source. It runs
#   nothing else, and says so.
# Used by: the devops-skills pack (manifest pack.adapter_tools),
#   tests/entries/test_devops_skills_pack.py.

import os
import sys

# uv's options for which environment to run in, which the pinned one stands in for: {name: whether
# a value follows}.
UV_OPTIONS = {"--extra": True, "--project": True, "--directory": True, "--python": True,
              "-p": True, "--all-extras": False, "--frozen": False, "--locked": False,
              "--no-sync": False, "--offline": False, "-q": False, "--quiet": False}


# Returns: The arguments of plugin-eval in a `uv` line ``argv``, or None when it runs another.
def of_uv(argv: list[str]) -> list[str] | None:
    rest = list(argv)
    ran = False
    while rest:
        a = rest.pop(0)
        if a == "run" and not ran:
            ran = True
        elif a.split("=", 1)[0] in UV_OPTIONS:
            if UV_OPTIONS[a.split("=", 1)[0]] and "=" not in a and rest:
                rest.pop(0)
        elif ran and a == "plugin-eval":
            return rest
        else:
            return None
    return None


def main() -> int:
    got = of_uv(sys.argv[1:])
    if got is None:
        sys.stderr.write("uv: here it runs only `uv run plugin-eval ...`; uv itself is not part of "
                         "this run\n")
        return 127
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    import run_plugin_eval

    return run_plugin_eval.main(got)


if __name__ == "__main__":
    sys.exit(main())
