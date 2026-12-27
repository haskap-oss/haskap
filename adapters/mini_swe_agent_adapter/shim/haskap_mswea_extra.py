# adapters/mini_swe_agent_adapter/shim/haskap_mswea_extra.py
# Purpose: Runs mini-swe-agent's own mini-extra command (minisweagent.run.utilities.mini_extra)
#   with its arguments, its "docker" environment name resolving to Haskap's checked docker
#   environment (haskap_mswea_env.CheckedDockerEnvironment: its own docker environment, each
#   command asked about first), so its benchmarks (swebench, swebench-single) start their
#   instances' containers on Haskap's container daemon as they would on Docker, and every
#   command they run there is checked; its "swerex_modal" name (its swebench_modal configuration)
#   to the checked one in the person's Modal account (haskap_mswea_modal), whose sandboxes are
#   ended when it is done. Importing haskap_mswea_env installs Haskap's grant guard in this
#   process first.
# Used by: adapters/mini_swe_agent_adapter/runner.py (python -m haskap_mswea_extra ARGS...).

import sys

import haskap_mswea_env  # noqa: F401  (the grant guard and the checked environments)
from minisweagent import environments

environments._ENVIRONMENT_MAPPING.update(
    docker="haskap_mswea_env.CheckedDockerEnvironment",
    swerex_modal="haskap_mswea_modal.CheckedModalEnvironment")


def main() -> int:
    from minisweagent.run.utilities.mini_extra import main as mini_extra

    sys.argv = ["mini-extra", *sys.argv[1:]]
    try:
        mini_extra()
    finally:
        if "haskap_mswea_modal" in sys.modules:
            sys.modules["haskap_mswea_modal"].finish()
    return 0


if __name__ == "__main__":
    sys.exit(main())
