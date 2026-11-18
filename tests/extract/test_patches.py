# tests/extract/test_patches.py
# Purpose: Observe-only patch files: parsed and applied strictly (no fuzz), and refused when
#   they could change what the program does (a removed line, a statement other than a
#   recorder call, a recorder argument with a side effect, an added else: that would take in
#   an upstream line). mini-swe-agent's own patches pass and apply to its pinned source.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.extract import patches as p
from harness.paths import harness_root

SRC = "x = 1\nif x:\n    y = 2\nprint(y)\n"


def _diff(*body: str, header: str = "@@ -1,4 +1,5 @@") -> str:
    return "--- a/m.py\n+++ b/m.py\n" + header + "\n" + "\n".join(body) + "\n"


def test_a_patch_applies_exactly_and_only_adds():
    fp = p.parse(_diff(" x = 1", " if x:", "+    _hx.arm(\"s\", \"taken\")", "     y = 2",
                       " print(y)"))[0]
    assert fp.path == "m.py"
    assert p.apply(SRC, fp) == "x = 1\nif x:\n    _hx.arm(\"s\", \"taken\")\n    y = 2\nprint(y)\n"
    assert p.observe_only_problems(fp) == []


def test_a_context_line_that_differs_is_refused_without_fuzz():
    fp = p.parse(_diff(" x = 1", " if x:", "+    _hx.arm(\"s\", \"a\")", "     y = 3",
                       " print(y)"))[0]
    with pytest.raises(p.PatchError, match="expected"):
        p.apply(SRC, fp)


def test_a_hunk_whose_counts_disagree_is_refused():
    with pytest.raises(p.PatchError, match="counts"):
        p.parse(_diff(" x = 1", "+_hx.arm('a', 'b')", header="@@ -1,4 +1,9 @@"))


def test_creating_a_file_is_refused():
    with pytest.raises(p.PatchError, match="create or delete"):
        p.parse("--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+x = 1\n")


@pytest.mark.parametrize("line,why", [
    ("-x = 1", "removes or changes"),
    ("+y = 3", "not a recorder call"),
    ("+print('hi')", "not a recorder call"),
    ("+_hx.arm('s', self.reset())", "may not only read"),
    ("+_hx.arm('s', (n := 1))", "assigns"),
    ("+_hx.arm('s', [i for i in x])", "ListComp"),
    ("+_hx.arm('s', lambda: 1)", "assigns or defers"),
    ("+import os", "not a recorder call"),
])
def test_lines_that_could_change_behaviour_are_refused(line, why):
    fp = p.FilePatch(path="m.py", hunks=[p.Hunk(1, 1, 1, 1, [" x = 1", line])])
    problems = p.observe_only_problems(fp)
    assert problems and why in problems[0], problems


def test_reading_arguments_are_allowed():
    for line in ("+import hx_observe as _hx", "+# a comment", "+",
                 "+_hx.arm('s', 'a' if 0 < self.n <= len(xs) else 'b', type(e).__name__)",
                 "+_hx.prompt('system', self.messages[0].get('content'))",
                 "+_hx.offered([TOOL], self.config.kwargs | kwargs, self.config.name)"):
        fp = p.FilePatch(path="m.py", hunks=[p.Hunk(1, 1, 1, 1, [" x = 1", line])])
        assert p.observe_only_problems(fp) == [], line


def test_an_added_else_may_hold_only_recorder_calls():
    ok = p.FilePatch(path="m.py", hunks=[p.Hunk(1, 3, 1, 5, [
        " if x:", "     y = 2", "+else:", "+    _hx.arm('s', 'no')", " print(y)"])])
    assert p.observe_only_problems(ok) == []
    takes_in = p.FilePatch(path="m.py", hunks=[p.Hunk(1, 3, 1, 4, [
        " if x:", "+else:", "     y = 2", " print(y)"])])
    assert "would take in an upstream line" in " ".join(p.observe_only_problems(takes_in))
    empty = p.FilePatch(path="m.py", hunks=[p.Hunk(1, 2, 1, 3, [
        " if x:", "     y = 2", "+else:"])])
    assert "no recorder call" in " ".join(p.observe_only_problems(empty))


def test_mini_swe_agent_patches_are_observe_only_and_apply_to_its_pin():
    root = harness_root()
    loaded = p.load_folder(root / "adapters" / "mini_swe_agent_adapter" / "extraction" / "patches")
    assert len(loaded) == 5
    for _path, fps in loaded:
        for fp in fps:
            assert p.observe_only_problems(fp) == []
            upstream = (root / "catalog_upstream" / "mini-swe-agent" / fp.path).read_text(encoding="utf-8")
            patched = p.apply(upstream, fp)
            assert patched != upstream
            # Removing the added lines gives upstream back, byte for byte.
            added = {line[1:] for h in fp.hunks for line in h.lines if line[0] == "+"}
            kept = [line for line in patched.splitlines(keepends=True)
                    if line.rstrip("\n") not in added]
            assert "".join(kept) == upstream
