# tests/security/test_tool_paths.py
# Purpose: Checks that a path inside the agent's working copy is taken given relative to it or
#   absolute, and every path that leaves it is refused (harness.runtime.tool_paths.in_copy).
# Used by: pytest (scripts/run_tests.py collects it).
#
# A runtime can tell the model its working copy's absolute path, so the model names files by
# it. Haskap's workspace takes such a path as the relative one (in_copy). A path outside the
# copy, through "..", or through a link that leads out is refused.

from __future__ import annotations

from pathlib import Path

from harness.runtime.tool_paths import in_copy

TESTS = "def test_ok():\n    assert True\n\n\ndef test_bad():\n    assert False\n"


# Returns: (working copy, a file outside it) in tmp_path: the copy holds tests/test_calc.py,
#   src/app.py, a link out (out -> tmp_path/outside) and a link in (alias -> src); the copy is
#   also reachable through tmp_path/via (a link to it).
def _copy(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "ws"
    (ws / "tests").mkdir(parents=True)
    (ws / "src").mkdir()
    (ws / "tests" / "test_calc.py").write_text(TESTS, encoding="utf-8")
    (ws / "src" / "app.py").write_text("def compute():\n    return 3\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "test_secret.py").write_text("SECRET = 'hunter2'\ndef test_x():\n    pass\n", encoding="utf-8")
    (ws / "out").symlink_to(outside)
    (ws / "alias").symlink_to(ws / "src")
    (tmp_path / "via").symlink_to(ws)
    return ws, outside


# The paths that leave the copy, each in the forms a model can give them.
def _escapes(ws: Path, outside: Path) -> list[str]:
    return [str(outside / "test_secret.py"), "../outside/test_secret.py",
            f"{ws}/../outside/test_secret.py", "tests/../../outside/test_secret.py",
            "out/test_secret.py", f"{ws}/out/test_secret.py", "out", "/etc/passwd"]


# One rule: relative and absolute paths inside the copy (also through the copy's own name as a
# link, and through a link that stays inside) give the same relative path; every escape is
# refused with a sentence that says what is accepted.
def test_in_copy_accepts_inside_and_refuses_every_escape(tmp_path):
    ws, outside = _copy(tmp_path)
    for raw in ("tests/test_calc.py", f"{ws}/tests/test_calc.py", f"{tmp_path}/via/tests/test_calc.py",
                "./tests//test_calc.py", f"{ws}/src/../tests/test_calc.py"):
        assert in_copy(ws, raw) == "tests/test_calc.py", raw
    assert in_copy(ws, f"{ws}/alias/app.py") == "alias/app.py"
    assert in_copy(ws, str(ws)) == "" and in_copy(ws, f"{ws}/") == "" and in_copy(ws, "") == ""
    for raw in _escapes(ws, outside) + [f"{ws}-other/x.py", "tests/\0x"]:
        got = in_copy(ws, raw)
        assert got.startswith("!") and "outside your working copy" in got, raw
        assert "e.g. tests/test_x.py" in got and f"absolute under {ws}" in got, got


