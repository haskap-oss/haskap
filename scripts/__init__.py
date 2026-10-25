# scripts/__init__.py
# Purpose: Makes scripts/ a package, so one script can import another as ``scripts.<name>``.
# Used by: every ``scripts.<name>`` import: scripts.negative_control's run, mutation and report,
#   scripts.plan_probe (scripts.plan_check), and the tests that import a script.
