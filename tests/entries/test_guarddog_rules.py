# tests/entries/test_guarddog_rules.py
# Purpose: GuardDog's agent mode (its rule-writing skill): the skill and what it reads are in the
#   run's own copy of GuardDog, its `uv run` commands are GuardDog's pinned environment and
#   nothing else, and a new rule written there is tested and found by a scan, while the pinned
#   source and installation stay as they were.
# Used by: pytest. The jailed test is skipped where GuardDog, Codex or the sandbox is missing.

from __future__ import annotations

import subprocess
import sys

import pytest

from harness.entries import manifest, packs, registry
from tests.support import pack_run

ID = "guarddog"
RULES = "guarddog/analyzer/sourcecode"
TESTS = "tests/analyzer/sourcecode"
RULE = """rule threat_runtime_haskap_marker
{
    meta:
        author = "A test"
        description = "Finds the marker of this test"
        identifies = "threat.runtime.haskap.marker"
        severity = "high"
        mitre_tactics = "execution"
        specificity = "high"
        sophistication = "low"

        max_hits = 1
        path_include = "*.py"
    strings:
        $a = "haskap_marker_call("
    condition:
        any of them
}
"""


def test_its_skill_and_what_it_reads_are_in_the_runs_copy():
    e = registry.get(ID)
    m = e.manifest
    assert [s.name for s in m.pack.skills] == ["writing-guarddog-rules"]
    assert packs.problems(e) == []
    for path in ("WRITING_RULES.md", RULES, TESTS, ".claude/skills/writing-guarddog-rules"):
        assert (e.source_dir / path).exists(), path
    point = next(p for p in m.entry_points if p.id == "rules")
    assert manifest.on_host(m, point) and not manifest.on_host(m, m.entry_points[0])
    # Its own scan calls no model and writes nothing in the working copy, as before.
    assert not manifest.calls_model(m, m.entry_points[0])
    assert manifest.workspace_of(m, m.entry_points[0]) == "ro"


@pytest.mark.parametrize("args", [["sync"], ["run", "make"], ["pip", "install", "x"], []])
def test_its_uv_runs_only_guarddogs_own_programs(args):
    shim = registry.get(ID).adapter_dir / "shim/uv.py"
    got = subprocess.run([sys.executable, "-B", str(shim), *args], check=False,
                         capture_output=True, text=True)
    assert got.returncode == 2 and "only `uv run" in got.stderr


@pytest.mark.skipif(not pack_run.ready(ID), reason="GuardDog, Codex or bubblewrap is missing")
def test_jailed_a_new_rule_is_tested_and_found_by_a_scan(tmp_path, monkeypatch):
    e = registry.get(ID)
    before = sorted(p.name for p in (e.source_dir / RULES).iterdir())
    name = "threat-runtime-haskap-marker"
    # The run's copy, whose path only the brief gives: found by its folder's name.
    here = 'cd "$(find / -type d -name guarddog -path "*scratch*" -prune 2>/dev/null | head -1)"'
    said, _ws, outcome, checker = pack_run.commands(
        tmp_path, monkeypatch, ID, "rules",
        [f"{here} && pwd && ls WRITING_RULES.md",
         f"{here} && uv run pytest {TESTS} -q -k threat-runtime-obfuscation-api 2>&1 | tail -3",
         (f"{here} && cp $OLDPWD/new.yar {RULES}/{name}.yar && cp $OLDPWD/bad/x.py {TESTS}/{name}.py"
          f" && uv run pytest {TESTS} -q -k {name} 2>&1 | tail -3"),
         f"{here} && uv run guarddog pypi scan $OLDPWD/bad --rules {name} 2>&1 | tail -20",
         "uv pip install requests"],
        files={"new.yar": RULE, "bad/x.py": "import x\nx.haskap_marker_call(1)\n",
               "bad/setup.py": "from setuptools import setup\nsetup(name='bad')\n"})
    assert "WRITING_RULES.md" in said[0], (outcome, said)
    assert "passed" in said[1] and "failed" not in said[1], said[1]
    assert "passed" in said[2] and "failed" not in said[2], said[2]
    assert name.replace("-", ".") in said[3] and "haskap_marker_call" in said[3], said[3]
    assert "only `uv run" in said[4], said[4]
    assert any("uv run pytest" in c for c in checker.asked)
    # What it changed is its own copy: the pinned source is as it was.
    assert sorted(p.name for p in (e.source_dir / RULES).iterdir()) == before
