# harness/runtime/confine_start.py
# Purpose: Starts confine.py's program from Python's own compiled copy of it, which a file run as a program never has:
#   compiling it and confine_net.py anew was more than half of the time of every confined command's start.
# Used by: every argv that harness.runtime.confine.command builds on Linux, harness.runtime.confine_check (_probe_one).
# It decides nothing: the same flags, checks and exit codes are confine.main's. Loaded by its file's path, as confine.py
# loads confine_net.py, so nothing on an import path the environment controls runs. Standard library only (-I -S).

import importlib.util
import os.path
import sys

if __name__ == "__main__":
    spec = importlib.util.spec_from_file_location(
        "_haskap_confine", os.path.join(os.path.dirname(os.path.realpath(__file__)), "confine.py"))
    confine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(confine)
    raise SystemExit(confine.main(sys.argv[1:]))
