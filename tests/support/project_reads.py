# tests/support/project_reads.py
# Purpose: Finds, from the source of the adapters, every read and copy they make outside a jail in a folder an agent
#   can write: the run's project (RunContext.workspace, or what a caller names workspace/project), followed through
#   assignments, calls and returns.
# Used by: tests/entries/test_every_read_of_a_project.py. By hand: python -m tests.support.project_reads

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# What a parameter that is such a folder is called: a project's, and a home Haskap keeps for an entry between runs.
#   ("own home" and "plan" go by no name: only what is truly given out by the calls below counts.)
NAMED = {"project": {"workspace", "ws", "worktree"}, "home": {"kept", "home_dir"}, "own home": set(), "plan": set()}
# The calls that give such a folder: an entry's home, and the configuration folder a plan's sign-in is in, which the
#   runs on that plan share.
_HOME = {"homes.home", "homes.home_of", "own_runs.caches", "project_home.folder", "project_home.last", "project_home.new"}
GIVEN = {"project": set(), "home": _HOME, "own home": _HOME, "plan": {"cc.config_dir", "claude_code.config_dir"}}
# What opens, lists or copies: a method of a path, a function given one, a module's function given one.
METHODS = {"read_text", "read_bytes", "open", "glob", "rglob", "iterdir", "walk"}
FUNCTIONS = {"open", "copytree", "copyfile", "copy2", "copy", "move", "scandir", "listdir", "walk", "fwalk", "connect", "ZipFile",
             "is_zipfile", "parse", "run_path", "Popen", "run", "check_output", "check_call", "link", "make_archive"}
OF = {"os", "io", "shutil", "sqlite3", "zipfile", "tarfile", "runpy", "subprocess", "glob", "ElementTree", "ET", "linecache"}
# Haskap's own ways to read and copy there.
SHARED = {"plain_file", "anchored", "plain_copy", "project_copy", "own_sessions", "host_git"}
# What gives a path from a path.
PATHS = {"joinpath", "resolve", "absolute", "expanduser", "with_name", "with_suffix", "glob", "rglob", "iterdir", "walk", "Path",
         "PurePath", "PosixPath", "str", "sorted", "list", "tuple", "set", "dict", "next", "iter", "filter", "map", "reversed", "enumerate", "zip",
         "join", "realpath", "abspath", "fspath", "scandir", "listdir", "chain", "from_iterable", "values", "items", "get", "append", "copy",
         "cast", "replace_root", "min", "max"}


@dataclass(frozen=True)
class Read:

    file: str
    function: str
    line: int
    what: str
    shared: bool
    within: bool


class Function:

    def __init__(self, file: str, name: str, node, cls: str, named: set[str]) -> None:
        self.file, self.name, self.node, self.cls = file, name, node, cls
        a = node.args
        self.params = [p.arg for p in (*a.posonlyargs, *a.args)]
        self.only = [p.arg for p in a.kwonlyargs]
        self.tainted = {p for p in (*self.params, *self.only) if p in named}
        self.gives = False
        self.attrs: set[str] = set()
        self.own = tuple(Finder._own(node))


# Returns: {a module's path below adapters/: its tree}: every one that runs outside a jail.
def modules() -> dict[str, ast.Module]:
    every = {p.relative_to(ROOT / "adapters").as_posix(): p for p in (ROOT / "adapters").rglob("*.py")
             if not {"shim", "__pycache__"} & set(p.parts)}
    trees = {}

    def take(rel: str) -> None:
        if rel in trees or rel not in every:
            return
        trees[rel] = ast.parse(every[rel].read_text(encoding="utf-8"))
        for n in ast.walk(trees[rel]):
            if isinstance(n, ast.ImportFrom) and n.module and n.module.endswith("injail"):
                for a in n.names:
                    take(f"_shared/injail/{a.name}.py")
            elif isinstance(n, ast.ImportFrom) and n.module and ".injail." in n.module:
                take(f"_shared/injail/{n.module.rsplit('.', 1)[1]}.py")
            elif isinstance(n, ast.ImportFrom) and not n.module:
                for a in n.names:
                    take(f"{Path(rel).parent.as_posix()}/{a.name}.py")
            elif isinstance(n, ast.Import) and rel.startswith("_shared/injail/"):
                for a in n.names:
                    take(f"_shared/injail/{a.name}.py")
    for rel in every:
        if "/injail/" not in rel:
            take(rel)
    return trees


