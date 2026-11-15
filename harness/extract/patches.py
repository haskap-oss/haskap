# harness/extract/patches.py
# Purpose: The observe-only patch files of an instrumented clone: parsing a unified diff,
#   applying it strictly (every context and removed line must match exactly, no fuzz, no
#   offset), and checking that it only observes: a patch may only add lines, and every
#   added line is blank, a comment, the recorder's import, one recorder call whose
#   arguments only read, or an added ``else:`` whose whole body is added recorder calls.
# Used by: harness.extract.clone (applies and verifies them), scripts/extract_entry.py,
#   tests/extract/test_patches.py.
#
# Why pure additions: a removed or changed upstream line could change what the program
# does; an added recorder call cannot, as long as its arguments have no side effects, which
# the AST check below enforces (names, attributes, subscripts, literals, comparisons and a
# few read-only calls only). The upstream test suite run on the clone is the second check.

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

RECORDER_IMPORT = "import hx_observe as _hx"
# Functions an observing argument may call: they only read.
READ_ONLY_CALLS = frozenset({"len", "type", "bool", "str", "int", "isinstance", "repr",
                             "list", "dict", "sorted", "any", "all"})
READ_ONLY_METHODS = frozenset({"get", "strip", "lstrip", "rstrip", "splitlines", "startswith",
                               "endswith", "keys", "items", "values"})
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class PatchError(ValueError):
    pass


@dataclass
class Hunk:
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    lines: list[str] = field(default_factory=list)  # each with its ' ', '-' or '+' prefix


@dataclass
class FilePatch:
    path: str  # relative to the upstream root, as the +++ header names it (prefix b/ removed)
    hunks: list[Hunk] = field(default_factory=list)


# Returns: The file patches of the unified diff ``text`` (headers --- a/X, +++ b/X).
# Errors: PatchError for a malformed diff, a file created or deleted, or a hunk whose line
#   counts disagree with its header.
def parse(text: str) -> list[FilePatch]:
    out: list[FilePatch] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.startswith("--- "):
            i += 1
            continue
        if i + 1 >= len(lines) or not lines[i + 1].startswith("+++ "):
            raise PatchError(f"line {i + 1}: '---' without '+++'")
        old = line[4:].split("\t")[0].strip()
        new = lines[i + 1][4:].split("\t")[0].strip()
        if old == "/dev/null" or new == "/dev/null":
            raise PatchError(f"{new}: a patch may not create or delete a file")
        fp = FilePatch(path=_strip_prefix(new))
        i += 2
        while i < len(lines) and not lines[i].startswith("--- "):
            m = _HUNK.match(lines[i])
            if not m:
                i += 1
                continue
            h = Hunk(int(m[1]), int(m[2] or 1), int(m[3]), int(m[4] or 1))
            i += 1
            old_seen = new_seen = 0
            while i < len(lines) and (old_seen < h.old_len or new_seen < h.new_len):
                body = lines[i]
                if body.startswith("\\"):
                    i += 1
                    continue
                tag = body[:1] or " "
                if tag not in " +-":
                    raise PatchError(f"{fp.path}: bad hunk line {body!r}")
                h.lines.append(tag + body[1:])
                old_seen += tag in " -"
                new_seen += tag in " +"
                i += 1
            if (old_seen, new_seen) != (h.old_len, h.new_len):
                raise PatchError(f"{fp.path}: hunk @{h.old_start} counts do not match its lines")
            fp.hunks.append(h)
        if not fp.hunks:
            raise PatchError(f"{fp.path}: no hunks")
        out.append(fp)
    if not out:
        raise PatchError("no file patches found")
    return out


def _strip_prefix(name: str) -> str:
    return name[2:] if name.startswith(("a/", "b/")) else name


