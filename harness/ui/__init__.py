# harness/ui/__init__.py
# Purpose: Package of the localhost web UI: the HTTP server and the views it builds from records.
# Used by: every importer of one of its modules.
#
# A localhost view of what the pipeline already writes down. The package adds no
# instrumentation: every number it shows is read back from a run's artifacts
# (docs/reference/artifacts.md says what each one is). A fact the files do not hold is not shown.
#
# No module here writes a file itself: tests/ui/test_ui.py checks the package's ASTs
# for write-mode open() and the Path/shutil/os write calls. The writes the server
# causes on a person's request (conversations and tickets, the GitHub token and
# clones, provider keys, remote access, machines) are made by the modules that own them; the
# same test file lists them. Host runs are started as child processes.