class Finder:

    # ``of``: which folders (NAMED, GIVEN); ``more``: {a path below adapters/: source} besides what is there.
    def __init__(self, of: str = "project", more: dict[str, str] | None = None) -> None:
        self.of = of
        self.trees = modules() if more is None else {}
        self.trees |= {rel: ast.parse(text) for rel, text in (more or {}).items()}
        self.functions: list[Function] = []
        self.by_name: dict[str, list[Function]] = {}
        self.imports: dict[str, dict[str, str]] = {}
        self.found: dict[int, list[Function]] = {}
        for rel, tree in self.trees.items():
            names = self.imports.setdefault(rel, {})
            for n in ast.walk(tree):
                if isinstance(n, ast.ImportFrom):
                    for a in n.names:
                        names[a.asname or a.name] = f"{n.module or ''}.{a.name}"
            self._collect(rel, tree, "", "")
        self.beside: dict[str, list[Function]] = {}
        for f in self.functions:
            self.beside.setdefault(f.file, []).append(f)
            self.by_name.setdefault(f.name.rsplit(".", 1)[-1], []).append(f)

    def _collect(self, rel, node, prefix, cls) -> None:
        for n in ast.iter_child_nodes(node):
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef):
                self.functions.append(Function(rel, prefix + n.name, n, cls, NAMED[self.of]))
                self._collect(rel, n, prefix + n.name + ".", "")
            elif isinstance(n, ast.ClassDef):
                self._collect(rel, n, prefix + n.name + ".", n.name)
            else:
                self._collect(rel, n, prefix, cls)

    # Returns: The functions a call in ``f`` may be of.
    def _called(self, f: Function, call: ast.Call) -> list[Function]:
        if id(call) not in self.found:
            self.found[id(call)] = self._look(f, call)
        return self.found[id(call)]

    def _look(self, f: Function, call: ast.Call) -> list[Function]:
        g = call.func
        if isinstance(g, ast.Name):
            at = self.imports[f.file].get(g.id)
            some = self.by_name.get((at or g.id).rsplit(".", 1)[-1], [])
            if at:
                mod = at.rsplit(".", 1)[0].split(".")[-1]
                return [x for x in some if not x.cls and Path(x.file).stem == mod
                        and self._pack(x.file, at, f.file)]
            return [x for x in some if x.file == f.file and not x.cls]
        if isinstance(g, ast.Attribute):
            some = self.by_name.get(g.attr, [])
            if isinstance(g.value, ast.Name) and g.value.id in self.imports[f.file]:
                at = self.imports[f.file][g.value.id]
                return [x for x in some if Path(x.file).stem == at.rsplit(".", 1)[-1]
                        and self._pack(x.file, at, f.file)]
            if isinstance(g.value, ast.Name) and g.value.id in ("self", "cls"):
                return [x for x in some if x.file == f.file and x.cls]
        return []

    @staticmethod
    def _pack(file: str, at: str, here: str) -> bool:
        folder = Path(file).parent.as_posix()
        return folder.replace("/", ".") in at or folder == Path(here).parent.as_posix()

    # Whether ``e`` is, or holds, a path in the project.
    def _is(self, f: Function, e, known: set[str]) -> bool:
        if e is None or isinstance(e, ast.Constant):
            return False
        r = lambda x: self._is(f, x, known)
        if isinstance(e, ast.Name):
            return e.id in known
        if isinstance(e, ast.Attribute):
            if e.attr == "workspace":
                return self.of == "project"
            if e.attr == "home" and ast.unparse(e.value) == "at":
                # (own_sessions.Place's: the home of the entry it is of.)
                return GIVEN[self.of] == _HOME
            return e.attr in ("parent", "parents", "path") and r(e.value) or (
                isinstance(e.value, ast.Name) and e.value.id == "self" and f"self.{e.attr}" in known)
        if isinstance(e, ast.BinOp):
            return isinstance(e.op, ast.Div | ast.Add | ast.BitOr) and (r(e.left) or r(e.right))
        if isinstance(e, ast.BoolOp):
            return any(map(r, e.values))
        if isinstance(e, ast.IfExp):
            return r(e.body) or r(e.orelse)
        if isinstance(e, ast.Tuple | ast.List | ast.Set):
            return any(map(r, e.elts))
        if isinstance(e, ast.Dict):
            return any(map(r, [*e.keys, *e.values]))
        if isinstance(e, ast.Starred | ast.Await | ast.NamedExpr | ast.Subscript | ast.FormattedValue | ast.YieldFrom):
            return r(e.value)
        if isinstance(e, ast.JoinedStr):
            return bool(e.values) and r(e.values[0])
        if isinstance(e, ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp):
            more = known | self._comp(f, e, known)
            return any(self._is(f, x, more) for x in ([e.key, e.value] if isinstance(e, ast.DictComp) else [e.elt]))
        if isinstance(e, ast.Call):
            name = e.func.attr if isinstance(e.func, ast.Attribute) else getattr(e.func, "id", "")
            if ast.unparse(e.func) in GIVEN[self.of]:
                return True
            called = self._called(f, e)
            if called:
                return any(x.gives for x in called)
            if name in PATHS:
                return any(map(r, e.args)) or isinstance(e.func, ast.Attribute) and r(e.func.value)
        return False

    def _comp(self, f, e, known) -> set[str]:
        more = set(known)
        for g in e.generators:
            if self._is(f, g.iter, more):
                more |= {n.id for n in ast.walk(g.target) if isinstance(n, ast.Name)}
        return more

    # Returns: The names of ``f`` that hold a path of the project.
    def _known(self, f: Function) -> set[str]:
        known = set(f.tainted) | {f"self.{n}" for x in self.beside[f.file] for n in x.attrs}
        own = f.own
        while True:
            before = len(known)
            for n in own:
                if isinstance(n, ast.Assign):
                    targets, value = n.targets, n.value
                elif isinstance(n, ast.AnnAssign | ast.AugAssign | ast.NamedExpr):
                    targets, value = [n.target], n.value
                elif isinstance(n, ast.For | ast.AsyncFor):
                    targets, value = [n.target], n.iter
                elif isinstance(n, ast.withitem) and n.optional_vars is not None:
                    targets, value = [n.optional_vars], n.context_expr
                elif isinstance(n, ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp):
                    known |= self._comp(f, n, known)
                    continue
                elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("append", "add", "extend", "update") \
                        and isinstance(n.func.value, ast.Name) and any(self._is(f, a, known) for a in n.args):
                    known.add(n.func.value.id)
                    continue
                else:
                    continue
                if not self._is(f, value, known):
                    continue
                if isinstance(value, ast.Tuple) and len(targets) == 1 and isinstance(targets[0], ast.Tuple) \
                        and len(value.elts) == len(targets[0].elts):
                    pairs = [(t, v) for t, v in zip(targets[0].elts, value.elts, strict=True) if self._is(f, v, known)]
                    targets = [t for t, _v in pairs]
                for t in targets:
                    for x in ([t] if isinstance(t, ast.Name | ast.Attribute) else ast.walk(t)):
                        if isinstance(x, ast.Name) and not isinstance(t, ast.Subscript) or isinstance(x, ast.Name) and x is getattr(t, "value", None):
                            known.add(x.id)
                        elif isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == "self":
                            f.attrs.add(x.attr)
            if len(known) == before:
                return known

    @staticmethod
    def _own(node):
        for n in ast.iter_child_nodes(node):
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                continue
            yield n
            yield from Finder._own(n)

    def run(self) -> list[Read]:
        known: dict[int, set[str]] = {}
        seen: dict[int, tuple] = {}
        while True:
            changed = False
            for f in self.functions:
                stands = (len(f.tainted), sum(x.gives for x in self.functions), sum(len(x.attrs) for x in self.beside[f.file]),
                          sum(len(known.get(id(g), ())) for g in self.beside[f.file] if f.name.startswith(g.name + ".")))
                if seen.get(id(f)) == stands:
                    continue
                seen[id(f)], changed = stands, True
                k = self._known(f)
                # (A function within another sees its names.)
                for g in self.beside[f.file]:
                    if f.name.startswith(g.name + ".") and id(g) in known:
                        extra = known[id(g)] - set(f.params) - k
                        if extra:
                            f.tainted |= extra
                            k = self._known(f)
                if known.get(id(f)) != k:
                    known[id(f)], changed = k, True
                for n in f.own:
                    if isinstance(n, ast.Return | ast.Yield) and self._is(f, n.value, k) and not f.gives:
                        f.gives = changed = True
                    if not isinstance(n, ast.Call):
                        continue
                    for g in self._called(f, n):
                        params = g.params[1:] if g.cls and g.params[:1] in (["self"], ["cls"]) else g.params
                        hit = {p for p, a in zip(params, n.args, strict=False) if self._is(f, a, k)}
                        hit |= {w.arg for w in n.keywords if w.arg and self._is(f, w.value, k)}
                        hit &= {*g.params, *g.only}
                        if not hit <= g.tainted:
                            g.tainted |= hit
                            changed = True
            if not changed:
                break
        found = []
        for f in self.functions:
            k = known[id(f)]
            for n in f.own:
                if isinstance(n, ast.Call) and (r := self._read(f, n, k)):
                    found.append(r)
        return found

    def _read(self, f: Function, n: ast.Call, k: set[str]) -> Read | None:
        g = n.func
        args = [*n.args, *(w.value for w in n.keywords)]
        given = any(self._is(f, a, k) for a in args)
        name = g.attr if isinstance(g, ast.Attribute) else getattr(g, "id", "")
        of = ast.unparse(g.value).split(".")[-1] if isinstance(g, ast.Attribute) else ""
        what = re.sub(r"\s+", " ", ast.unparse(n))[:150]
        if of in SHARED or name in ("read_plain",):
            if not given or name in ("leads_out",):
                return None
            within = of != "plain_file" or any(w.arg == "within" for w in n.keywords) or (name == "read_bytes" and len(n.args) > 1)
            return Read(f.file, f.name, n.lineno, what, True, within)
        if isinstance(g, ast.Attribute) and name in METHODS and of not in OF and self._is(f, g.value, k) or given and (name in FUNCTIONS and (of in OF or not of) and not (not of and name != "open" and name not in self.imports[f.file])):
            return Read(f.file, f.name, n.lineno, what, False, False)
        return None


if __name__ == "__main__":
    import sys

    for r in Finder(*sys.argv[1:]).run():
        print(f"{r.file}:{r.line} {r.function} {'shared' if r.shared else 'RAW'}{'' if r.within or not r.shared else ' NO-WITHIN'}  {r.what}")
