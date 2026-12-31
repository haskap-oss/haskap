# harness/runtime/run_python.py
# Purpose: What a project declares for Python (its requirements files and pyproject.toml), read as
#   data, and the pinned uv that installs it.
# Used by: adapters._shared.project_deps.
# Nothing in the project is run here: its manifests are read as text.

from __future__ import annotations

import re
from pathlib import Path

from harness.runtime import anchored

# What a tree declares, in the order uv is given them.
REQUIREMENT_FILES = ("requirements.txt", "requirements-dev.txt", "requirements-test.txt",
                     "requirements_test.txt", "test-requirements.txt")
_TEST_EXTRAS = ("test", "tests", "testing", "dev")


# The pinned uv (toolchains.uv), or None when it is not installed.
def _uv() -> Path | None:
    from harness.runtime import toolchains

    return toolchains.uv()


# What a tree declares, read as data (nothing in the tree is run): its requirements
# files (REQUIREMENT_FILES) and pyproject.toml's [project] dependencies with the test
# extras it has (test, tests, testing, dev). Files that are links are ignored.
# Returns: (manifests, uv arguments ("-r <file>", "--extra <name>"), the requested
#   package names sorted, at most 200). An unparsable pyproject.toml counts as having
#   none.
def declared(tree: Path) -> tuple[list[str], list[str], list[str]]:
    tree = Path(tree)
    manifests: list[str] = []
    args: list[str] = []
    names: list[str] = []
    for name in REQUIREMENT_FILES:
        p = tree / name
        if p.is_file() and not p.is_symlink():
            manifests.append(name)
            args += ["-r", name]
            names += _requirement_names(_text(tree, name, 200_000))
    py = tree / "pyproject.toml"
    if py.is_file() and not py.is_symlink():
        import tomllib

        try:
            project = (tomllib.loads(_text(tree, "pyproject.toml", 500_000))
                       .get("project") or {})
        except (ValueError, OSError):
            project = {}
        deps = project.get("dependencies") if isinstance(project, dict) else None
        extras = project.get("optional-dependencies") if isinstance(project, dict) else None
        wanted = [e for e in _TEST_EXTRAS if isinstance(extras, dict) and e in extras]
        if (isinstance(deps, list) and deps) or wanted:
            manifests.append("pyproject.toml")
            args += ["-r", "pyproject.toml", *[a for e in wanted for a in ("--extra", e)]]
            for d in [*(deps or []), *[x for e in wanted for x in (extras.get(e) or [])]]:
                m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", str(d))
                if m:
                    names.append(m.group(1))
    return manifests, args, sorted(set(names))[:200]


# The first ``most`` characters of file ``name`` of the tree: "" for a link, or one that cannot be read.
def _text(tree: Path, name: str, most: int) -> str:
    try:
        data = anchored.read_bytes(tree.resolve(), name) or b""
    except OSError:
        return ""
    return data.decode("utf-8", "replace")[:most]


# The package names a requirements file's ``text`` lists; comments, option lines (starting with
# "-") and unmatched lines are skipped.
def _requirement_names(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", line)
        if m:
            out.append(m.group(1))
    return out


