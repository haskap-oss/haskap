# harness/extract/expr.py
# Purpose: The small condition language of an extracted spec's branch rules (e.g.
#   "0 < step_limit <= n_calls"): Python expression syntax limited to names, literals,
#   comparisons (chained), and/or/not, arithmetic, conditional expressions, subscripts and
#   len(). Evaluated against a dictionary of the run's state; nothing else is reachable.
# Used by: harness.extract.executor (branch rules), harness.extract.agentspec (validation),
#   tests/extract. A host (harness/host) can evaluate the same rules with this module.

from __future__ import annotations

import ast
import operator

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
_CMP = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
        ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.In: lambda a, b: a in b,
        ast.NotIn: lambda a, b: a not in b, ast.Is: operator.is_, ast.IsNot: operator.is_not}
_FUNCS = {"len": len}


class ExprError(ValueError):
    pass


# Returns: The parsed form of ``text``.
# Errors: ExprError when it is not an expression of the allowed kinds.
def compile_expr(text: str) -> ast.Expression:
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise ExprError(f"{text!r}: {exc.msg}") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if not (isinstance(node.func, ast.Name) and node.func.id in _FUNCS) or node.keywords:
                raise ExprError(f"{text!r}: only len() may be called")
        elif not isinstance(node, (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp,
                                   ast.Not, ast.USub, ast.BinOp, ast.Compare, ast.IfExp,
                                   ast.Name, ast.Load, ast.Constant, ast.Subscript, ast.Tuple,
                                   ast.List, *_BIN, *_CMP)):
            raise ExprError(f"{text!r}: {type(node).__name__} is not allowed")
    return tree


# Returns: The names ``text`` reads.
def names(text: str) -> set[str]:
    return {n.id for n in ast.walk(compile_expr(text)) if isinstance(n, ast.Name)
            and n.id not in _FUNCS}


# Returns: The value of ``text`` with ``env`` as its variables.
# Errors: ExprError for a name not in ``env`` or a disallowed form.
def evaluate(text: str, env: dict):
    return _eval(compile_expr(text).body, env, text)


def _eval(node: ast.AST, env: dict, text: str):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise ExprError(f"{text!r}: unknown name {node.id!r}")
        return env[node.id]
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result = True
            for v in node.values:
                result = _eval(v, env, text)
                if not result:
                    return result
            return result
        result = False
        for v in node.values:
            result = _eval(v, env, text)
            if result:
                return result
        return result
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, env, text)
        return (not v) if isinstance(node.op, ast.Not) else -v
    if isinstance(node, ast.BinOp):
        return _BIN[type(node.op)](_eval(node.left, env, text), _eval(node.right, env, text))
    if isinstance(node, ast.Compare):
        left = _eval(node.left, env, text)
        for op, comp in zip(node.ops, node.comparators, strict=True):
            right = _eval(comp, env, text)
            if not _CMP[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _eval(node.body if _eval(node.test, env, text) else node.orelse, env, text)
    if isinstance(node, ast.Subscript):
        return _eval(node.value, env, text)[_eval(node.slice, env, text)]
    if isinstance(node, ast.Tuple | ast.List):
        return [_eval(e, env, text) for e in node.elts]
    if isinstance(node, ast.Call):
        return _FUNCS[node.func.id](*(_eval(a, env, text) for a in node.args))
    raise ExprError(f"{text!r}: cannot evaluate {type(node).__name__}")
