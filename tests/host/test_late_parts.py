# tests/host/test_late_parts.py
# Purpose: Checks that a run host and LangMem's process load LangGraph without the parts nobody uses (LangSmith's types,
#   the client for a LangGraph server), and that those are there all the same once something asks for them.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
import sys

from harness.paths import harness_root


# Runs ``code`` in a Python of its own. Returns: What it printed.
def _python(code: str) -> str:
    got = subprocess.run([sys.executable, "-c", code], cwd=harness_root(), capture_output=True, text=True, check=False)
    assert got.returncode == 0, got.stderr
    return got.stdout.strip()


READ = "print([m for m in ('langsmith.types.run', 'langgraph_sdk.client') if m in sys.modules])"


def test_a_run_host_loads_langgraph_without_them():
    assert _python("import importlib, sys\nfrom harness.host import forker\n"
                   "for name in forker.MODULES: importlib.import_module(name)\n"
                   f"assert 'langgraph.pregel' in sys.modules\n{READ}") == "[]"


def test_langmem_s_process_loads_without_langsmith_s_types():
    assert _python("import sys\nimport harness.runtime.late_parts\nfrom harness.haskap_agents import langmem_work\n"
                   f"langmem_work._langmem()\n{READ}") == "['langgraph_sdk.client']"


def test_they_are_there_once_asked_for():
    assert _python("""
import sys, threading
import harness.host.graph
import langgraph_sdk, langsmith
seen = []
def ask():
    seen.append(langsmith.types.Run)
each = [threading.Thread(target=ask) for _ in range(8)]
[t.start() for t in each]; [t.join() for t in each]
assert len(seen) == 8 and len(set(seen)) == 1
from langsmith.types.run import Run
from langsmith.types import *
assert seen[0] is Run and Run is langsmith.types.Run
assert "get_client" in dir(langgraph_sdk) and callable(langgraph_sdk.get_client)
from langgraph.pregel.remote import RemoteGraph
for of in (langgraph_sdk, langsmith.types):
    assert not hasattr(of, "no_such_name") and type(of).__name__ == "module"
print("sound")""") == "sound"


# One of them that cannot be read says why each time, as Python's own import does.
def test_one_that_cannot_be_read_says_so(tmp_path):
    (tmp_path / "broken_part").mkdir()
    (tmp_path / "broken_part" / "__init__.py").write_text("import no_such_module_at_all\n", encoding="utf-8")
    assert _python(f"""
import sys
sys.path.insert(0, {str(tmp_path)!r})
from harness.runtime import late_parts
late_parts.PACKAGES = ("broken_part", "not_installed_at_all", "not_installed.part")
late_parts.set_up()
import broken_part
for _ in range(2):
    try:
        broken_part.name
    except ModuleNotFoundError as exc:
        print(exc.name)
assert "not_installed_at_all" not in sys.modules""").split() == ["no_such_module_at_all"] * 2
