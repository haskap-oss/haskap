# tests/custom_entries/test_helper_start.py
# Purpose: Checks that the program a custom entry's runner.py is loaded in (adapters/_shared/injail
#   /custom_runner.py), which every step of one starts twice, loads only what it needs, and that what is
#   read later instead is still there when it is asked for.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import sys

from harness.entries import accounts, adapter_accounts, intercept
from harness.paths import harness_root

# What Python's own HTTP, PyYAML and the installer bring takes longer to load than all the rest.
NOT_NEEDED = {"http.client", "urllib.request", "ssl", "yaml", "tomllib",
              "harness.entries.install", "harness.entries.run", "langchain_core", "pydantic"}
LOADS = """
import json, sys
sys.path[:0] = [{root!r}]
from pathlib import Path
from harness.custom_entries import manifest, registry
from harness.entries import accounts, contract
from harness.machines import vm_guest
manifest.authored(Path({where!r}))
print(json.dumps(sorted(sys.modules)))
"""
MANIFEST = """schema: 1
name: Word count
summary: Counts the words of a file.
outcome: The number of its words.
made_by: Sam
entry_points:
  - id: count
    summary: Counts them.
    argv: [count]
    inputs: [{name: task, kind: task}]
    outputs: [{name: answer, kind: document, glob: answer.md}]
    timeout_s: 60
"""


def test_the_helper_loads_only_what_it_needs(tmp_path):
    (tmp_path / "adapter").mkdir()
    (tmp_path / "adapter" / "manifest.yaml").write_text(MANIFEST, encoding="utf-8")
    code = LOADS.format(root=str(harness_root()), where=str(tmp_path))
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60,
                          check=False)
    assert done.returncode == 0, done.stderr
    assert not NOT_NEEDED & set(json.loads(done.stdout))


def test_the_accounts_are_read_when_they_are_asked_for():
    known, services = adapter_accounts.read()
    assert dict(accounts.ACCOUNTS) == known
    assert dict(intercept.SERVICES) == services
    assert accounts.ACCOUNTS is accounts.ACCOUNTS
    assert intercept.SERVICES is intercept.SERVICES
