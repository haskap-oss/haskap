# harness/checks/__init__.py
# Purpose: Haskap's general checks of a result, the same for every catalog entry: a review
#   by a model of another family (review), the quote check for reports (quotes), a catalog
#   entry's findings read as a check (findings) and re-measuring a measured result with the
#   person's own evaluator (remeasure). Code changes keep their own checks
#   (harness.host.checks).
# Used by: harness.host.graph (the check node and an entry run as a check),
#   tests/host/test_general_checks.py, tests/host/test_result_checks.py.
