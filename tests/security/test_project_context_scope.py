# tests/security/test_project_context_scope.py
# Purpose: Checks that the project context modules import no provider or network code.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


# The modules that index, retrieve and keep project knowledge import nothing that can reach a
# provider or the network.
def test_context_modules_import_no_provider_or_network_code():
    banned = ("harness.providers", "harness.subscription",
              "litellm", "anthropic", "openai", "httpx", "requests", "urllib", "http",
              "socket", "aiohttp", "harness.github.client", "harness.github.auth",
              "harness.github.remote", "harness.github.clones")
    files = list((ROOT / "harness/context").glob("project_*.py"))
    assert ROOT / "harness/context/project_knowledge.py" in files
    for f in files:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
            for n in names:
                assert not n.startswith(banned), f"{f.name} imports {n}"
