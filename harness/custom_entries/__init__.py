# harness/custom_entries/__init__.py
# Purpose: Custom entries: a person's own tools, each with a native adapter, usable as a step of a
#   plan like a catalog entry, and kept strictly apart from the built-in catalog.
# Used by: harness.entries.registry (an id that starts with "custom-"), harness.ui
#   .custom_entries_routes, harness.haskap_agents (the catalog tools), harness.host.graph (the
#   checks of a run that makes one), harness.crews (sharing).
#
# Where things are:
#   folder.py    the visible folder of each entry (README.md, tool/, adapter/, tests/), its hash
#                and its limits
#   manifest.py  the short manifest an entry may have, and the full one Haskap completes from it
#   store.py     Haskap's own records (approval, checks, origin, versions), in its private data
#   registry.py  the approved entries, found by their id
#   confined.py  its runner.py called in a sandboxed helper, and its answer checked
#   checking.py  the checks an entry passes before it is used
#   making.py    the offer after a run, and the run that makes one
#   archive.py   an entry as one file: packed, and unpacked defensively
#   sharing.py   sending one to a crew and receiving one
# The rule every module here keeps: nothing in an entry's folder is ever imported or run by
# Haskap's own process, and what runs is Haskap's own copy of the version the person approved.
