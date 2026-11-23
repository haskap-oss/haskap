# adapters/shellcheck_adapter/__init__.py
# Purpose: The adapter for ShellCheck (catalog_upstream/shellcheck, GPL-3.0-or-later), a
#   shell script linter run as itself from its project's own pinned release build,
#   unmodified: it checks every shell script of the working copy, read-only, and its findings
#   are written as SARIF by the adapter. It calls no model.
