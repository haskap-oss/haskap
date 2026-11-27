# adapters/_shared/injail/project_site/sitecustomize.py
# Purpose: Inside an entry's jail, makes the person's project's own dependencies importable
#   (adapters/_shared/project_deps.py installed them into the folder HASKAP_PROJECT_DEPS names):
#   that folder is added at the end of sys.path, after the entry's own packages, so where both
#   have a package the entry's own pinned one is used. Python imports this file at start-up
#   because its folder is on PYTHONPATH, so every Python the entry starts (a test run of the
#   project) finds them too.
# Used by: Python's site module, at start-up, in the jail of an entry given them.

import os
import site

_deps = os.environ.get("HASKAP_PROJECT_DEPS", "")
if _deps and os.path.isdir(_deps):
    site.addsitedir(_deps)
