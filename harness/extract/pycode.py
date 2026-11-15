# harness/extract/pycode.py
# Purpose: Reading facts out of an entry's Python source without running it ("parse the
#   code"): a module-level constant (a tool's schema), a configuration class's field
#   defaults (limits, timeouts), the string literals inside a function (error messages, a
#   submission marker) and where a function is defined. An extraction builder uses these
#   so the spec follows the pinned code, and fails loudly when the code no longer says what
#   the spec assumes.
# Used by: adapters/<id>_adapter/extraction/build_spec.py, tests/extract.

from __future__ import annotations

import ast
from pathlib import Path

_MISSING = object()


class CodeFactError(ValueError):
    pass


def _tree(path: Path) -> ast.Module:
    return ast.parse(Path(path).read_text(encoding="utf-8"), filename=str(path))


# Returns: The literal value assigned to module-level ``name`` in ``path``.
# Errors: CodeFactError when there is no such assignment or it is not a literal.
def module_constant(path: Path, name: str):
    for node in _tree(path).body:
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, ast.AnnAssign) else [])
        if any(isinstance(t, ast.Name) and t.id == name for t in targets) and node.value:
            try:
                return ast.literal_eval(node.value)
            except ValueError as exc:
                raise CodeFactError(f"{path}: {name} is not a literal") from exc
    raise CodeFactError(f"{path}: no module-level {name}")


def _find(tree: ast.AST, qualname: str) -> ast.AST:
    node: ast.AST = tree
    for part in qualname.split("."):
        found = next((n for n in getattr(node, "body", [])
                      if isinstance(n, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
                      and n.name == part), None)
        if found is None:
            raise CodeFactError(f"no {qualname}")
        node = found
    return node


# Returns: The annotated fields of class ``cls`` in ``path`` and their defaults: the literal
#   value, or {"expr": source} for a default that is not a literal (e.g. read from the
#   environment); a field without a default is left out.
def class_field_defaults(path: Path, cls: str) -> dict:
    node = _find(_tree(path), cls)
    out: dict = {}
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value:
            try:
                out[stmt.target.id] = ast.literal_eval(stmt.value)
            except ValueError:
                out[stmt.target.id] = {"expr": ast.unparse(stmt.value)}
    return out


# Returns: Every string constant inside ``qualname`` (a function or class, dotted) in
#   ``path``, including the literal parts of f-strings, in source order.
def string_literals(path: Path, qualname: str) -> list[str]:
    node = _find(_tree(path), qualname)
    return [n.value for n in ast.walk(node)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)]


# Returns: "<path relative to root>:<line>" where ``qualname`` is defined in ``path``.
def where(path: Path, qualname: str, root: Path) -> str:
    node = _find(_tree(path), qualname)
    return f"{Path(path).relative_to(root).as_posix()}:{node.lineno}"


# Returns: The text of ``qualname`` in ``path`` exactly as written.
def source_of(path: Path, qualname: str) -> str:
    text = Path(path).read_text(encoding="utf-8")
    return ast.get_source_segment(text, _find(ast.parse(text), qualname)) or ""


# Errors: CodeFactError naming every ``needles`` string not found among the string literals
#   of ``qualname`` (so a builder fails when upstream's wording changes).
def require_strings(path: Path, qualname: str, needles: list[str]) -> None:
    have = "\n".join(string_literals(path, qualname))
    missing = [n for n in needles if n not in have]
    if missing:
        raise CodeFactError(f"{path}:{qualname} no longer says: {missing}")