# Returns: ``original`` (a file's text) with ``fp`` applied: each hunk exactly at its line.
# Errors: PatchError when a context or removed line differs from the file (no fuzz).
def apply(original: str, fp: FilePatch) -> str:
    src = original.splitlines(keepends=True)
    out: list[str] = []
    pos = 0  # index into src of the next line not yet copied
    for h in fp.hunks:
        start = h.old_start - 1 if h.old_len else h.old_start
        if start < pos:
            raise PatchError(f"{fp.path}: hunks overlap or are out of order at {h.old_start}")
        out.extend(src[pos:start])
        pos = start
        for line in h.lines:
            tag, text = line[0], line[1:]
            if tag == "+":
                out.append(text + _eol(src, pos))
                continue
            if pos >= len(src) or src[pos].rstrip("\r\n") != text:
                found = src[pos].rstrip("\n") if pos < len(src) else "end of file"
                raise PatchError(f"{fp.path}:{pos + 1}: expected {text!r}, found {found!r}")
            if tag == " ":
                out.append(src[pos])
            pos += 1
    out.extend(src[pos:])
    return "".join(out)


def _eol(src: list[str], pos: int) -> str:
    ref = src[pos] if pos < len(src) else (src[-1] if src else "\n")
    return "\r\n" if ref.endswith("\r\n") else "\n"


# Returns: Why ``fp`` is not observe-only (one line per problem), or [].
def observe_only_problems(fp: FilePatch) -> list[str]:
    problems: list[str] = []
    for h in fp.hunks:
        for n, line in enumerate(h.lines):
            tag, text = line[0], line[1:]
            if tag == "-":
                problems.append(f"{fp.path}: removes or changes an upstream line: {text.strip()!r}")
            elif tag == "+":
                why = _added_line_problem(text) or (
                    _else_problem(h.lines, n) if text.strip() == "else:" else "")
                if why:
                    problems.append(f"{fp.path}: {why}: {text.strip()!r}")
    return problems


def _indent(text: str) -> int:
    return len(text) - len(text.lstrip())


# An added ``else:`` must hold only added recorder calls: its body is the added lines right
# after it, and the next line that is not added must not be indented under it (which would
# move an upstream line into the new clause).
def _else_problem(lines: list[str], n: int) -> str:
    head = _indent(lines[n][1:])
    body = 0
    for line in lines[n + 1:]:
        tag, text = line[0], line[1:]
        if not text.strip():
            continue
        if tag == "+" and _indent(text) > head:
            body += 1
            continue
        if _indent(text) > head:
            return "an added else: would take in an upstream line"
        break
    return "" if body else "an added else: has no recorder call"


def _added_line_problem(text: str) -> str:
    s = text.strip()
    if not s or s.startswith("#") or s == RECORDER_IMPORT or s == "else:":
        return ""
    try:
        tree = ast.parse(s)
    except SyntaxError:
        return "not a single statement"
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Expr):
        return "not a recorder call"
    call = tree.body[0].value
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name) and call.func.value.id == "_hx"):
        return "not a recorder call"
    for arg in [*call.args, *(k.value for k in call.keywords)]:
        why = _reads_only(arg)
        if why:
            return why
    return ""


_READ_NODES = (ast.Name, ast.Attribute, ast.Subscript, ast.Constant, ast.Compare, ast.BoolOp,
               ast.UnaryOp, ast.BinOp, ast.IfExp, ast.Tuple, ast.List, ast.Dict, ast.JoinedStr,
               ast.FormattedValue, ast.Slice, ast.Load, ast.cmpop, ast.boolop, ast.unaryop,
               ast.operator, ast.keyword, ast.Starred)


def _reads_only(node: ast.AST) -> str:
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name) and f.id in READ_ONLY_CALLS:
                continue
            if isinstance(f, ast.Attribute) and f.attr in READ_ONLY_METHODS:
                continue
            return "a recorder argument calls something that may not only read"
        if isinstance(n, ast.NamedExpr | ast.Lambda | ast.Await | ast.Yield | ast.YieldFrom):
            return "a recorder argument assigns or defers"
        if not isinstance(n, _READ_NODES):
            return f"a recorder argument uses {type(n).__name__}"
    return ""


# Returns: The patch files under ``folder`` (sorted *.patch), parsed, with their file names.
def load_folder(folder: Path) -> list[tuple[Path, list[FilePatch]]]:
    return [(p, parse(p.read_text(encoding="utf-8"))) for p in sorted(Path(folder).glob("*.patch"))]
