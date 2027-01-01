# adapters/shinka_evolve_adapter/kept_by_project.py
# Purpose: ShinkaEvolve's runs of a project (each one's programs, scores and database), kept under the project's name
#   (adapters/_shared/project_home.py): RUNS, a folder for each task folder of the project, a folder in it for each run,
#   which its viewer shows and a later run goes on from ("resume:"). A run is given its own alone. The programs a model
#   wrote could write in it, and ShinkaEvolve loads one file there as Python objects, in the process that has the run's
#   model grant: how well each model did. shim/haskap_shinka_run.py looks at that file first (plain_numbers).
# Used by: harness.entries.pack_kept, adapters/shinka_evolve_adapter/runner.py, tests/entries/test_kept_by_name.py.

from __future__ import annotations

ENTRY, RUNS = "shinka-evolve", "evolutions"
BY_PROJECT = (RUNS,)
