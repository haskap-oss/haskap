#!/usr/bin/env python3
# adapters/devops_skills_adapter/shim/run_plugin_eval.py
# Purpose: The `plugin-eval` command: its plugin-eval plugin's own CLI, unmodified, from the
#   read-only source on the pack's pinned Python environment. Its judge and its simulated runs
#   (claude-agent-sdk) start `claude` on the run's PATH: the pinned Claude Code under Haskap's
#   controls, on the run's grant (pack.clients).
# Used by: the devops-skills pack (manifest pack.adapter_tools), shim/uv.py,
#   tests/entries/test_devops_skills_pack.py.

import os
import sys

# The pack's installation and its plugin's source (manifest pack.env).
INSTALL = os.environ.get("DEVOPS_SKILLS_INSTALL", "")
SOURCE = os.environ.get("DEVOPS_SKILLS_PLUGIN_EVAL", "")


# Runs plugin-eval with arguments ``argv``.
# Returns: Its exit code.
def main(argv: list[str]) -> int:
    if not INSTALL or not SOURCE:
        sys.stderr.write("plugin-eval: its installation is not given to this run\n")
        return 127
    # (Its CLI reads PYTHONPATH nowhere else: both are the pack's own pinned, read-only files.)
    sys.path[:0] = [SOURCE, os.path.join(INSTALL, "claude-agent-sdk", "src")]
    sys.dont_write_bytecode = True
    from plugin_eval.cli import app

    sys.argv = ["plugin-eval", *argv]
    app()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
