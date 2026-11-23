# adapters/ruff_adapter/__init__.py
# Purpose: The adapter for ruff (catalog_upstream/ruff, MIT), a Python linter run as itself
#   from its project's own pinned release build: it checks every Python file of the working
#   copy, read-only, with a rule set fixed by Haskap (the project's own configuration is not
#   read), and writes what it finds as SARIF. It calls no model.
