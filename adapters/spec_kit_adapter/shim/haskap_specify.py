# adapters/spec_kit_adapter/shim/haskap_specify.py
# Purpose: Runs spec-kit's specify command inside its jail exactly as its console script
#   does (specify_cli:main, its pyproject's [project.scripts] entry) with the arguments it
#   is given. The console script itself cannot be started: its first line names the Python
#   of the folder the environment was built in before it was moved into place.
# Used by: adapters/spec_kit_adapter/runner.py (the launch it prepares), on the entry's own
#   venv/bin/python.
#
#   venv/bin/python -I haskap_specify.py init --here ...

import sys

from specify_cli import main

if __name__ == "__main__":
    sys.argv[0] = "specify"
    sys.exit(main())
