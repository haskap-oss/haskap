# harness/decide/ticket_gate.py
# Purpose: Deterministic check that a ticket is well-formed against its repository before any work starts.
# Used by: harness.agents.spec, harness.loop.engine, harness.pipeline, harness.ui.server.
# `validate` runs when the spec agent proposes a ticket (harness.agents.spec), when a saved
# task is checked again (harness.ui.server), and at the start of every run that takes a
# ticket (harness.pipeline.run_ticket and run_investigation, the loop engine); in a run, a
# refused ticket is recorded as TicketRejected and the run ends ticket_invalid before any
# builder starts. It checks that a ticket is well-formed, not that it is a good idea: a
# malformed ticket would otherwise occupy every builder and reviewer of a round before
# anybody noticed. Matching of prose is by fixed patterns and can miss rephrasings. The
# acceptance criteria's checks read them in any language (a criterion's length counts the
# words of any script; a question ends in "?" or "？"; vague wording is known in English and
# in each language Haskap's page is translated into). The promises that a file stays
# unchanged are read in English only: in another language none is found, so none is refused
# (protected_files, a list, is checked whatever the language). No model calls (held to the
# harness.decide import rule).

from __future__ import annotations

import ast
import builtins
import keyword
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from harness.decide.gate import denylisted_paths
from harness.models import Ticket
from harness.runtime import text_words
from harness.runtime.text_words import phrases

