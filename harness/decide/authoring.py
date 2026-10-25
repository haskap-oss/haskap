# harness/decide/authoring.py
# Purpose: Checks a candidate's changed Python files against the authoring policy's path header and "Used by:" line, as advice.
# Used by: harness.agents.sdk_stages.
# The policy (harness.agents.prompts.AUTHORING_POLICY) asks agents that write code to start a
# new or substantially changed Python file with a `#` header naming its path, purpose and
# importers ("Used by:"). Two parts are checked by code on the candidate's committed tree:
# header (an added file starts, after a shebang and encoding line, with its
# repository-relative path; a changed file whose header names another path is reported) and
# importers (each .py file a "Used by:" line names exists and imports the file, and a changed
# file that imports a repository file whose header lists importers is listed there).
# Advice, never a block, recorded as `authoring_check`: the policy yields to the user's and
# the project's conventions, importers can be dynamic or outside the repository, and a
# candidate that does what the task asks must not fail on a comment. Standard library only.

from __future__ import annotations

import ast
import re
from pathlib import Path

PATH_LINE = re.compile(r"^#\s*(\S+\.py)\s*$")
USED_BY = re.compile(r"^#\s*Used by:\s*(.*)$", re.IGNORECASE)
_PY = re.compile(r"[\w./-]+\.py\b")


# Returns: The `#` comment lines at the top of a Python file after a shebang and an encoding
#   line, up to the first non-comment line (leading blank lines are skipped).
def header(text: str) -> list[str]:
    out: list[str] = []
    for i, line in enumerate(text.splitlines()):
        s = line.strip()
        if i == 0 and s.startswith("#!"):
            continue
        if i <= 1 and re.match(r"^#.*coding[:=]", s):
            continue
        if s.startswith("#"):
            out.append(s)
            continue
        if not s and not out:
            continue
        break
    return out


# Returns: The dotted module of a .py path ("pkg/mod.py" is pkg.mod, "pkg/__init__.py" is pkg).
def module_of(path: str) -> str:
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


# Returns: The dotted modules (and imported names as module.name) a Python file imports, with
#   relative imports resolved against its own package; empty when it does not parse.
def imports(text: str, path: str) -> set[str]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return set()
    pkg = module_of(path).split(".")[:-1] if not path.endswith("__init__.py") \
        else module_of(path).split(".")
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                up = pkg[:len(pkg) - (node.level - 1)] if node.level > 1 else pkg
                base = ".".join([*up, base] if base else up)
            out.add(base)
            out.update(f"{base}.{a.name}" if base else a.name for a in node.names)
    return out


# Returns: True when the file at `path` imports `target`'s module, or its bare name from the
#   same folder (a script importing a sibling).
def _imports_module(text: str, path: str, target: str) -> bool:
    mod = module_of(target)
    name = mod.split(".")[-1]
    got = imports(text, path)
    # The module itself, or by the name the importer's own folder gives it
    # (a script run from its folder imports its sibling by name).
    return mod in got or (name in got and Path(path).parent == Path(target).parent)


# Checks the changed Python files (status, path), skipping deleted ones; reads regular files
#   only (a symlinked path is skipped) and writes nothing.
# Returns: (Python files checked, findings {file, kind, detail}) with kind header_missing,
#   header_path, importer_missing, importer_does_not_import or importer_not_recorded; at most
#   100 findings.
def check(root: Path, changes: list[tuple[str, str]]) -> tuple[list[str], list[dict]]:
    root = Path(root)
    py = [(s, p) for s, p in changes if p.endswith(".py") and s != "D"]
    findings: list[dict] = []

    # Returns: A repository file's text, or None when it is not a regular file or cannot be read.
    def text(rel: str) -> str | None:
        f = root / rel
        try:
            return f.read_text(encoding="utf-8", errors="replace") if f.is_file() \
                and not f.is_symlink() else None
        except OSError:
            return None

    # Returns: (whether a "Used by:" line exists, the .py paths it names).
    def used_by(lines: list[str]) -> tuple[bool, list[str]]:
        for ln in lines:
            m = USED_BY.match(ln)
            if m:
                return True, _PY.findall(m.group(1))
        return False, []

    for status, rel in py:
        body = text(rel)
        if body is None:
            continue
        lines = header(body)
        first = PATH_LINE.match(lines[0]) if lines else None
        if status == "A" and not first:
            findings.append({"file": rel, "kind": "header_missing",
                             "detail": "a new Python file without a '# <path>' header line"})
        elif first and first.group(1).lstrip("./") != rel:
            findings.append({"file": rel, "kind": "header_path",
                             "detail": f"its header names {first.group(1)}, not {rel}"})
        _has, named = used_by(lines)
        for imp in named:
            imp = imp.lstrip("./")
            other = text(imp)
            if other is None:
                findings.append({"file": rel, "kind": "importer_missing",
                                 "detail": f"its header names {imp} as an importer, and there "
                                           "is no such file"})
            elif not _imports_module(other, imp, rel):
                findings.append({"file": rel, "kind": "importer_does_not_import",
                                 "detail": f"its header names {imp} as an importer, and {imp} "
                                           "does not import it"})
    # The reverse relation: a changed file importing a repository file whose
    # header keeps a list of importers is on that list.
    present = {p for _s, p in py}
    for _status, rel in py:
        body = text(rel)
        if body is None:
            continue
        for mod in imports(body, rel):
            target = mod.replace(".", "/") + ".py"
            if target == rel or not (root / target).is_file():
                continue
            lines = header(text(target) or "")
            has, named = used_by(lines)
            if has and rel not in {n.lstrip("./") for n in named} and (
                    target in present or rel in present):
                findings.append({"file": target, "kind": "importer_not_recorded",
                                 "detail": f"{rel} imports it, and its 'Used by:' line does "
                                           "not name it"})
    return [p for _s, p in py], findings[:100]
