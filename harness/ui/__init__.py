# harness/ui/__init__.py
# Purpose: Package of the localhost web UI: the HTTP server and the read-only views it builds from run records.
# Used by: harness.cli, harness.agents.chain, harness.record.claims, harness.record.truthful,
#   harness.subscription.continuation, and 26 other modules (as ``from harness.ui import <module>``).
#
# A localhost view of what the pipeline already writes down. The package adds no
# instrumentation: every number it shows is read back from a run's artifacts
# (docs/reference/artifacts.md says what each one is). A fact the files do not hold is not shown.
#
# No module here writes a file itself: tests/ui/test_ui.py checks the package's ASTs
# for write-mode open() and the Path/shutil/os write calls. The writes the server
# causes on a person's request (conversations and tickets, the GitHub token and
# clones, provider keys, remote access, execution hosts, saved teams, checkpoint
# decisions, a loop's pause request) are made by the modules that own them; the same
# test file lists them. Runs, resumes and publishing are started as child processes.
# Blind review depends on the UI never showing a partial verdict:
# harness.review.blind.VerdictCollector refuses reads until every reviewer has returned.