# Backtick-quoted things that look like code identifiers or dotted paths.
_SYMBOL = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)`")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# A backticked filename is not a symbol. `paginate.py` matches the pattern
# above and reduces to its last component "py", which nothing defines, so
# without this a ticket that names its file in backticks is refused before
# any work starts. Extensions rather than a general heuristic, so the check
# still catches a genuinely misspelled dotted symbol.
_FILE_SUFFIXES = {
    "py", "pyi", "txt", "md", "rst", "json", "yaml", "yml", "toml", "cfg",
    "ini", "lock", "sh", "js", "ts", "tsx", "jsx", "go", "rs", "java", "rb",
    "c", "h", "cpp", "hpp", "css", "html", "sql", "csv", "xml",
    # The list decides what counts as a filename, so a language missing
    # from it turns every filename in that language (`TestFoo.cs`) into an
    # unresolvable symbol.
    "cs", "kt", "kts", "swift", "php", "scala", "clj", "ex", "exs", "dart",
    "m", "mm", "pl", "r", "lua", "hs", "erl", "vue", "svelte", "bat", "ps1",
}


# Returns: True when the token has a dot and a known file extension (so `paginate.py` is not
#   taken for a symbol).
def _looks_like_a_filename(token: str) -> bool:
    return "." in token and token.rsplit(".", 1)[-1].lower() in _FILE_SUFFIXES
# Words we should not treat as symbols even inside backticks (compared in
# lower case).
#
# The language's keywords come from the `keyword` module, not from a list
# typed out here: a partial copy drifts, and a ticket that says "the loop
# should `continue`" would then be refused for referencing a function that
# does not exist.
_NOT_SYMBOLS = {
    *keyword.kwlist, *keyword.softkwlist,
    *(k.lower() for k in keyword.kwlist),
    "null", "todo", "fixme", "note", "warning",
    # Prose quoted as a string rather than named as an identifier: a ticket
    # about matching behaviour says things like "a bare `spec` substring is
    # not" or "must not match on a `test` substring". These are words
    # tickets commonly quote; the repository-wide resolution in `validate`
    # (`_repo_defined_names`) is what covers the general case.
    "test", "tests", "spec", "specs", "check", "checks", "src", "lib",
    "main", "path", "paths", "file", "files", "dir", "name", "names",
}


# One reason a ticket is refused: `check` names the rule (files_exist, scope, ...), `detail`
# says it for the planner.
@dataclass(frozen=True)
class TicketProblem:
    check: str
    detail: str


# validate's result: valid exactly when there are no problems, plus what the task creates
# and introduces (as declared), shown before a run.
@dataclass(frozen=True)
class TicketVerdict:
    valid: bool
    problems: tuple[TicketProblem, ...]
    # What the task creates and introduces, as the ticket declares them (and the
    # names a creating task leaves unresolved): shown to the person before a run.
    creates: tuple[str, ...] = ()
    introduces: tuple[str, ...] = ()

    # Returns: "ticket is well-formed", or every problem as "check: detail" joined by "; ".
    def report(self) -> str:
        if self.valid:
            return "ticket is well-formed"
        return "; ".join(f"{p.check}: {p.detail}" for p in self.problems)


# Names that are not the repository's to define: Python's builtins and its
# standard library (a dotted reference counts by its first component).
_BUILTINS = frozenset(dir(builtins))
_STDLIB = frozenset(sys.stdlib_module_names)


# Returns: True when a name (by its first dotted component) is a Python builtin or a
#   standard-library module, which the repository need not define.
def _not_the_repos(name: str) -> bool:
    head = name.split(".", 1)[0]
    return head in _BUILTINS or head in _STDLIB


# Returns: Why a path a task would create is not acceptable, or "": empty, a NUL or backslash,
#   absolute or starting with "~", containing "..", inside .git, or ending with "/". Lexical
#   only; the filesystem is not consulted.
def unsafe_path(path: str) -> str:
    p = str(path).strip()
    if not p:
        return "an empty path"
    if "\x00" in p or "\\" in p:
        return "a path with a NUL or a backslash"
    pure = PurePosixPath(p)
    if pure.is_absolute() or p.startswith("~"):
        return "an absolute path"
    if any(part == ".." for part in pure.parts):
        return "a path that leaves the repository"
    if pure.parts and pure.parts[0] == ".git":
        return "a path inside .git"
    if p.endswith("/"):
        return "a directory, not a file"
    return ""


# Returns: An existing file with the same name elsewhere in the repository (outside
#   _SKIP_DIRS) that a missing path probably means, or "".
def _near_existing(repo: Path, path: str) -> str:
    name = PurePosixPath(path).name
    for found in repo.rglob(name):
        if found.is_file() and not any(part in _SKIP_DIRS for part in found.parts):
            return str(found.relative_to(repo))
    return ""


# Directories never worth scanning for a definition, and never the subject of
# a ticket. Bounded so the widened search below cannot walk a vendored tree.
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "vendor", "__pycache__",
              ".mypy_cache", ".pytest_cache", ".ruff_cache", "build", "dist"}
_MAX_SCANNED_FILES = 2000


# Returns: Every name _defined_names finds in the repository's Python files (outside
#   _SKIP_DIRS, at most _MAX_SCANNED_FILES files), so a ticket may mention names outside the
#   files it changes.
def _repo_defined_names(repo: Path) -> set[str]:
    names: set[str] = set()
    scanned = 0
    for path in sorted(repo.rglob("*.py")):
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        names |= _defined_names(path)
        scanned += 1
        if scanned >= _MAX_SCANNED_FILES:
            break
    return names


# Returns: The names a Python file defines or uses: function and class names, bare names,
#   attributes, and identifier-shaped string literals; empty when it cannot be read or parsed.
def _defined_names(path: Path) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, OSError, ValueError):
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        # Identifier-shaped string literals. An audit reason like
        # "no_suite_at_base" or a status like "escalated_gate" is a real thing
        # in this system that a ticket may legitimately name, and it is defined
        # nowhere as a Python name, so without this the check calls it
        # hallucinated. Narrow on purpose: only strings that could be
        # identifiers, never arbitrary prose.
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
              and _IDENTIFIER.fullmatch(node.value)):
            names.add(node.value)
    return names


# Words that promise a file stays as it is. Matched per clause, with the files
# that clause names, so "the output is new" and "the input is unchanged" in one
# ticket are told apart (_governed).
_UNCHANGED = re.compile(
    r"\b(?:unchanged|unmodified|untouched|intact|byte[- ]for[- ]byte|"
    r"(?:is|are|be|stays?|remains?) (?:never|not) (?:modified|changed|altered|overwritten)|"
    r"never (?:modif|chang|alter|touch|overwrit|edit)\w*|"
    r"(?:must|should|will|do|does) not (?:be )?(?:modif|chang|alter|touch|overwrit|edit)\w*|"
    r"(?:stay|remain)s? (?:the same|as (?:is|they are|it is))|left as (?:is|they are|it is))",
    re.IGNORECASE)
# Words that say a file changes ("touches only X", "X is updated"). One inside an _UNCHANGED
# phrase ("must not modify") is part of that phrase; one after a negation in its clause
# ("without touching X", "no test edits X") says neither.
_CHANGES = re.compile(
    r"\b(?:modif(?:y|ies|ied|ying|ications?)|chang(?:e|es|ed|ing)|edit(?:s|ed|ing)?|"
    r"updat(?:e|es|ed|ing)|touch(?:es|ed|ing)?|(?:re|over)?(?:writ(?:e|es|ten|ing)|wrote)|"
    r"replac(?:e|es|ed|ing)|alter(?:s|ed|ing)?|patch(?:es|ed|ing)?|add(?:s|ed|ing)?|"
    r"extend(?:s|ed|ing)?|fix(?:es|ed|ing)?|implement(?:s|ed|ing)?|refactor(?:s|ed|ing)?|"
    r"renam(?:e|es|ed|ing)|delet(?:e|es|ed|ing)|remov(?:e|es|ed|ing)|creat(?:e|es|ed|ing))\b",
    re.IGNORECASE)
_NEGATION = re.compile(r"not|never|no|nothing|none|neither|nor|without|cannot|avoid\w*|"
                       r"refrain\w*|\w+n't", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?;:])\s+|\n+")
_FILE_TOKEN = re.compile(r"[A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8}\b")
_PIECE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?|[,;:()\[\]\u2013\u2014]|(?<=\s)-(?=\s)")
# Words that start a clause of their own. "and", "or" and "nor" do too, and so does a comma,
# unless they join two file names ("X and Y", "X, Y").
_CLAUSE_WORDS = frozenset({
    "while", "whilst", "whereas", "but", "although", "though", "yet", "so", "then", "because",
    "since", "unless", "if", "when", "once", "after", "before", "until", "however", "where",
    "with", "without"})
_JOINS = frozenset({"and", "or", "nor", "&"})
_FILLERS = frozenset({"the", "both", "either", "its", "their", "also", "for", "of"})
# "every file other than X", "all but X": X is excepted from what the clause says.
_EXCEPT = frozenset({"except", "excluding", "besides", "beyond", "outside"})
_EXCEPT_PAIRS = frozenset({("other", "than"), ("apart", "from"), ("aside", "from"),
                           ("save", "for")})
_ALL = frozenset({"all", "everything", "anything", "nothing", "file", "files"})
# "keep X and Y unchanged", "leaving X unchanged", "with X unchanged": the files between one of
# these and the unchanged phrase that follows it are the ones promised unchanged.
_KEEPERS = frozenset({"keep", "keeps", "keeping", "kept", "leave", "leaves", "leaving", "left",
                      "with"})
# Words that name a part of a file or of a definition, with the part they name: a promise that
# "the signature of `f` in a.py" stays unchanged is about that part, not the whole of a.py
# (_scope). "function", "method" and "class" name a whole definition ("entity").
_PART_WORDS = {
    **dict.fromkeys(("signature", "signatures"), "signature"),
    **dict.fromkeys(("name", "names"), "name"),
    **dict.fromkeys(("parameter", "parameters", "param", "params", "argument", "arguments",
                     "args", "arity"), "parameters"),
    **dict.fromkeys(("body", "bodies", "implementation", "implementations", "logic",
                     "internals"), "body"),
    **dict.fromkeys(("api", "apis", "interface", "interfaces", "export", "exports",
                     "contract"), "api"),
    **dict.fromkeys(("behaviour", "behavior", "behaviours", "behaviors", "semantics", "output",
                     "outputs"), "behaviour"),
    **dict.fromkeys(("test", "tests"), "tests"),
    **dict.fromkeys(("function", "method", "class"), "entity"),
    **dict.fromkeys(("section", "sections", "region", "regions", "block", "blocks", "header",
                     "headers", "heading", "headings", "docstring", "docstrings", "comment",
                     "comments", "import", "imports", "constant", "constants", "classes",
                     "functions", "methods", "line", "lines", "paragraph", "paragraphs",
                     "decorator", "decorators", "example", "examples"), "region"),
    **dict.fromkeys(("rest", "remainder"), "rest"),
}
_TWO_WORD_PARTS = {("return", "type"): "return", ("return", "types"): "return",
                   ("return", "value"): "return", ("return", "values"): "return",
                   ("parameter", "list"): "parameters", ("parameter", "lists"): "parameters",
                   ("argument", "list"): "parameters", ("argument", "lists"): "parameters"}
# "the function name", "the module name": the part is the word after.
_PART_OWNERS = frozenset({"function", "method", "class", "module"})
# Words that name a whole file: "the entire README.md file", "the contents of a.py".
_WHOLE_WORDS = frozenset({"file", "files", "content", "contents", "text", "bytes", "byte",
                          "source", "code", "module", "everything", "entirety"})
# Words that may stand between a file or a part and what it is said of ("the existing public").
_QUALIFIERS = frozenset({
    "the", "a", "an", "its", "their", "this", "that", "these", "those", "each", "every", "all",
    "any", "both", "exact", "same", "whole", "entire", "public", "private", "existing",
    "current", "original", "exported", "external", "old", "other", "remaining", "overall",
    "visible", "documented", "top", "first", "last"})
# A part kept "existing" is not changed by adding to it ("add a test; the existing tests stay
# unchanged").
_EXISTING = frozenset({"existing", "current", "original", "old", "other", "remaining"})
_ADDS = re.compile(r"(?:add|creat|extend)", re.IGNORECASE)
_OF = frozenset({"of", "in", "from", "for", "within", "inside", "across", "on"})
# Words that leave open how much of a file stays unchanged ("a.py stays largely unchanged").
_HEDGES = frozenset({"mostly", "largely", "essentially", "mainly", "broadly", "substantially",
                     "basically", "practically", "roughly", "generally", "virtually", "nearly",
                     "almost"})
# Verbs that keep a part as it is ("preserving the existing function arguments"). Read for parts
# only: a file promised unchanged is still read by _UNCHANGED alone.
_PRESERVE = re.compile(r"(?:preserv|retain|maintain)\w*", re.IGNORECASE)
# Words before which a promise's subject does not reach ("a test that the zips are unchanged").
_SPAN_STOPS = frozenset({"that", "which", "who", "showing", "proving", "checking", "confirming",
                         "asserting", "verifying", "shows", "proves", "checks", "confirms",
                         "asserts", "verifies", "ensure", "ensures", "ensuring"})
# The verb's own words between a code name and the unchanged phrase ("`f` must stay unchanged").
_AUX = frozenset({"is", "are", "be", "stays", "stay", "remain", "remains", "must", "should",
                  "will", "shall", "to", "can", "always"})
# Kept part: the changed parts that contradict it, for the same function or file.
_COVERS = {"entity": frozenset({"entity", "signature", "name", "parameters", "return", "body",
                                "api", "behaviour", "tests", "region"}),
           "signature": frozenset({"signature", "name", "parameters", "return"}),
           "name": frozenset({"name"}), "parameters": frozenset({"parameters"}),
           "return": frozenset({"return"}), "body": frozenset({"body"}),
           "api": frozenset({"api"}), "behaviour": frozenset({"behaviour"}),
           "tests": frozenset({"tests"}), "region": frozenset({"region"}), "rest": frozenset()}
_PART_TEXT = {"entity": "", "signature": "the signature", "name": "the name",
              "parameters": "the parameters", "return": "the return type", "body": "the body",
              "api": "the public API", "behaviour": "the behaviour", "tests": "the tests",
              "region": "a part", "rest": "the rest"}


# One piece of a sentence: a file mention ("M": `files` named explicitly, `kinds` named by
# kind, "the zips"), an unchanged phrase ("U"), a change ("C"), a negated change ("N"), a word
# ("W"), a word inside a backticked code name ("S", `parse`) or punctuation ("P").
@dataclass(frozen=True)
class _Piece:
    kind: str
    text: str
    files: frozenset[str] = frozenset()
    kinds: frozenset[str] = frozenset()


# Returns: True when `path` is `protected` or lies under it.
def _under(path: str, protected: str) -> bool:
    return path == protected or path.startswith(protected.rstrip("/") + "/")


# Returns: True when a file token in prose (`tests/test_x.py`, `test_x.py`) names `path`: the
#   same path, or one is the other with leading directories (case ignored).
def _same_file(token: str, path: str) -> bool:
    t, p = token.lower(), path.strip().lower()
    return bool(t and p) and (t == p or t.endswith("/" + p) or p.endswith("/" + t))


# Returns: The sentence as _Pieces in order. A file token names the ticket's files it is
#   (_same_file) and itself when it is an existing file of the repository; a ticket file is
#   also named by its path or file name outside any token ("Makefile") and, for an existing
#   file the task changes (by_kind), by its kind ("the zips", ".step files") outside any token.
def _pieces(sentence: str, files: list[str], by_kind: list[str], repo: Path) -> list[_Piece]:
    low = sentence.lower()
    found: list[tuple[int, int, set[str], set[str]]] = []
    tokens: list[tuple[int, int]] = []
    for m in _FILE_TOKEN.finditer(sentence):
        raw = m.group(0)
        t = raw.strip("./") if raw.startswith("./") else raw.strip(".")
        named = {f for f in files if _same_file(t, f)}
        if t and not unsafe_path(t) and (repo / t).is_file():
            named.add(t)
        tokens.append((m.start(), m.end()))
        if named:
            found.append((m.start(), m.end(), named, set()))

    # Returns: True when [a, b) overlaps a file token.
    def in_token(a: int, b: int) -> bool:
        return any(s < b and a < e for s, e in tokens)

    for f in files:
        for word in {f.strip().lower(), PurePosixPath(f.strip()).name.lower()} - {""}:
            for m in re.finditer(r"(?<![\w.-])" + re.escape(word) + r"(?![\w-])", low):
                if not in_token(m.start(), m.end()):
                    found.append((m.start(), m.end(), {f}, set()))
    for f in by_kind:
        ext = PurePosixPath(f).suffix.lstrip(".").lower()
        if len(ext) >= 2:
            for m in re.finditer(r"(?<![\w])\.?" + re.escape(ext) + r"s?\b", low):
                if not in_token(m.start(), m.end()):
                    found.append((m.start(), m.end(), set(), {f}))
    merged: list[list] = []
    for a, b, named, kinds in sorted(found, key=lambda x: (x[0], -x[1])):
        if merged and a < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
            merged[-1][2] |= named
            merged[-1][3] |= kinds
        else:
            merged.append([a, b, set(named), set(kinds)])
    taken = [(a, b) for a, b, _, _ in merged]
    out = [(a, _Piece("M", sentence[a:b], frozenset(n), frozenset(k))) for a, b, n, k in merged]

    # Returns: True when [a, b) overlaps something already taken.
    def free(a: int, b: int) -> bool:
        return not any(s < b and a < e for s, e in taken)

    for pattern, kind in ((_UNCHANGED, "U"), (_CHANGES, "C")):
        for m in pattern.finditer(sentence):
            if free(m.start(), m.end()):
                taken.append((m.start(), m.end()))
                out.append((m.start(), _Piece(kind, m.group(0))))
    symbols = [(m.start(1), m.end(1)) for m in _SYMBOL.finditer(sentence)
               if not _looks_like_a_filename(m.group(1))
               and m.group(1).lower() not in _NOT_SYMBOLS]

    # Returns: True when [a, b) lies inside a backticked code name that is not a file name or
    #   a word _NOT_SYMBOLS keeps as a word.
    def in_symbol(a: int, b: int) -> bool:
        return any(s <= a and b <= e for s, e in symbols)

    out += [(m.start(), _Piece("P" if not m.group(0)[0].isalpha() else
                               "S" if in_symbol(m.start(), m.end()) else "W", m.group(0)))
            for m in _PIECE.finditer(sentence) if free(m.start(), m.end())]
    return [p for _, p in sorted(out, key=lambda x: x[0])]


# Returns: True when the piece at k is a file mention, looking past the joining words and
#   commas between file names in the direction `step` (+1 forward, -1 back).
def _mention_at(pieces: list[_Piece], k: int, step: int) -> bool:
    while 0 <= k < len(pieces):
        p = pieces[k]
        if p.kind == "M":
            return True
        if not (p.text == "," or p.text.lower() in _JOINS
                or (step > 0 and p.text.lower() in _FILLERS)):
            return False
        k += step
    return False


# Returns: True when the word at k is "except", "other than", "everything but" and the like,
#   followed by a file mention.
def _excepts(pieces: list[_Piece], k: int) -> bool:
    w = pieces[k].text.lower()
    nxt = pieces[k + 1].text.lower() if k + 1 < len(pieces) else ""
    prev = pieces[k - 1].text.lower() if k else ""
    if w in _EXCEPT:
        return _mention_at(pieces, k + 1, 1)
    if (w, nxt) in _EXCEPT_PAIRS:
        return _mention_at(pieces, k + 2, 1)
    return w == "but" and prev in _ALL and _mention_at(pieces, k + 1, 1)


# Returns: The pieces with each aside (in parentheses or brackets, or after ", which", ", who")
#   read in place, or, when it names a file and says something about change, set apart as a
#   clause of its own: (main pieces, asides).
def _asides(pieces: list[_Piece]) -> tuple[list[_Piece], list[list[_Piece]]]:
    main: list[_Piece] = []
    apart: list[list[_Piece]] = []
    k = 0
    while k < len(pieces):
        p = pieces[k]
        close = {"(": ")", "[": "]"}.get(p.text) if p.kind == "P" else None
        relative = (p.text == "," and k + 1 < len(pieces)
                    and pieces[k + 1].text.lower() in ("which", "who", "whose"))
        if not close and not relative:
            if p.text not in (")", "]"):
                main.append(p)
            k += 1
            continue
        j, depth = k + 1, 1
        while j < len(pieces):
            t = pieces[j].text
            if close and t == p.text:
                depth += 1
            elif (close and t == close and not (depth := depth - 1)) or (relative and t == ","):
                break
            j += 1
        inner, inner_apart = _asides(pieces[k + 1:j])
        if any(x.kind == "M" for x in inner) and any(x.kind in "UC" for x in inner):
            apart += [inner, *inner_apart]
        else:
            main += inner
            apart += inner_apart
        k = j + 1
    return main, apart


# Returns: The clauses of a run of pieces (no asides): cut at ";", ":", dashes, the words in
#   _CLAUSE_WORDS, and a comma or join word that does not stand between two file names. A
#   change after a negation in its piece, or in the pieces before the first clause, becomes
#   "N"; a piece with no U, C or N joins the clause before it, or the first clause.
def _clauses(pieces: list[_Piece]) -> list[list[_Piece]]:
    raw: list[list[_Piece]] = [[]]
    for k, p in enumerate(pieces):
        w = p.text.lower()
        between = _mention_at(pieces, k - 1, -1) and _mention_at(pieces, k + 1, 1)
        if p.kind == "P" and (w in (";", ":", "\u2013", "\u2014", "-") or (w == "," and not between)):
            raw.append([])
            continue
        if p.kind == "W" and ((w in _JOINS and not between)
                              or (w in _CLAUSE_WORDS and not _excepts(pieces, k))):
            raw.append([])
        raw[-1].append(p)
    clauses: list[list[_Piece]] = []
    waiting: list[_Piece] = []
    for part in raw:
        # A negation that opens the sentence before its first verb still governs that verb
        # across the commas of a list: "No file under src/, supabase/ or tests/ is modified".
        # ("not only X, but also Y is modified" changes Y.)
        negated = not clauses and any(
            p.kind == "N" and not (i + 1 < len(waiting) and waiting[i + 1].text.lower() == "only")
            for i, p in enumerate(waiting))
        for i, p in enumerate(part):
            if p.kind == "W" and _NEGATION.fullmatch(p.text):
                negated = True
            elif p.kind == "C" and negated:
                part[i] = _Piece("N", p.text)
        if not any(p.kind in "UCN" for p in part):
            # "X changes, not Y": a negation with no verb of its own still keeps Y from X's.
            part = [_Piece("N", p.text) if p.kind == "W" and _NEGATION.fullmatch(p.text)
                    else p for p in part]
            (clauses[-1] if clauses else waiting).extend(part)
        elif clauses:
            clauses.append(part)
        else:
            clauses.append(waiting + part)
            waiting = []
    if waiting:
        clauses.append(waiting)
    return clauses


# Returns: The file mentions of a clause as units, by position: mentions joined only by "and",
#   "or" and fillers ("X and Y", "both X and Y") are one unit.
def _units(clause: list[_Piece]) -> list[list[int]]:
    units: list[list[int]] = []
    for i, p in enumerate(clause):
        if p.kind != "M":
            continue
        if units and all(clause[x].kind == "M" or clause[x].text.lower() in _JOINS | _FILLERS
                         for x in range(units[-1][-1] + 1, i)):
            units[-1].append(i)
        else:
            units.append([i])
    return units


# Returns: Each file mention of a clause, by position, with what governs it: "U" (promised
#   unchanged), "C" (said to change), or "" (excepted, or under a negated change). A mention
#   after an exception is excepted; one between a keeper ("keep", "leaving", "with") and the
#   unchanged phrase that follows is "U"; any other goes, with the file names joined to it by
#   "and"/"or" (_units), to the nearest U, C or N, counted in pieces that are not file
#   mentions, a tie read as "U".
def _governed(clause: list[_Piece]) -> list[tuple[int, str]]:
    verdict: dict[int, str] = {}
    for k, p in enumerate(clause):
        if p.kind == "W" and _excepts(clause, k):
            j = k + 1
            while j < len(clause) and (clause[j].kind == "M" or clause[j].text == ","
                                       or clause[j].text.lower() in _JOINS | _FILLERS
                                       | {"than", "from"}):
                if clause[j].kind == "M":
                    verdict[j] = ""
                j += 1
        elif p.kind == "W" and p.text.lower() in _KEEPERS:
            j = next((i for i in range(k + 1, len(clause)) if clause[i].kind in "UCN"), None)
            if j is not None and clause[j].kind == "U":
                for i in range(k + 1, j):
                    if clause[i].kind == "M":
                        verdict.setdefault(i, "U")
    said = [(i, p.kind) for i, p in enumerate(clause) if p.kind in "UCN"]

    # Returns: The pieces between positions a and b that are not file mentions.
    def gap(a: int, b: int) -> int:
        return sum(1 for x in range(a + 1, b) if clause[x].kind != "M")

    for unit in _units(clause):
        open_ = [i for i in unit if i not in verdict]
        if not open_ or not said:
            continue
        a, b = unit[0], unit[-1]
        _, _, kind = min(((gap(i, a) if i < a else gap(b, i)), "UCN".index(k), k)
                         for i, k in said)
        for i in open_:
            verdict[i] = "" if kind == "N" else kind
    return [(i, verdict.get(i, "")) for i, p in enumerate(clause) if p.kind == "M"]


# Returns: The part the word at k names and the position of its last word ("return type" ends
#   one later), or None. An owner word before another part ("the function name") leaves the
#   part to the word after it.
def _part_at(pieces: list[_Piece], k: int) -> tuple[str, int] | None:
    if not 0 <= k < len(pieces) or pieces[k].kind != "W":
        return None
    w = pieces[k].text.lower()
    nxt = pieces[k + 1].text.lower() if k + 1 < len(pieces) and pieces[k + 1].kind == "W" else ""
    if (w, nxt) in _TWO_WORD_PARTS:
        return _TWO_WORD_PARTS[(w, nxt)], k + 1
    if w in _PART_OWNERS and _part_at(pieces, k + 1):
        return None
    return (_PART_WORDS[w], k) if w in _PART_WORDS else None


# Returns: The code name that ends the run of "S" pieces holding position k (`pkg.parse` gives
#   "parse").
def _symbol_at(pieces: list[_Piece], k: int) -> str:
    while k + 1 < len(pieces) and pieces[k + 1].kind == "S":
        k += 1
    return pieces[k].text


# Returns: True when a plain word may be a definition's name: not a part, a whole-file word, a
#   qualifier, an owner, a preposition or a word with a role in the sentence.
def _plain_name(p: _Piece) -> bool:
    w = p.text.lower()
    return (p.kind == "W" and _IDENTIFIER.fullmatch(p.text) is not None
            and w not in _PART_WORDS and w not in _WHOLE_WORDS and w not in _QUALIFIERS
            and w not in _PART_OWNERS and w not in _OF and w not in _KEEPERS
            and w not in _CLAUSE_WORDS and w not in _JOINS and not _NEGATION.fullmatch(w))


# Returns: The function, method or class that the part at positions a..b belongs to, as the
#   sentence names it around the part: after it ("of `f`", "of the function f", "the function
#   `f`") or before it ("`f`'s parameter list", "f's name", "the `f` signature"); "" when it
#   names none (a pronoun, "the function").
def _entity_near(pieces: list[_Piece], a: int, b: int) -> str:
    j = b + 1
    if j < len(pieces) and pieces[j].text.lower() in _OF | {"to"}:
        # "to" takes a code name only: "a parameter to `f`", not "the name to remain".
        plain = pieces[j].text.lower() != "to"
        j += 1
        while j < len(pieces) and pieces[j].text.lower() in _QUALIFIERS | _PART_OWNERS:
            j += 1
        if j < len(pieces) and (pieces[j].kind == "S" or (plain and _plain_name(pieces[j]))):
            return _symbol_at(pieces, j) if pieces[j].kind == "S" else pieces[j].text
    elif j < len(pieces) and pieces[j].kind == "S":
        return _symbol_at(pieces, j)
    i = a - 1
    while i >= 0 and pieces[i].kind == "W" and pieces[i].text.lower() in _QUALIFIERS - {
            "its", "their", "this", "that", "these", "those"} | _PART_OWNERS:
        i -= 1
    if i < 0:
        return ""
    p = pieces[i]
    if p.kind == "W" and p.text.lower().endswith("'s") and len(p.text) > 2:
        return p.text[:-2]
    if p.kind == "W" and p.text.lower() == "s" and i and pieces[i - 1].kind in "SW":
        q = pieces[i - 1]
        return q.text if q.kind == "S" or _plain_name(q) else ""
    return p.text if p.kind == "S" else ""


# Returns: The first file a mention names (named files first, then files named by kind).
def _file_of(p: _Piece) -> str:
    return next(iter(sorted(p.files) or sorted(p.kinds)), "")


# Returns: The file a part at position b is said to be in ("... of `f` in a.py"): the first
#   file mention within the next pieces up to `end`, past code names, qualifiers and
#   prepositions; "".
def _file_after(pieces: list[_Piece], b: int, end: int) -> str:
    for j in range(b + 1, min(end, b + 7)):
        p = pieces[j]
        if p.kind == "M":
            return _file_of(p)
        if not (p.kind == "S" or p.text.lower() in _OF | _QUALIFIERS | _PART_OWNERS
                or _plain_name(p)):
            return ""
    return ""


# Returns: What a file mention's unchanged promise is about, given its unit (_units) in the
#   clause: ("part", part, entity) when a part of the file is named around it ("the signature
#   of `f` in a.py", "`f` in a.py", "a.py's public API", "the rest of a.py", "a.py stays
#   unchanged except for ...", "otherwise unchanged"); ("unclear", "", "") when the words leave
#   open how much of the file is meant ("a.py's layout", "the helpers in a.py", a hedge such as
#   "largely"); else ("whole", "", "").
def _scope(clause: list[_Piece], unit: list[int], hedged: bool) -> tuple[str, str, str]:
    words = [p.text.lower() for p in clause]
    j = unit[0] - 1
    if j >= 0 and words[j] == "the":
        j -= 1
    if j >= 0 and clause[j].kind == "W" and words[j] in _OF:
        entity = ""
        j -= 1
        while j >= 0 and clause[j].kind in "SW":
            w = words[j]
            if clause[j].kind == "S":
                entity = entity or clause[j].text
            elif w in _OF or w == "the":
                pass
            elif (words[j - 1] if j else "", w) in _TWO_WORD_PARTS:
                return "part", _TWO_WORD_PARTS[(words[j - 1], w)], entity or _entity_near(
                    clause, j - 1, j)
            elif w in _PART_WORDS:
                if w in ("line", "lines") and j and words[j - 1] in ("every", "all", "each"):
                    return "whole", "", ""
                return "part", _PART_WORDS[w], entity or _entity_near(clause, j, j)
            elif w in _WHOLE_WORDS:
                return "whole", "", ""
            elif entity:
                break
            elif j and (words[j - 1] in _OF or (words[j - 1] == "the" and j > 1
                                                 and words[j - 2] in _OF)):
                entity = clause[j].text
            else:
                return "unclear", "", ""
            j -= 1
        if entity:
            return "part", "entity", entity
    k = unit[-1] + 1
    owned = k < len(clause) and words[k] == "s"
    k += owned
    while k < len(clause) and clause[k].kind == "W" and words[k] in _QUALIFIERS:
        k += 1
    if k < len(clause) and clause[k].kind == "W":
        found = _part_at(clause, k) or (_part_at(clause, k + 1) if words[k] in _PART_OWNERS
                                        else None)
        if found:
            return "part", found[0], _entity_near(clause, k, found[1])
        if words[k] in _WHOLE_WORDS:
            return "whole", "", ""
    if owned:
        return "unclear", "", ""
    u = next((i for i, p in enumerate(clause) if p.kind == "U"), len(clause))
    if "otherwise" in words or any(
            clause[i].kind == "W" and (words[i] in _EXCEPT or (words[i], words[i + 1] if i + 1 <
                                       len(words) else "") in _EXCEPT_PAIRS)
            and not _excepts(clause, i) for i in range(u + 1, len(clause))):
        return "part", "rest", ""
    return ("unclear" if hedged else "whole"), "", ""


# Returns: True when a clause hedges how much stays unchanged: a word of _HEDGES, "as far as
#   possible", or a next clause "where possible", "if possible".
def _hedged(clause: list[_Piece], after: list[_Piece]) -> bool:
    words = [p.text.lower() for p in clause]
    nxt = [p.text.lower() for p in after[:3]]
    return bool(_HEDGES.intersection(words)) or "possible" in words or (
        bool(nxt) and nxt[0] in ("where", "wherever", "if", "when") and "possible" in nxt)


# What one clause says of a part: kept as it is ("U") or changed ("C"), the part (a key of
# _COVERS) and its word, the definition and the file it belongs to ("" when not named), whether
# the part kept is the existing one ("the existing tests") or the change adds ("add a test"),
# and the sentence with its number in the text.
@dataclass(frozen=True)
class _Said:
    mode: str
    part: str
    word: str
    entity: str
    file: str
    existing: bool
    adds: bool
    n: int
    sentence: str


# Returns: What a clause says of parts (_Said): the parts in what an unchanged phrase, a negated
#   change or "preserving" governs ("keep its signature unchanged", "without changing the public
#   API", "the signature of `f` in a.py stays unchanged"), or, with no part, the code names
#   there ("keep `f` unchanged"); and the part the clause's change is made to ("change `f`'s
#   parameter list", "rename `f`", "modify `f`").
def _said_in(clause: list[_Piece], n: int, sentence: str) -> list[_Said]:
    out: list[_Said] = []
    words = [p.text.lower() for p in clause]
    keep = next((i for i, p in enumerate(clause) if p.kind in "UN" or (
        p.kind == "W" and _PRESERVE.fullmatch(p.text) and not (i and _NEGATION.fullmatch(
            words[i - 1])))), None)
    if keep is not None:
        if clause[keep].kind == "U" and not re.match(r"(?:never|must|should|will|do|does)\b",
                                                     words[keep]):
            a = keep - 1
            while a >= 0 and not (clause[a].kind == "P" or words[a] in _KEEPERS | _SPAN_STOPS):
                a -= 1
            span = range(a + 1, keep)
        else:
            span = range(keep + 1, len(clause))
        k = span.start
        while k < span.stop:
            found = _part_at(clause, k)
            if found:
                part, end = found
                existing = any(words[i] in _EXISTING for i in range(max(span.start, k - 3), k))
                out.append(_Said("U", part, words[end], _entity_near(clause, k, end),
                                 _file_after(clause, end, len(clause)), existing, False, n,
                                 sentence))
                k = end
            k += 1
        if not out:
            # With no part, the code names the phrase is said of: next to it, past file names
            # and the verb's own words ("`f` in a.py must stay unchanged", "keep `f` intact").
            postfix = span.stop == keep
            for k in span:
                if clause[k].kind != "S" or (k + 1 < len(clause) and clause[k + 1].kind == "S"):
                    continue
                between = range(k + 1, keep) if postfix else range(span.start, k)
                if all(clause[i].kind in "MS" or words[i] in _AUX | _OF | _JOINS | _QUALIFIERS
                       | _PART_OWNERS or words[i] == "," for i in between):
                    out.append(_Said("U", "entity", "", _symbol_at(clause, k), _file_after(
                        clause, k, len(clause)), False, False, n, sentence))
    change = next((i for i, p in enumerate(clause) if p.kind == "C"), None)
    if change is None:
        return out
    verb = words[change]
    adds = bool(_ADDS.match(verb))
    j = change + 1
    while j < len(clause) and words[j] in _QUALIFIERS | _PART_OWNERS:
        j += 1
    if verb.startswith("renam"):
        if j < len(clause) and (clause[j].kind == "S" or _plain_name(clause[j])):
            name = _symbol_at(clause, j) if clause[j].kind == "S" else clause[j].text
            out.append(_Said("C", "name", "name", name, _file_after(clause, j, len(clause)),
                             False, adds, n, sentence))
        elif j < len(clause) and clause[j].kind == "M":
            out.append(_Said("C", "name", "name", "", _file_of(clause[j]), False, adds, n,
                             sentence))
        return out
    named, direct = "", j < len(clause) and clause[j].kind == "S"
    while j < len(clause):
        found = _part_at(clause, j)
        if found:
            part, end = found
            out.append(_Said("C", part, words[end], _entity_near(clause, j, end) or named,
                             _file_after(clause, end, len(clause)), False, adds, n, sentence))
            return out
        p, w = clause[j], words[j]
        if p.kind == "S":
            named = named or _symbol_at(clause, j)
        elif w.endswith("'s") and len(w) > 2:
            named = named or p.text[:-2]
        elif _plain_name(p) and j + 1 < len(clause) and words[j + 1] == "s":
            named = named or p.text
        elif not (p.kind == "M" or w in _QUALIFIERS | _OF | _PART_OWNERS or w == "s"):
            break
        j += 1
    if direct:
        out.append(_Said("C", "entity", "", named, _file_after(clause, change + 1, len(clause)),
                         False, adds, n, sentence))
    elif not named and j >= len(clause):
        # Said after its subject: "the return type of `f` is changed".
        for k in range(change):
            found = _part_at(clause, k)
            if found:
                out.append(_Said("C", found[0], words[found[1]], _entity_near(
                    clause, k, found[1]), _file_after(clause, found[1], change), False, adds,
                    n, sentence))
                break
    return out


# Returns: (every file mention in `text` with what governs it ("U", "C" or ""), the sentence it
#   is in and, for "U", what the promise is about (_scope); what each clause says of parts
#   (_said_in), a part with no definition or file named taken as the last one named before it
#   in its sentence ("keep its signature")), read clause by clause (_asides, _clauses).
def _promises_in(text: str, files: list[str], by_kind: list[str], repo: Path
                 ) -> tuple[list[tuple[_Piece, str, str, tuple[str, str, str]]], list[_Said]]:
    out: list[tuple[_Piece, str, str, tuple[str, str, str]]] = []
    said: list[_Said] = []
    for n, sentence in enumerate(_SENTENCE.split(text)):
        if not (_UNCHANGED.search(sentence) or _CHANGES.search(sentence)
                or _PRESERVE.search(sentence)):
            continue
        main, apart = _asides(_pieces(sentence, files, by_kind, repo))
        last = ""
        for part in (main, *apart):
            clauses = _clauses(part)
            for c, clause in enumerate(clauses):
                verdict = dict(_governed(clause))
                hedged = _hedged(clause, clauses[c + 1] if c + 1 < len(clauses) else [])
                for unit in _units(clause):
                    scope = (_scope(clause, unit, hedged)
                             if any(verdict[i] == "U" for i in unit) else ("whole", "", ""))
                    out += [(clause[i], verdict[i], sentence.strip(), scope) for i in unit]
                for s in _said_in(clause, n, sentence.strip()):
                    if not (s.entity or s.file) and last:
                        s = _Said(s.mode, s.part, s.word, last, "", s.existing, s.adds, n,
                                  s.sentence)
                    last = s.entity or last
                    said.append(s)
                last = next((_symbol_at(clause, k) for k in range(len(clause) - 1, -1, -1)
                             if clause[k].kind == "S"), last)
    return out, said


# Returns: The pairs (kept, changed) of _Said where the proposal changes a part it keeps (by
#   _COVERS) of the same definition or file: (contradictions, unclear), unclear when the two are
#   in different sentences and one of them names no definition or file to tell them apart. A
#   change that adds ("add a test") does not contradict keeping the existing part, or tests,
#   regions or behaviour; parts in a region are the same only by the same word.
def _part_conflicts(said: list[_Said]) -> tuple[list[tuple[_Said, _Said]],
                                                 list[tuple[_Said, _Said]]]:
    sure: list[tuple[_Said, _Said]] = []
    unsure: list[tuple[_Said, _Said]] = []
    for k in (s for s in said if s.mode == "U"):
        for c in (s for s in said if s.mode == "C"):
            if c.part not in _COVERS[k.part] or (c.adds and (k.existing or k.part in (
                    "tests", "region", "behaviour"))):
                continue
            if k.part == c.part == "region" and k.word.rstrip("s") != c.word.rstrip("s"):
                continue
            if k.entity and c.entity:
                same = (k.entity.lower().rsplit(".", 1)[-1] == c.entity.lower().rsplit(".", 1)[-1]
                        and not (k.file and c.file and not _same_file(k.file, c.file)))
            elif k.file and c.file and not (k.entity or c.entity):
                same = _same_file(k.file, c.file)
            elif k.n == c.n:
                same = True
            else:
                unsure.append((k, c))
                continue
            if same:
                sure.append((k, c))
    return sure, unsure


# Returns: How a _Said names its part for a reason: "the signature of `f` in a.py".
def _part_words(s: _Said) -> str:
    what = _PART_TEXT[s.part] if s.part != "region" else f"the {s.word}"
    of = f"`{s.entity}`" if s.entity else ""
    where = f" in {s.file}" if s.file else ""
    if not what:
        return (of or "the definition") + where
    return what + (f" of {of}" if of else "") + where


# Checks a loop's fixed evaluator and rubric: their files (the command's files, data,
#   correctness tests, the rubric and the files its mechanical criteria run) must be listed
#   under protected files, so no agent and no candidate can change what scores the work
#   (harness.loop.measure). With `repo`, each must also exist there and the rubric must read
#   as one.
# Returns: The problems.
def loop_input_problems(ticket: Ticket, repo: Path | None = None) -> list[TicketProblem]:
    from harness.decide.gate import canonical_path, protected_hits

    out: list[TicketProblem] = [*(_loop_inputs_present(ticket, Path(repo)) if repo else [])]
    needed = []
    if ticket.evaluator is not None:
        needed += [*ticket.evaluator.files, *ticket.evaluator.tests]
        if not ticket.evaluator.files:
            out.append(TicketProblem("evaluator_files", "the evaluator names no files: list the "
                                     "command's files under files, and under protected files"))
    if ticket.rubric:
        needed.append(ticket.rubric)
        if repo:
            needed += rubric_files(Path(repo), ticket.rubric)
    shielded = {f for f, _ in protected_hits(needed, ticket.protected_files)}
    loose = [f for f in needed if canonical_path(f) not in shielded]
    if loose:
        out.append(TicketProblem("loop_inputs_unprotected",
                                 "the evaluator's or rubric's files must be protected inputs: "
                                 + ", ".join(loose)))
    return out


# Returns: The repository files a rubric's mechanical criteria run (from each criterion's
#   `command`), safe paths that exist; [] when the rubric does not read.
def rubric_files(repo: Path, rubric: str) -> list[str]:
    import shlex

    import yaml

    try:
        data = yaml.safe_load((repo / rubric).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return []
    out: list[str] = []
    for c in (data.get("criteria") if isinstance(data, dict) else None) or []:
        try:
            words = shlex.split(str(c.get("command") or "")) if isinstance(c, dict) else []
        except ValueError:
            words = []
        out += [w for w in words if _looks_like_a_filename(w) and not unsafe_path(w)
                and (repo / w).is_file() and w not in out]
    return out


# Returns: Problems for a loop input that is not in the repository as named: an evaluator
#   without command or metric, evaluator files or the files its command runs that are
#   missing, files the command runs that are not listed, and a missing or unreadable rubric.
def _loop_inputs_present(ticket: Ticket, repo: Path) -> list[TicketProblem]:
    out: list[TicketProblem] = []

    # Returns: True when the path is unsafe or not a file under the repository.
    def missing(p: str) -> bool:
        return bool(unsafe_path(p)) or not (repo / p).is_file()

    ev = ticket.evaluator
    if ev is not None:
        if not ev.command.strip() or not ev.metric.strip():
            out.append(TicketProblem("evaluator_incomplete",
                                     "the evaluator needs both its command and the metric it "
                                     "reports"))
        # The command's own files (`python bench/evaluate.py`): in the repository.
        named = [t.strip("'\"") for t in ev.command.split()
                 if _looks_like_a_filename(t.strip("'\"")) and not t.startswith("-")]
        gone = [p for p in dict.fromkeys([*named, *ev.files, *ev.tests]) if missing(p)]
        if gone:
            out.append(TicketProblem(
                "evaluator_missing",
                "the evaluator names " + ", ".join(gone) + (" which is" if len(gone) == 1 else
                                                           " which are")
                + " not in the repository: name the evaluator the repository has, or ask the "
                "person for one; never one that does not exist"))
        loose = [p for p in named if p not in (*ev.files, *ev.tests) and not missing(p)]
        if loose:
            out.append(TicketProblem("evaluator_files",
                                     "the evaluator's command runs " + ", ".join(loose)
                                     + ": list it under the evaluator's files"))
    if ticket.rubric:
        if missing(ticket.rubric):
            out.append(TicketProblem(
                "rubric_missing",
                f"the rubric {ticket.rubric} is not in the repository: name the rubric file the "
                "repository has, or ask the person for one"))
        else:
            import yaml

            try:
                data = yaml.safe_load((repo / ticket.rubric).read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, yaml.YAMLError):
                data = None
            crit = data.get("criteria") if isinstance(data, dict) else None
            if not isinstance(crit, list) or not crit or not all(
                    isinstance(c, dict) and c.get("id") for c in crit):
                out.append(TicketProblem(
                    "rubric_unreadable",
                    f"the rubric {ticket.rubric} does not read as a rubric: YAML with a "
                    "'criteria' list, each criterion with an id"))
    return out


# Checks that protected inputs are said the same way everywhere: each exists and is a safe
#   path; none is also a file the task changes or creates; a file the proposal promises stays
#   unchanged is protected, and a file it changes, by the ticket's lists or in so many words,
#   is given no such promise. Each file mention is held to the phrase that governs it, not to
#   its whole sentence (_promises_in), so "touches only X, with Y unchanged" promises Y alone.
# Inputs: promises are the proposal's other words (its verification, its reply).
# Returns: The problems. Reads the filesystem under repo for existence only.
def protected_problems(ticket: Ticket, repo: Path, promises: str = "") -> list[TicketProblem]:
    repo = Path(repo)
    out: list[TicketProblem] = []
    protected = [p.strip().rstrip("/") for p in ticket.protected_files if p.strip()]
    for p in protected:
        why = unsafe_path(p)
        if why:
            out.append(TicketProblem("protected_path", f"protected {p} is {why}"))
        elif not (repo / p).exists():
            out.append(TicketProblem(
                "protected_exists",
                f"protected {p} does not exist; protected_files are existing inputs the task "
                "must leave unchanged"))
    changed = [*ticket.expected_files, *ticket.new_files]
    for f in changed:
        hit = next((p for p in protected if _under(f.strip(), p)), None)
        if hit:
            where = "expected_files" if f in ticket.expected_files else "new_files"
            out.append(TicketProblem(
                "protected_conflict",
                f"{f} is listed under {where} (files the task changes) but "
                + (f"{hit} is" if hit != f else "it is also")
                + " protected: it must stay unchanged. Remove it from " + where
                + "; the task may still read it"))
    text = "\n".join((ticket.problem, ticket.definition_of_done, promises or ""))
    read, said = _promises_in(text, list(dict.fromkeys(changed)), list(ticket.expected_files),
                              repo)
    said_changed: dict[str, str] = {}
    for m, kind, s, _ in read:
        if kind == "C":
            for f in m.files:
                said_changed.setdefault(f, s)
    # The files the task changes, by its lists or in so many words.
    moving = set(changed) | set(said_changed)
    promised: dict[str, str] = {}
    unprotected: dict[str, str] = {}
    kept: dict[str, str] = {}
    unclear: dict[str, str] = {}
    for mention, kind, sentence, scope in read:
        if kind != "U":
            continue
        # A part of a file the task changes ("the signature of `f` in a.py") is no promise
        # about the whole file, and words that leave open how much of it is meant are asked
        # about, not read as one. A file the task does not change is held to the whole-file
        # reading whatever the words, so it must still be protected.
        names = {f for f in moving if f in mention.files or f in mention.kinds}
        if scope[0] != "whole" and names:
            if scope[0] == "unclear":
                for f in sorted(names):
                    unclear.setdefault(f, sentence)
            continue
        for f in ticket.expected_files:
            if (f in mention.files or f in mention.kinds) and not any(
                    _under(f, p) for p in protected):
                promised.setdefault(f, sentence)
        for f in ticket.new_files:
            if f in mention.files:
                promised.setdefault(f, sentence)
        for t in sorted(mention.files):
            if (not unsafe_path(t) and (repo / t).is_file() and t not in changed
                    and not any(_under(t, p) for p in protected)):
                unprotected.setdefault(t, sentence)
            kept.setdefault(t, sentence)
    out += [TicketProblem(
        "unchanged_not_protected",
        f"the proposal promises {t} stays unchanged ({_quote(s)}) but does not list it under "
        "protected_files; list it there so the run enforces it") for t, s in unprotected.items()]
    if promised:
        files = list(promised)
        out.append(TicketProblem(
            "unchanged_but_changed",
            f"the proposal promises {', '.join(files)} "
            + ("stays" if len(files) == 1 else "stay")
            + f" unchanged ({_quote(next(iter(promised.values())))}) but lists "
            + ("it" if len(files) == 1 else "them")
            + " as files the task changes. A protected input goes under protected_files and "
            "nowhere else; a file the task changes gets no promise that it stays unchanged"))
    # The same file said to change and to stay unchanged, in the proposal's own words.
    both = [f for f in kept if f in said_changed and f not in promised]
    for f in both:
        out.append(TicketProblem(
            "unchanged_but_changed",
            f"the proposal says {f} changes ({_quote(said_changed[f])}) and that it stays "
            f"unchanged ({_quote(kept[f])}). Say one: a protected input goes under "
            "protected_files and nowhere else; a file the task changes gets no promise that it "
            "stays unchanged"))
    # A part kept and changed: "rename `f`" with "the function name remains unchanged".
    sure, unsure = _part_conflicts(said)
    for k, c in dict.fromkeys(sure):
        where = (f"and changes it in the same sentence ({_quote(k.sentence)})"
                 if k.sentence == c.sentence else
                 f"({_quote(k.sentence)}) and changes it ({_quote(c.sentence)})")
        out.append(TicketProblem(
            "unchanged_but_changed",
            f"the proposal requires {_part_words(k)} to stay unchanged {where}. Say one: keep "
            "that part as it is, or change it and drop the promise that it stays unchanged"))
    for f, s in unclear.items():
        if f not in promised and f not in both:
            out.append(TicketProblem(
                "unchanged_scope_unclear",
                f"the proposal says {f} stays unchanged ({_quote(s)}) and the task changes it; "
                "it does not say whether the whole file or which part of it stays unchanged. "
                "Say which: a file that stays unchanged as a whole is listed under "
                "protected_files and not changed; for a part, name the part and where it is "
                f"(for example \"the signature of `name` in {f} stays unchanged\")"))
    for k, c in dict.fromkeys(unsure):
        if not sure:
            out.append(TicketProblem(
                "unchanged_scope_unclear",
                f"the proposal requires {_part_words(k)} to stay unchanged ({_quote(k.sentence)}) "
                f"and changes {_part_words(c)} ({_quote(c.sentence)}) without saying of which "
                "function or file each is. Name it in both, so that the two can be told apart"))
    return out


# Returns: A sentence with whitespace collapsed, cut to 140 characters, as a repr.
def _quote(sentence: str) -> str:
    s = " ".join(sentence.split())
    return repr(s if len(s) <= 140 else s[:137] + "...")


# Wording that names no observable result: a criterion built on it cannot be
# checked by a test, a measured check or a reviewer without asking what was
# meant ("works correctly", "as expected", "user-friendly", "etc.").
_VAGUE = re.compile(
    r"\b(?:works?|working|behaves?|functions?)\s+(?:correctly|properly|well|fine|smoothly"
    r"|as\s+(?:expected|intended))\b"
    r"|\bas\s+(?:expected|intended|appropriate|needed|necessary|required)\b"
    r"|\b(?:where|when|if)\s+(?:appropriate|possible|needed|necessary|relevant)\b"
    r"|\b(?:user[- ]friendly|intuitive(?:ly)?|clean\s+code|best\s+practices?|high[- ]quality"
    r"|good\s+quality|seamless(?:ly)?)\b"
    r"|\betc\b\.?|\band\s+so\s+on\b|\bTBD\b|\bTODO\b",
    re.IGNORECASE)
# The same in the other languages Haskap's page is translated into: the planner writes the
# criteria in the person's language (read on text_words.plain).
_VAGUE_OTHER = phrases((
    "funktioniert korrekt", "funktioniert richtig", "funktioniert einwandfrei",
    "funktioniert wie erwartet", "wie erwartet", "wie vorgesehen", "benutzerfreundlich", "usw",
    "und so weiter", "fonctionne correctement", "fonctionne bien", "comme prévu",
    "comme attendu", "convivial", "intuitif", "intuitive", "et ainsi de suite",
    "funciona correctamente", "funciona bien", "como se espera", "como se esperaba",
    "fácil de usar", "y así sucesivamente", "funciona corretamente", "funciona bem",
    "como esperado", "conforme esperado", "fácil de usar", "e assim por diante", "正しく動作",
    "正常に動作", "期待通り", "期待どおり", "使いやすい", "올바르게 작동", "제대로 작동", "정상적으로 작동",
    "예상대로", "사용하기 쉬운", "등등", "正常工作", "正确运行", "正常运行", "按预期", "如预期", "符合预期",
    "用户友好", "等等", "सही ढंग से काम", "ठीक से काम", "उम्मीद के मुताबिक", "अपेक्षा के अनुसार",
    "उपयोगकर्ता के अनुकूल", "इत्यादि"))


# Checks the acceptance criteria as Haskap must give them: at least one for a task
#   that changes the repository, each a single statement long enough to say what is checked,
#   not a question, not a repeat, and naming an observable result (not "works correctly",
#   "as expected", "etc.", in English or in another language of Haskap's page: _VAGUE_OTHER).
# Returns: The problems.
def criteria_problems(ticket: Ticket, *, change: bool) -> list[TicketProblem]:
    from harness.decide.completeness import _inline_items

    out: list[TicketProblem] = []
    listed = [c for c in ticket.acceptance_criteria if isinstance(c, str)]
    if change and not any(c.strip() for c in listed):
        out.append(TicketProblem(
            "acceptance_criteria",
            "missing: list the definition of done under acceptance_criteria as separate, "
            "checkable statements, one each (AC1, AC2, ...), covering everything asked for"))
        return out
    seen: dict[str, int] = {}
    for i, raw in enumerate(listed, 1):
        text = " ".join(raw.split())
        label = f"AC{i}"
        why = ""
        several = _inline_items(text)
        if not text:
            why = "is empty"
        elif sum(len(text_words.words(w)) if text_words.is_cjk(w) else 1
                 for w in re.findall(r"\w+", text)) < 3:
            # (Chinese, Japanese and Korean, written without spaces, count as pairs of characters.)
            why = "is too short to say what is checked"
        elif text.rstrip().endswith(("?", "？")):
            why = "is a question, not a statement a test or a reviewer can check"
        elif "\n" in raw.strip() or (several and len(several[1]) > 1):
            why = ("holds several criteria; list each as its own entry")
        elif _VAGUE.search(text) or _VAGUE_OTHER.search(text_words.plain(text)):
            vague = _VAGUE.search(text) or _VAGUE_OTHER.search(text_words.plain(text))
            why = (f"says {vague.group(0).strip()!r}, which names no observable "
                   "result; state the input and the result a test or a reviewer can check")
        else:
            key = re.sub(r"\W+", " ", text.lower()).strip()
            if key in seen:
                why = f"repeats AC{seen[key]}"
            seen.setdefault(key, i)
        if why:
            out.append(TicketProblem("criterion_untestable", f"{label} {why}: {_quote(text)}"))
    return out


# Validates one ticket against its target repository; never raises for a bad ticket.
# Inputs: max_files is the gate's file limit; min_done_chars the shortest definition of done;
#   denylist the gate's denylist; promises the proposal's other words; change whether the task
#   changes the repository (a report-only task needs no files and has no diff limit).
# Returns: TicketVerdict with every problem found: new files must be safe and not exist; a
#   file may not be both existing and new; protected inputs and loop inputs are consistent;
#   files to modify exist; nothing in scope matches the denylist; a
#   change's scope is non-empty and within max_files; the definition of done is long enough;
#   backticked names referenced as existing resolve in the repository (builtins, the standard
#   library and declared new or external names excused; with files to create, an unresolved
#   name is taken as introduced). Acceptance criteria are checked separately
#   (criteria_problems, added by harness.agents.spec).
def validate(
    *, ticket: Ticket, repo: Path, max_files: int, min_done_chars: int = 20,
    denylist: Iterable[str] = (), promises: str = "", change: bool = True,
) -> TicketVerdict:
    repo = Path(repo)
    problems: list[TicketProblem] = []
    modify = list(ticket.expected_files)
    create = list(ticket.new_files)

    # --- declared new files: safe, and not already there -----------------
    for f in create:
        why = unsafe_path(f)
        if why:
            problems.append(TicketProblem("new_file_path", f"{f} is {why}"))
        elif (repo / f).exists():
            problems.append(TicketProblem(
                "new_file_exists",
                f"{f} already exists; list it under expected files to modify it, so "
                "creating it cannot overwrite what is there"))
    both = sorted(set(modify) & set(create))
    if both:
        problems.append(TicketProblem(
            "files_twice", "listed both as existing and as new: " + ", ".join(both)))

    # --- protected inputs: consistent everywhere --------------------------
    problems += protected_problems(ticket, repo, promises)
    problems += loop_input_problems(ticket, repo)

    # --- existing files to modify: they exist ----------------------------
    missing = [f for f in modify if not (repo / f).exists()]
    for f in missing:
        near = _near_existing(repo, f) if not unsafe_path(f) else ""
        problems.append(TicketProblem(
            "files_exist",
            f"{f} does not exist" + (f" (did you mean {near}?)" if near else
                                     "; if the task creates it, list it under new files")))

    creates = tuple(create)
    scope = modify + list(creates)

    # --- scope is not something agents are forbidden to touch -------------
    # The same list the gate refuses a diff on and spec_guard checks: a ticket
    # naming a denylisted path cannot be built, and saying so here costs
    # nothing, where a run would spend a full round before the gate refused.
    blocked = denylisted_paths(scope, denylist)
    if blocked:
        problems.append(
            TicketProblem(
                "scope_denylisted",
                "names paths agents may not modify: "
                + "; ".join(f"{path} matches {pattern!r}"
                            for path, pattern in blocked),
            )
        )

    # --- scope is non-empty and within limits ---------------------------
    if not change:
        pass                        # a report: nothing is built, no diff to limit
    elif not scope:
        problems.append(
            TicketProblem(
                "scope",
                "this task changes the repository but names no files to modify or create; a "
                "builder would have nowhere to start and the diff-size limits could not be "
                "checked. List them, or, if nothing in the repository is to change, propose a "
                "report-only workflow and leave them empty",
            )
        )
    elif len(scope) > max_files:
        problems.append(
            TicketProblem(
                "scope",
                f"names {len(scope)} files but the gate rejects "
                f"diffs touching more than {max_files}",
            )
        )

    # --- there is a checkable definition of done -------------------------
    done = (ticket.definition_of_done or "").strip()
    if not done:
        problems.append(
            TicketProblem("definition_of_done", "missing")
        )
    elif len(done) < min_done_chars:
        problems.append(
            TicketProblem(
                "definition_of_done",
                f"too short to be checkable ({len(done)} chars): {done!r}",
            )
        )

    # --- names referenced as existing are real ---------------------------
    declared = {n for n in (*ticket.new_symbols, *ticket.external_names)}
    declared |= {n.rsplit(".", 1)[-1] for n in declared}

    # Returns: True for a name not held to existing: one character, a builtin or stdlib name, or declared.
    def excused(name: str) -> bool:
        # A single character is a key or a variable in prose (`q` to quit),
        # not a definition a ticket can be held to.
        return (len(name) < 2 or _not_the_repos(name) or name in declared
                or name.rsplit(".", 1)[-1] in declared)

    referenced = {
        m.group(1)
        for m in _SYMBOL.finditer(f"{ticket.problem}\n{ticket.definition_of_done}")
        if m.group(1).lower() not in _NOT_SYMBOLS
        and not _looks_like_a_filename(m.group(1))
        and not excused(m.group(1))
    }
    introduces = [n for n in ticket.new_symbols]
    if referenced:
        present: set[str] = set()
        search_files = [repo / f for f in modify if (repo / f).suffix == ".py"]
        for path in search_files:
            if path.exists():
                present |= _defined_names(path)

        # Returns: The referenced names not found in `pool` (by full name or last component), sorted.
        def _missing(pool: set[str]) -> list[str]:
            return sorted(s for s in referenced
                          if s not in pool and s.rsplit(".", 1)[-1] not in pool)

        unresolved = _missing(present)
        python_here = bool(search_files) or any(
            f.endswith(".py") for f in creates) or any(True for _ in repo.glob("*.py"))
        if unresolved and python_here:
            # Only now pay for the wider look, and only for what is still
            # unresolved: a symbol that exists elsewhere in the repository is
            # a reference, not a mistake.
            unresolved = _missing(present | _repo_defined_names(repo))
        if unresolved and python_here and creates:
            # A task that creates files names what it adds: a class, its
            # methods and attributes. An unresolved name there is taken as
            # introduced, and listed so the person sees it before the run.
            # Without new files, a name that exists nowhere is a mistake.
            introduces += [n for n in unresolved if n not in introduces]
            unresolved = []
        if unresolved and python_here:
            problems.append(
                TicketProblem(
                    "symbols_exist",
                    "referenced as existing but not defined anywhere in the repository: "
                    + ", ".join(unresolved)
                    + ("; list names the task introduces under new symbols, and "
                       "third-party APIs under external names" if creates or
                       ticket.new_symbols else ""),
                )
            )

    return TicketVerdict(valid=not problems, problems=tuple(problems),
                         creates=creates, introduces=tuple(introduces))
