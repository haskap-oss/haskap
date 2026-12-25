# tests/review_gate/test_gate_is_deterministic.py
# Purpose: Checks that the deterministic modules (the ones listed in DETERMINISTIC) import no
#   model SDK, LLM client or network library directly, and pull in no model SDK through their
#   own imports.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The direct check reads each module's import statements from its AST; the transitive
# check imports every module in turn in one fresh interpreter.

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "harness"

# The deterministic modules, with the reason each is held to the rule. Kept short and
# explicit: an entry here is a claim that this module is decided by code, never by a model.
DETERMINISTIC = {
    "record/run_dirs.py": "a run's folders are read from disk and must not call a model",
    "ui/troubleshooting.py": "a conversation's report reads its record and must not call a model",
    **{f"checks/{m}.py": "a check decided by code"
       for m in ("gate", "efficacy", "beside", "exit_codes", "failed_tests", "runner_end", "requirement_changes",
                 "test_changes", "deps", "secrets", "dependency_status")},
    "checks/candidate.py": "the candidate checks: decided by code",
    "documents/attachments.py": "what is attached is decided by code",
}

DETERMINISTIC_MODULES = tuple(DETERMINISTIC)


FORBIDDEN_ROOTS = {
    "openhands", "litellm", "anthropic", "openai", "httpx", "requests",
    "aiohttp", "urllib", "urllib3", "socket", "http",
}


# Returns the top-level package names imported by absolute `import`/`from` statements
# in `tree` (relative imports are skipped).
def _imported_roots(tree: ast.AST) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


# Checks that no deterministic module imports a package in FORBIDDEN_ROOTS.
def test_deterministic_modules_import_no_model_or_network_libraries():
    offending = {}
    for module in DETERMINISTIC_MODULES:
        tree = ast.parse((ROOT / module).read_text(encoding="utf-8"))
        if bad := _imported_roots(tree) & FORBIDDEN_ROOTS:
            offending[f"harness/{module}"] = sorted(bad)
    assert not offending, f"must contain zero model calls, but import: {offending}"


# One interpreter imports every module in turn and names, for each, the model
# libraries its import brought in: the first module to drag one in is named.
_TRANSITIVE = """
import importlib, json, sys
bad = lambda: {m for m in sys.modules if m.split('.')[0] in
               {'openhands', 'litellm', 'anthropic', 'openai'}}
found = {}
for name in sys.argv[1:]:
    before = bad()
    importlib.import_module('harness.' + name)
    if new := bad() - before:
        found[name] = sorted(new)
print(json.dumps(found))
"""


# Checks, in one subprocess that imports each deterministic module in turn, that no
# import brings in openhands, litellm, anthropic or openai through a helper module.
def test_deterministic_modules_transitively_avoid_the_sdk():
    import json
    import subprocess
    import sys

    modules = [m.replace("/", ".").removesuffix(".py") for m in DETERMINISTIC_MODULES]
    out = subprocess.run([sys.executable, "-c", _TRANSITIVE, *modules],
                         capture_output=True, text=True, check=True)
    pulled = json.loads(out.stdout)
    assert not pulled, f"importing these pulled in model libraries: {pulled}"


# Checks that every DETERMINISTIC entry still exists, so a stale entry
# cannot silently drop a module from the rule.
def test_every_module_named_elsewhere_exists():
    for rel in DETERMINISTIC:
        assert (ROOT / rel).exists(), f"{rel} is named deterministic but is gone"


