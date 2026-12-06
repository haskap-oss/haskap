# tests/security/test_project_context_scope.py
# Purpose: Checks that the project context modules import no provider or network code, and that a
#   search with every socket connection refused still answers.
# Used by: pytest (scripts/run_tests.py collects it).
# The search runs on the test's own empty tickets folder; ranking is
# tests/context/test_project_retrieval.py's.

from __future__ import annotations

import ast
import json
import socket
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


# The modules that index, retrieve and keep project knowledge import nothing that can reach a
# provider or the network, and a search with every socket connection refused still answers.
def test_context_modules_import_no_provider_or_network_code(tmp_path, monkeypatch):
    from harness.context import project_context as pc

    banned = ("harness.providers", "harness.subscription", "harness.agents", "harness.research",
              "litellm", "anthropic", "openai", "httpx", "requests", "urllib", "http",
              "socket", "aiohttp", "harness.github.client", "harness.github.auth",
              "harness.github.publish", "harness.github.remote", "harness.github.clones")
    files = [p for p in (ROOT / "harness/context").glob("project_*.py")
             if p.name != "project_context_tool.py"]
    assert ROOT / "harness/context/project_knowledge.py" in files
    for f in files:
        for node in ast.walk(ast.parse(f.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
            for n in names:
                assert not n.startswith(banned), f"{f.name} imports {n}"

    def refuse(*a, **k):
        raise AssertionError("project context opened a network connection")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    tickets, runs = tmp_path / "tickets", tmp_path / "runs"
    runs.mkdir()
    out = pc.search(tickets, [("live", runs)], "planner-mine", "csv export")
    assert out == {"error": "project context is off: ungrouped"}
    assert json.dumps(out)
