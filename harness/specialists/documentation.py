# harness/specialists/documentation.py
# Purpose: The Documentation role's part in a run: its rule, its Markdown-only copy, Haskap's checks of it.
# Used by: harness.agents.sdk_stages, harness.loop.calls, harness.specialists.doc_brief,
#   harness.ui.loop_graph, harness.decide.change_scope.

# When it runs: after a builder's change is committed and before Haskap's tests,
# checks and reviews of it, in a build whose team has the Documentation role
# (harness.agents.sdk_stages calls run_for_build). Whether it applies is decided by
# code (rule, stating RULE) on the change and the task, and recorded for every
# committed build (documentation_rule). A loop build whose contract excludes it
# (BUILD_CONTRACT) records the rule as not applying.
#
# What it may change: it works in its own copy of the commit, exported without git
# history. Its file editor and shell commands are refused writes to non-Markdown
# files by the path guard (HARNESS_DOCS_ONLY, harness.runtime.pathguard). Afterwards
# Haskap compares the copy with the commit and takes back only the *.md files it
# created, changed or removed. If it changed an existing non-Markdown file anyway,
# nothing is taken (outcome "refused"); new non-Markdown files are left out and named.
#
# What Haskap checks itself: relative links, heading anchors and inline-code file
# references in the Markdown it changed (check_markdown), and the examples in those
# files (harness.specialists.doc_examples: classified, only safe ones run, confined
# and without network; the rest checked without running where possible by
# harness.specialists.doc_checks). Broken links and references, failed safe examples
# and examples found wrong are sent back in one correction turn. The role's own
# account of what it ran (DocumentationOut.checks) is recorded as its claim only.
#
# Its family joins the candidate's contributors when its Markdown is taken
# (sdk_stages builds BuildResult.contributors from the returned Outcome). The call is
# identified by what it is given (the task, and every non-Markdown file of the commit
# by digest: inputs_digest), not by the copy's path, so a resumed run finds its finished call and work (taken_up).

from __future__ import annotations

import ast
import asyncio
import contextlib
import contextvars
import hashlib
import json
import os
import re
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path

from harness.record import events
from harness.specialists import doc_examples

RULE_ID = "documentation-rule/1"
# The rule, as the plan, the Library and the record state it.
RULE = (
    "Documentation runs on a build's change when, compared with the revision the build started "
    "from, the change (1) adds, removes or changes a public interface: a top-level function or "
    "class whose name does not start with an underscore in a non-test Python module, or an "
    "exported name in a JavaScript or TypeScript module; (2) adds a non-test source module; "
    "(3) changes setup or configuration: a dependency manifest, a build or packaging file, an "
    "environment example, a container file or a configuration file; (4) changes a command line "
    "or an entry point: a __main__ module, a cli or main module, a script under bin/ or "
    "scripts/; or (5) the task's problem, definition of done or acceptance criteria mention "
    "documentation. It does not run when the change touches only tests, private code or "
    "Markdown, when the build committed nothing, or when the task's acceptance criteria name "
    "the only files that may change and no Markdown file is among them.")

CLAUSES = {
    "public_interface": "a public interface changed",
    "new_module": "a source module was added",
    "setup_or_configuration": "setup or configuration changed",
    "command_line": "a command line or entry point changed",
    "task_asks": "the task mentions documentation",
}

SOURCE_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".rb",
                   ".java", ".kt", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".php", ".swift",
                   ".sh")
CONFIG_NAMES = frozenset({
    "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "pipfile", "pipfile.lock",
    "package.json", "cargo.toml", "go.mod", "gemfile", "makefile", "dockerfile",
    "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml", "tox.ini",
    "noxfile.py", "manage.py", "procfile", ".env.example", "env.example", ".env.sample",
})
CONFIG_SUFFIXES = (".toml", ".ini", ".cfg", ".conf", ".yaml", ".yml", ".env.example")
ENTRY_NAMES = frozenset({"__main__.py", "cli.py", "main.py", "manage.py", "cli.js", "main.js",
                         "index.js", "main.go", "main.rs"})
_DOC_WORDS = re.compile(r"\b(document(?:ation|ed|s|ing)?|docs?|readme|guides?|manual|changelog|"
                        r"usage instructions|how-?to)\b", re.IGNORECASE)
_EXPORT = re.compile(r"^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function\*?|class|const|let|var|"
                     r"interface|type|enum)?\s*([A-Za-z_$][\w$]*)?", re.MULTILINE)


# Why the Documentation role does not run on the build being made, by the
# build's own contract ("" when it may): a loop's build state that adds tests
# only (Diagnose and repair's reproduction) or records research code that is
# never shipped. Set around the build by the loop (harness.loop.calls); the
# rule is still recorded for the build, as not applying, with this reason.
BUILD_CONTRACT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "documentation_build_contract", default="")


# Says whether a path is a Markdown file (*.md, any case).
def is_docs(path: str) -> bool:
    return path.lower().endswith(".md")


# Says whether a path is a test file: under a tests/test/__tests__/spec/specs folder,
# or named test_* or *_test.py, *.test.js, *.spec.js, *.test.ts, *.spec.ts, *_test.go.
def is_test(path: str) -> bool:
    parts = path.lower().split("/")
    name = parts[-1]
    return (any(p in ("tests", "test", "__tests__", "spec", "specs") for p in parts[:-1])
            or name.startswith("test_") or name.endswith(("_test.py", ".test.js", ".spec.js",
                                                           ".test.ts", ".spec.ts", "_test.go")))


# ------------------------------------------------------------------ the rule

# The rule's verdict on one change: whether it applies, the clauses that hold (dicts
# with clause, detail and up to 20 files), the files touched, and when it does not
# apply, why (detail).
@dataclass
class RuleResult:
    applies: bool
    reasons: list[dict] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    detail: str = ""

    # Returns each clause that holds as "<clause in words>: <detail>".
    def words(self) -> list[str]:
        return [f"{CLAUSES[r['clause']]}: {r['detail']}" for r in self.reasons]


# Reads the public interface of a Python module's text.
# Returns: {name: signature} for top-level functions and classes not starting with "_"
#   (a class as its bases and its public methods and __init__ with their arguments);
#   {} for None (the file is absent); None when the text does not parse.
def _public_python(text: str | None) -> dict[str, str] | None:
    if text is None:
        return {}
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and not node.name.startswith("_"):
            out[node.name] = f"def {node.name}({ast.unparse(node.args)})"
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            methods = sorted(f"{m.name}({ast.unparse(m.args)})" for m in node.body
                             if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                             and (not m.name.startswith("_") or m.name == "__init__"))
            bases = ", ".join(ast.unparse(b) for b in node.bases)
            out[node.name] = f"class {node.name}({bases}): " + "; ".join(methods)
    return out


# Returns the names a JS/TS module exports (by a line-start regex; "default" for an
# unnamed default export).
def _exports(text: str | None) -> set[str]:
    return {m.group(1) or "default" for m in _EXPORT.finditer(text or "")}


# Describes what changed in a Python or JS/TS file's public interface between two texts.
# Returns: the added, removed and changed names (Python with new signatures, cut to
#   600 characters), or "" when nothing changed, the file is another language, or a
#   Python side does not parse.
def _interface_change(path: str, before: str | None, after: str | None) -> str:
    if path.endswith(".py"):
        a, b = _public_python(before), _public_python(after)
        if a is None or b is None:
            return ""
        added = sorted(set(b) - set(a))
        removed = sorted(set(a) - set(b))
        changed = sorted(n for n in set(a) & set(b) if a[n] != b[n])
        # The new signatures, so the role is told what changed, not only where.
        # Returns the new signature of n; a class without its methods.
        def sig(n: str) -> str:
            return b[n].split(":", 1)[0] if b[n].startswith("class ") else b[n]
        parts = ([f"added {', '.join(sig(n) for n in added)}"] if added else []) \
            + ([f"removed {', '.join(removed)}"] if removed else []) \
            + ([f"changed {', '.join(f'{n} (now {sig(n)})' for n in changed)}"] if changed
               else [])
        return "; ".join(parts)[:600]
    if path.endswith((".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")):
        a, b = _exports(before), _exports(after)
        if a == b:
            return ""
        return "; ".join(x for x in (
            f"exports added {', '.join(sorted(b - a))}" if b - a else "",
            f"exports removed {', '.join(sorted(a - b))}" if a - b else "") if x)
    return ""


# Says whether a path is setup or configuration as the rule names it: a name in
# CONFIG_NAMES or requirements*.txt anywhere; otherwise a CONFIG_SUFFIXES file not
# under .github/ or .gitlab.
def _config(path: str) -> bool:
    name = path.lower().split("/")[-1]
    if name in CONFIG_NAMES or (name.startswith("requirements") and name.endswith(".txt")):
        return True
    if path.startswith((".github/", ".gitlab")):
        return False
    return name.endswith(CONFIG_SUFFIXES)


# Says whether a path is a command line or entry point: a name in ENTRY_NAMES, or any
# file under a top-level bin/ or scripts/ folder.
def _entry(path: str) -> bool:
    parts = path.split("/")
    return parts[-1] in ENTRY_NAMES or (len(parts) > 1 and parts[0] in ("bin", "scripts"))


# Returns the documentation words (_DOC_WORDS) found in the task's problem, definition
# of done and acceptance criteria, lowercased, sorted and comma-joined; "" when none.
def task_asks(ticket) -> str:
    texts = [getattr(ticket, "problem", "") or "", getattr(ticket, "definition_of_done", "") or "",
             *(getattr(ticket, "acceptance_criteria", ()) or ())]
    found = sorted({m.group(0).lower() for t in texts for m in _DOC_WORDS.finditer(t)})
    return ", ".join(found)


# Returns the task's scope criteria as (criterion id, paths), from
# harness.decide.criteria_plan.resolve (criteria whose aspects include "scope").
# A scope criterion whose paths could not be read has an empty tuple; it still limits
# the change, and may_hold_docs reads it as allowing no Markdown file.
def task_limits(ticket) -> list[tuple[str, tuple[str, ...]]]:
    from harness.decide import criteria_plan

    return [(cid, tuple(k.get("scope_paths") or ()))
            for cid, k in criteria_plan.resolve(ticket).items()
            if "scope" in (k.get("aspects") or ())]


# Says whether path equals one of entries or lies under one (slashes trimmed).
def _under(path: str, entries: tuple[str, ...]) -> bool:
    p = path.strip().strip("/")
    return any(p == e or p.startswith(e + "/")
               for e in (str(x).strip().strip("/") for x in entries) if e)


# Says whether every scope limit allows path (True when limits is empty).
def within_limits(path: str, limits: list[tuple[str, tuple[str, ...]]]) -> bool:
    return all(_under(path, paths) for _cid, paths in limits)


# Says whether a Markdown file could change within limits: some named entry is a
# Markdown file or a folder (no suffix in its last part) that every limit allows.
# Conservative: a limit with no paths allows nothing, so the answer is then False.
def may_hold_docs(limits: list[tuple[str, tuple[str, ...]]]) -> bool:
    entries = [e.strip().strip("/") for _cid, paths in limits for e in paths]
    return any(e and (is_docs(e) or "." not in e.rsplit("/", 1)[-1])
               and within_limits(e, limits) for e in entries)


# Returns the limits in words, for example "the task limits changes to a, b (AC8)".
def limits_words(limits: list[tuple[str, tuple[str, ...]]]) -> str:
    parts = [(f"{', '.join(paths)} ({cid})" if paths else f"files it does not name ({cid})")
             for cid, paths in limits]
    return "the task limits changes to " + "; and to ".join(parts)


# Evaluates RULE on one build's change. Deterministic.
# Inputs: changes holds (status A/M/D, path) for every file touched; read(path, side)
#   returns the file's text on the "base" or "head" side, or None.
# Returns: RuleResult. Applies when a clause holds (non-test files: config, entry
#   point, a new source module, a removed source module or a public interface change;
#   or the task asks for documentation), unless the task's scope limits leave no room
#   for Markdown (then not applied, with the clauses named in detail). Otherwise not
#   applied, with why.
# Errors: through read and task_limits.
def rule(ticket, changes: list[tuple[str, str]], read) -> RuleResult:
    files = [p for _s, p in changes]
    code = [(s, p) for s, p in changes if not is_docs(p)]
    reasons: list[dict] = []

    # Records one clause that holds, with up to 20 of its files.
    def add(clause: str, detail: str, paths: list[str]) -> None:
        reasons.append({"clause": clause, "detail": detail, "files": paths[:20]})

    interface, new_mods, conf, entry = [], [], [], []
    for status, path in code:
        if is_test(path):
            continue
        if _config(path):
            conf.append(path)
            continue
        if _entry(path):
            entry.append(path)
        if not path.endswith(SOURCE_SUFFIXES):
            continue
        if status == "A":
            new_mods.append(path)
            continue
        if status == "D":
            interface.append((path, "the module was removed"))
            continue
        what = _interface_change(path, read(path, "base"), read(path, "head"))
        if what:
            interface.append((path, what))
    if interface:
        add("public_interface", "; ".join(f"{p}: {w}" for p, w in interface[:8]),
            [p for p, _w in interface])
    if new_mods:
        add("new_module", ", ".join(new_mods[:8]), new_mods)
    if conf:
        add("setup_or_configuration", ", ".join(conf[:8]), conf)
    if entry:
        add("command_line", ", ".join(entry[:8]), entry)
    asks = task_asks(ticket)
    if asks:
        add("task_asks", f"the task says: {asks}", [])
    if reasons:
        limits = task_limits(ticket)
        if limits and not may_hold_docs(limits):
            # The task's own criteria name the only files that may change and
            # no Markdown file is among them: a change the role made would
            # break the task, so it is not asked. The clauses are kept in the
            # words, so the record says the rule otherwise held.
            return RuleResult(False, [], files, (
                f"not applied: {limits_words(limits)}; otherwise the rule holds ("
                + "; ".join(f"{CLAUSES[r['clause']]}: {r['detail']}" for r in reasons) + ")"))
        return RuleResult(True, reasons, files)
    if not code:
        why = ("the change touches only Markdown" if files else "the build changed no file")
    else:
        why = ("the change touches only tests, private code or files the rule does not name "
               f"({', '.join(p for _s, p in code[:6])})")
    return RuleResult(False, [], files, why)


# ------------------------------------------------------------------ Markdown checks

_FENCE = re.compile(r"^(\s*)(`{3,}|~{3,})")
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"!?\[(?:[^\]\[]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'(][^)]*)?\)")
_REF_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+.*)?$")
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_PATHLIKE = re.compile(r"^(?:\.{1,2}/)?[\w.-]+(?:/[\w.-]+)+/?$")
_FILENAME = re.compile(r"^[\w-]+(?:\.[\w-]+)*\.(?:py|md|toml|json|ya?ml|txt|cfg|ini|sh|js|ts|"
                       r"tsx|jsx|html|css|lock|env|example)$")


# Returns a heading's anchor approximately as GitHub makes it: lowercased, markup and
# punctuation other than "-" removed, spaces as "-".
def _slug(heading: str) -> str:
    text = re.sub(r"`|\*|_{2,}|\[|\]\([^)]*\)", "", heading.strip().lower())
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


# Returns a Markdown text's anchors: heading slugs outside code fences, with repeats
# numbered "-1", "-2" as GitHub does, and every explicit <a name=...> / <a id=...>.
def _anchors(text: str) -> set[str]:
    out: set[str] = set()
    seen: dict[str, int] = {}
    fenced = False
    for line in text.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        m = re.match(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$", line)
        if m and not fenced:
            s = _slug(m.group(1))
            n = seen.get(s, 0)
            out.add(s if n == 0 else f"{s}-{n}")
            seen[s] = n + 1
        for a in re.findall(r"<a\s+(?:name|id)=[\"']([^\"']+)[\"']", line):
            out.add(a)
    return out


# Says whether path, with symlinks resolved, lies inside root (False when it cannot be
# resolved).
def _within(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


# Checks the Markdown files (relative to root) outside code fences: every link and
# reference definition without a scheme (its file must exist inside root; a heading
# anchor must exist in a Markdown target), and every inline-code token shaped like a
# path or file name (it must exist relative to root or the file, or, for a bare name,
# anywhere under root). Links with a scheme or "//" are only counted: no network.
# Missing files and symlinks among files are skipped.
# Returns: ({"checked", "external", "broken": [{file, line, target, why}]},
#   {"checked", "missing": [{file, line, target}]}), each list cut to 50.
def check_markdown(root: Path, files: list[str]) -> tuple[dict, dict]:
    root = Path(root)
    links = {"checked": 0, "broken": [], "external": 0}
    refs = {"checked": 0, "missing": []}
    texts: dict[Path, str] = {}

    # Returns a file's text, read once and cached ("" when it cannot be read).
    def text_of(p: Path) -> str:
        if p not in texts:
            try:
                texts[p] = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                texts[p] = ""
        return texts[p]

    for rel in files:
        f = root / rel
        if not f.is_file() or f.is_symlink():
            continue
        fenced = False
        for n, line in enumerate(text_of(f).splitlines(), 1):
            if _FENCE.match(line):
                fenced = not fenced
                continue
            if fenced:
                continue
            bare = _INLINE_CODE.sub("``", line)
            targets = [m.group(1) for m in _LINK.finditer(bare)]
            m = _REF_DEF.match(bare)
            if m:
                targets.append(m.group(1))
            for target in targets:
                if _SCHEME.match(target) or target.startswith("//"):
                    links["external"] += 1
                    continue
                links["checked"] += 1
                path_part, _, anchor = target.partition("#")
                path_part = path_part.split("?", 1)[0]
                dest = f if not path_part else (
                    (root / path_part.lstrip("/")) if path_part.startswith("/")
                    else f.parent / path_part)
                why = ""
                if not _within(root, dest):
                    why = "points outside the repository"
                elif not dest.exists():
                    why = "no such file"
                elif anchor and dest.is_file() and dest.suffix.lower() == ".md" \
                        and anchor.lower() not in _anchors(text_of(dest)):
                    why = f"no heading #{anchor} in {dest.relative_to(root)}"
                if why:
                    links["broken"].append({"file": rel, "line": n, "target": target, "why": why})
            for code in _INLINE_CODE.findall(line):
                token = code.strip()
                if not token or " " in token or token.startswith(("/", "-", "$", "~")) \
                        or _SCHEME.match(token) or any(c in token for c in "<>{}*?|="):
                    continue
                if not (_PATHLIKE.match(token) or _FILENAME.match(token)):
                    continue
                refs["checked"] += 1
                bare_name = token.rstrip("/")
                found = ((root / bare_name).exists() or (f.parent / bare_name).exists()
                         or ("/" not in bare_name and any(True for _ in _named(root, bare_name))))
                if not found:
                    refs["missing"].append({"file": rel, "line": n, "target": token})
    links["broken"] = links["broken"][:50]
    refs["missing"] = refs["missing"][:50]
    return links, refs


# Yields the first file or folder named name under root, then stops; yields nothing
# when there is none. .git, node_modules, __pycache__, .venv and venv are not searched.
def _named(root: Path, name: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "__pycache__",
                                                        ".venv", "venv")]
        if name in filenames or name in dirnames:
            yield Path(dirpath) / name
            return


# ------------------------------------------------------------------ the copy

# Returns {relative path: sha256} for every file under root outside .git: of its bytes,
# or of "link:" plus its target for a symlink. Generated debris (git_ops.is_generated)
# and unreadable files are left out.
def _manifest(root: Path) -> dict[str, str]:
    from harness.runtime.git_ops import is_generated

    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            p = Path(dirpath) / name
            rel = p.relative_to(root).as_posix()
            if is_generated(rel):
                continue
            try:
                data = (b"link:" + os.readlink(p).encode()) if p.is_symlink() else p.read_bytes()
            except OSError:
                continue
            out[rel] = hashlib.sha256(data).hexdigest()
    return out


# How the role's copy differs from the commit (compare()).
@dataclass
class CopyDiff:
    docs: dict[str, str]                      # Markdown path -> "created"|"updated"|"removed"
    changed_code: list[str]                   # existing files that are not Markdown, changed
    left_out: list[str]                       # new files that are not Markdown


# Compares two _manifest results. Returns: a CopyDiff with Markdown files created,
# updated or removed; existing non-Markdown files changed or removed (changed_code);
# and new non-Markdown files (left_out).
def compare(before: dict[str, str], after: dict[str, str]) -> CopyDiff:
    docs: dict[str, str] = {}
    changed: list[str] = []
    left: list[str] = []
    for p in sorted(set(before) | set(after)):
        a, b = before.get(p), after.get(p)
        if a == b:
            continue
        kind = "created" if a is None else "removed" if b is None else "updated"
        if is_docs(p):
            docs[p] = kind
        elif a is None:
            left.append(p)
        else:
            changed.append(p)
    return CopyDiff(docs, changed, left)


# Returns root/rel when writing it follows no link: no component of the path is a
# symlink, and it (or its parent when it does not exist) resolves inside root; else
# None. The builder controls its worktree, so a link there could redirect a write.
def _safe_target(root: Path, rel: str) -> Path | None:
    root = Path(root)
    cur = root
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            return None
    return cur if _within(root, cur.parent if not cur.exists() else cur) else None


# Applies the Markdown changes from the role's copy (src) to the builder's worktree
# (dest): a removed file is unlinked, others are written with O_NOFOLLOW.
# Returns: (paths taken, paths refused because _safe_target found a link).
# Errors: OSError from reading src or writing dest.
# Side effects: writes and deletes files in dest (left uncommitted).
def transfer(src: Path, dest: Path, docs: dict[str, str]) -> tuple[list[str], list[str]]:
    taken, refused = [], []
    for rel, kind in sorted(docs.items()):
        target = _safe_target(dest, rel)
        if target is None:
            refused.append(rel)
            continue
        if kind == "removed":
            with contextlib.suppress(FileNotFoundError):
                target.unlink()
            taken.append(rel)
            continue
        data = (Path(src) / rel).read_bytes()
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
                     0o644)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        taken.append(rel)
    return taken, refused


# ------------------------------------------------------------------ the call

# Returns the role's message: the task, the non-Markdown files touched (up to 80), the
# brief (doc_brief.compose), why the rule applies, where to work, the task's file
# limits when there are any, and an INPUTS line with inputs_sha, so the same change
# makes the same call and a resume can take it up. config: the run's compiled
# configuration, which may withhold the task's project context from this role.
def message(ticket, *, workspace: Path, base: str, result: RuleResult, code_files: list[str],
            inputs_sha: str, brief: str = "",
            limits: list[tuple[str, tuple[str, ...]]] | None = None, config=None) -> str:
    from harness.agents.sdk_stages import _fmt_ticket

    lines = "".join(f"- {p}\n" for p in code_files[:80])
    more = f"- ... and {len(code_files) - 80} more\n" if len(code_files) > 80 else ""
    why = "".join(f"- {w}\n" for w in result.words())
    return (
        "DOCUMENTATION FOR THIS CHANGE\n"
        # Only the project context meant for every role (no role of its own).
        f"{_fmt_ticket(ticket, '', config)}\n"
        f"THE CHANGE (code and configuration files it touched, from {base[:12]}):\n"
        f"{lines}{more}\n"
        f"{brief}"
        f"WHY THE DOCUMENTATION RULE APPLIES ({RULE_ID}):\n{why}\n"
        f"Your copy of the candidate is {workspace}. Work only inside it. Only the Markdown "
        "files (*.md) you create, change or remove there are taken into the candidate; Haskap "
        "then checks their relative links and file references itself.\n"
        + (f"THE TASK LIMITS WHICH FILES MAY CHANGE: {limits_words(limits)}. A Markdown file "
           "outside them is not taken.\n" if limits else "")
        + f"INPUTS {inputs_sha}\n")


# Returns the correction turn's text appended to the message: broken links and
# references, failed safe examples (example records), and examples found wrong without
# running them (doc_examples.wrong). Without wrong examples the text is exactly
# _correction's, and without failed or wrong ones it is the links-only text.
def correction(links: dict, refs: dict, failed: list[dict] = (), wrong: list[dict] = ()) -> str:
    said = _correction(links, refs, failed) if (failed or not wrong) else (
        "\nHASKAP CHECKED THE MARKDOWN FILES YOU CHANGED AND FOUND THESE BROKEN:\n"
        + "\n".join(_broken(links, refs)[:30]) + "\n") if _broken(links, refs) else ""
    if not wrong:
        return said
    if failed:
        said = said[:said.rindex("\nCorrect them in your copy")] + "\n"
    found = [f"- {w['file']}:{w['line']}: `{w['text'][:200]}`: {w['wrong'].get('detail', '')} "
             f"({w['wrong'].get('how', '')})" for w in wrong[:15]]
    return (said + "\nHASKAP CHECKED THESE EXAMPLES WITHOUT RUNNING THEM AND FOUND THEM WRONG:\n"
            + "\n".join(found) + "\nCorrect them in your copy (fix the example, the link or "
            "reference, or the statement; when an example is right and fails for a reason "
            "outside the documentation, say so under outside_docs), then give your whole "
            "answer again.\n")


# Returns one "- file:line: ..." line per broken link and missing file reference.
def _broken(links: dict, refs: dict) -> list[str]:
    return [f"- {b['file']}:{b['line']}: link {b['target']} ({b['why']})"
            for b in links.get("broken") or []] + [
        f"- {m['file']}:{m['line']}: `{m['target']}` is not a file in the candidate"
        for m in refs.get("missing") or []]


# Returns the correction text without wrong examples: broken links and references
# (up to 30), and failed safe examples (up to 15, output quoted through _steady).
def _correction(links: dict, refs: dict, failed: list[dict] = ()) -> str:
    items = [f"- {b['file']}:{b['line']}: link {b['target']} ({b['why']})"
             for b in links.get("broken") or []]
    items += [f"- {m['file']}:{m['line']}: `{m['target']}` is not a file in the candidate"
              for m in refs.get("missing") or []]
    if not failed:
        return ("\nHASKAP CHECKED THE MARKDOWN FILES YOU CHANGED AND FOUND THESE BROKEN:\n"
                + "\n".join(items[:30]) + "\nCorrect them in your copy (fix the link or reference, "
                "or the statement), then give your whole answer again.\n")
    said = ("\nHASKAP CHECKED THE MARKDOWN FILES YOU CHANGED AND FOUND THESE BROKEN:\n"
            + "\n".join(items[:30]) + "\n") if items else ""
    ran = [f"- {f['file']}:{f['line']}: `{f['text'][:200]}` "
           + ("did not finish in time" if f.get("exit_code") is None
              else f"exited {f['exit_code']}") + f": {_steady(f.get('excerpt') or '')}"
           for f in failed[:15]]
    return (said + "\nHASKAP RAN THE EXAMPLES THAT ARE SAFE TO RUN IN THE MARKDOWN FILES YOU "
            "CHANGED (each code block in a fresh copy of the candidate, without network) AND "
            "THESE FAILED:\n" + "\n".join(ran) + "\nCorrect them in your copy (fix the example, "
            "the link or reference, or the statement; when an example is right and fails for a "
            "reason outside the documentation, say so under outside_docs), then give your whole "
            "answer again.\n")


# Returns an example's output as the correction turn quotes it: its last four non-empty
# lines joined by " | ", durations replaced by "Ns" and hex addresses by "0x?", cut to
# 400 characters. Stable across runs, because the turn is identified by its words.
def _steady(excerpt: str) -> str:
    text = " | ".join(ln.strip() for ln in excerpt.strip().splitlines()[-4:] if ln.strip())
    text = re.sub(r"\b\d+(?:\.\d+)?m?s\b", "Ns", text)
    return re.sub(r"0x[0-9a-fA-F]+", "0x?", text)[:400]


# Returns a 20-hex-character digest of the (path, blob id) pairs of every non-Markdown
# file, so the same code with other Markdown is the same input (the commit a resume
# takes up already holds the role's Markdown).
def inputs_digest(entries: list[tuple[str, str]]) -> str:
    body = json.dumps(sorted((p, b) for p, b in entries if not is_docs(p)),
                      separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()[:20]


# Records that the documentation stage did not run for one build, and why.
# Side effects: writes a stage_skipped event (stage "document") to the audit.
def skipped(audit, ticket_id: str, round_no: int, why: str) -> None:
    from harness.models import Role

    audit.record(events.StageSkipped(ticket_id=ticket_id, round=round_no, stage="document",
                                     role=Role.DOCUMENTATION, condition=why))


# What the Documentation call came to for one build: outcome ("failed", "refused",
# "taken_up", "updated" or "unchanged"), the Markdown files taken, the model, route and
# family that answered, and (model, route) of every chain entry that worked on the call
# in order (ran): a call that moved along its chain kept the same copy, so each of them
# wrote part of the Markdown.
@dataclass
class Outcome:
    outcome: str
    files: list[str] = field(default_factory=list)
    model: str = ""
    route: str = ""
    family: str = ""
    ran: tuple[tuple[str, str], ...] = ()


# Says whether some run of the resumed run's lineage recorded a documentation_update
# for this ticket and input with examples of at least version (1: safe examples run;
# 2: the rest also checked without running). A correction call made by a build that
# did not do so would not hold them.
def _origin_ran_examples(origin_dir: Path | None, ticket_id: str, inputs_sha: str,
                         version: int = 1) -> bool:
    if origin_dir is None:
        return False
    from harness.record import lineage
    from harness.record.jsonl import read_jsonl

    # Any run of the lineage (harness.record.lineage): the input's digest
    # makes it the same documentation call wherever it was finished.
    return lineage.nearest(Path(origin_dir), lambda d: any(
        e.get("event") == "documentation_update" and e.get("ticket_id") == ticket_id
        and e.get("inputs_sha") == inputs_sha and "examples" in e
        and (e.get("examples") or {}).get("version", 1) >= version
        for e in read_jsonl(d / "audit.jsonl")))[0] is not None


# Returns the last finished ("updated" or "taken_up") documentation_update for this
# ticket and input in the nearest run of the resumed run's lineage, or None.
def _origin_update(origin_dir: Path | None, ticket_id: str, inputs_sha: str) -> dict | None:
    if origin_dir is None:
        return None
    from harness.record import lineage
    from harness.record.jsonl import read_jsonl

    # Returns the last finished documentation_update for this input in run d, or None.
    def found(d: Path) -> dict | None:
        rows = [e for e in read_jsonl(d / "audit.jsonl")
                if e.get("event") == "documentation_update" and e.get("ticket_id") == ticket_id
                and e.get("inputs_sha") == inputs_sha
                and e.get("outcome") in ("updated", "taken_up")]
        return rows[-1] if rows else None

    # The nearest run of the lineage that finished it (harness.record.lineage).
    return lineage.nearest(Path(origin_dir), found)[1]


# Builds the doc_brief brief for the change and the call's request bound, reading the
# frozen repository: the diff of the non-Markdown files (tests last) and the base's
# Markdown only, so a resume composes the same words.
# Returns: (brief text, request bound; capped by config.max_iterations_per_agent).
# Side effects: runs git in the frozen repository.
def _brief(frozen: Path, base: str, sha: str, changes: list[tuple[str, str]],
           code_files: list[str], read, config) -> tuple[str, int]:
    from harness.runtime import host_git, terminal_net
    from harness.specialists import doc_brief

    # Runs git with args in the frozen repository; returns host_git.run's result.
    def git(*args):
        return host_git.run(frozen, *args)

    order = sorted(code_files, key=lambda p: (is_test(p), p))
    proc = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color", "-U3",
               base, sha, "--", *order) if order else None
    by_file = doc_brief.split_diff(proc.stdout if proc is not None and proc.returncode == 0
                                   else "")
    found = doc_brief.terms(changes, read, by_file, is_docs=is_docs, is_test=is_test)
    refs = doc_brief.referencing(git, base, found)
    docs, total = doc_brief.index(git, base)
    ceiling = int(getattr(config, "max_iterations_per_agent", 0) or 0) or None
    bound = doc_brief.request_bound(len(code_files), len(refs), ceiling)
    return doc_brief.compose(base=base, diff=doc_brief.diff_block(by_file, order), refs=refs,
                             docs=docs, total_docs=total, bound=bound,
                             offline=terminal_net.mode_for("documentation") == terminal_net.NONE
                             ), bound


# Says whether exc (possibly nested) is a RequestBoundReached for the documentation
# role. Such a stop is treated as a failed call (nothing taken, the build goes on)
# rather than pausing the run for an advisory role.
def _at_own_bound(exc: BaseException) -> bool:
    from harness.record.budget import find_budget_error
    from harness.subscription.plan_role import RequestBoundReached

    stop = find_budget_error(exc)
    return isinstance(stop, RequestBoundReached) and stop.role == "documentation"


# Returns the failure detail for a call stopped at its request bound: the bound plus
# requests a person added (request_bounds.added()). exc is not used.
def _bound_words(exc: BaseException, bound: int) -> str:
    from harness.subscription import request_bounds

    n = bound + request_bounds.added()
    return (f"it used all {n} model requests one Documentation call may make for this change "
            "without finishing; none of its work was taken")


# Runs the Documentation stage for one committed build.
# Freezes the builder's commit sha (on branch of repo, from base) into a repository
# only Haskap writes, evaluates the rule there and records it. When it applies: exports
# the commit to a copy, asks the role once (with the brief and its request bound set
# in CALL_BOUND, and doc_tools.ACTIVE set), checks the Markdown it changed and its
# examples, sends back one correction turn when something is broken, then copies the
# changed Markdown within the task's limits into worktree, uncommitted (the build
# commits it with the candidate).
# Inputs: traced is the stage's call function; origin_dir is the run being resumed, if
#   any; contract (BUILD_CONTRACT) makes the rule not apply, with that reason.
# Returns: None when the rule does not apply (a stage_skipped is recorded); else an
#   Outcome: failed (no answer), refused (it changed a non-Markdown file), taken_up
#   (a resumed run's finished work), updated or unchanged.
# Errors: re-raises a budget stop other than its own request bound (BudgetExceeded,
#   found by find_budget_error), PlanPaused and ContinuityRefused from either call;
#   any other error of the first call becomes a failed outcome, of the correction call
#   is ignored. GitError through git_ops.freeze; others through git_ops.export_tree,
#   doc_examples.check and transfer. Cancellation stops running examples.
# Side effects: writes documentation_rule, stage_skipped and documentation_update
#   events; creates <worktree name>.docs-base (frozen repository) and <worktree
#   name>.docs (the copy) under worktree_root; the copy is deleted only after an
#   updated or unchanged outcome. Makes model calls and confined example runs;
#   writes Markdown into worktree.
async def run_for_build(*, member, traced, audit, ticket, repo: Path, branch: str, sha: str,
                        base: str, worktree: Path, worktree_root: Path, round_no: int,
                        candidate_id: str, builder_id: str, origin_dir: Path | None = None,
                        config=None, config_path=None, contract: str = "") -> Outcome | None:
    from harness.agents import chain as chain_mod
    from harness.agents.schemas import DocumentationOut
    from harness.models import Role
    from harness.record.budget import find_budget_error
    from harness.review.families import model_family
    from harness.runtime import git_ops, host_git
    from harness.subscription import request_bounds

    # The commit, fetched into a repository only Haskap writes (git_ops.freeze):
    # everything below reads that, never the builder's worktree.
    frozen = git_ops.freeze(repo=repo, branch=branch, expect=sha,
                            dest=Path(worktree_root) / f"{Path(worktree).name}.docs-base")

    # Returns a file's text at base ("base") or at sha (any other side) from the frozen
    # repository; None when git show fails.
    def read(path: str, side: str) -> str | None:
        rev = base if side == "base" else sha
        proc = host_git.run(frozen, "show", f"{rev}:{path}")
        return proc.stdout if proc.returncode == 0 else None

    proc = host_git.run(frozen, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                        "--name-status", base, sha)
    changes = [(ln.split("\t", 1)[0][:1], ln.split("\t", 1)[1])
               for ln in proc.stdout.splitlines() if "\t" in ln] if proc.returncode == 0 else []
    # A build whose contract is not the candidate's change (a reproduction:
    # tests only) is never documented, whatever the change or the task says.
    result = (RuleResult(False, [], [p for _s, p in changes], contract) if contract
              else rule(ticket, changes, read))
    audit.record(events.DocumentationRule(
        ticket_id=ticket.id, round=round_no, candidate_id=candidate_id, builder_id=builder_id,
        rule=RULE_ID, applies=result.applies, reasons=result.reasons, base_ref=base,
        files=result.files[:200], detail=result.detail))
    if not result.applies:
        skipped(audit, ticket.id, round_no, f"not on this build: {contract}" if contract
                else result.detail if result.detail.startswith("not applied: ")
                else f"the documentation rule does not hold: {result.detail}")
        return None
    # The rule applies and some Markdown file may change within the task's
    # limits: the role is told them, and only Markdown within them is taken.
    limits = task_limits(ticket)
    # Checked (GitError, as export_tree below raises): a failed listing would record the
    # digest of no inputs as the role's inputs.
    blobs = host_git.out(frozen, "ls-tree", "-r", sha)
    entries = [(ln.split("\t", 1)[1], ln.split()[2]) for ln in blobs.splitlines()
               if "\t" in ln]
    inputs_sha = inputs_digest(entries)
    copy = Path(worktree_root) / f"{Path(worktree).name}.docs"
    git_ops.export_tree(frozen, sha, copy)
    before = _manifest(copy)
    code_files = [p for _s, p in changes if not is_docs(p)]
    brief, bound = _brief(frozen, base, sha, changes, code_files, read, config)
    text = message(ticket, workspace=copy, base=base, result=result, code_files=code_files,
                   inputs_sha=inputs_sha, brief=brief, limits=limits, config=config)
    used: list = []
    replayed: list = []
    tok = chain_mod.CURRENT_AGENT.set(chain_mod.ROLE_AGENTS["documentation"])
    # Its requests per call, in proportion to the change (doc_brief.request_bound).
    bound_tok = request_bounds.CALL_BOUND.set((Role.DOCUMENTATION.value, bound))
    # On a plan route: no second whole read of a file it has, and terminal
    # output without repeated noise (doc_tools).
    from harness.specialists import doc_tools

    tools_tok = doc_tools.ACTIVE.set(True)

    # Makes one Documentation call on the role's copy through traced, answered as
    # DocumentationOut. Returns traced's result, (answer or None, conversation).
    async def ask(msg: str):
        return await traced(stage="document", role=Role.DOCUMENTATION, spec=member.model,
                            message=msg, response_schema=DocumentationOut,
                            config=config, config_path=config_path, workspace=copy, usage_id=f"documentation-{candidate_id}-r{round_no}",
                            candidate_id=candidate_id, round=round_no, entries_used=used,
                            replayed_sink=replayed)

    out = None
    corrected = False
    sent_back: list[dict] = []
    error = ""
    examples: dict = {}
    held_back = False
    stop = threading.Event()

    # Runs doc_examples.check on the copy for files in a worker thread.
    # Returns: its examples record. Errors: on cancellation sets stop (so the checks
    #   end) and re-raises CancelledError.
    async def run_examples(files: list[str]) -> dict:
        # Safe examples only, each block in a fresh scratch copy of the role's
        # copy, confined and without network (harness.specialists.doc_examples);
        # off the event loop, so other builders go on meanwhile.
        try:
            return await asyncio.to_thread(doc_examples.check, copy, files, stop=stop)
        except asyncio.CancelledError:
            stop.set()
            raise

    try:
        try:
            out, _conv = await ask(text)
        except Exception as exc:
            if _at_own_bound(exc):
                error = _bound_words(exc, bound)
            elif find_budget_error(exc) is not None or type(exc).__name__ in (
                    "PlanPaused", "ContinuityRefused"):
                raise
            else:
                error = f"{type(exc).__name__}: {exc}"[:300]
        diff = compare(before, _manifest(copy))
        changed = [p for p, k in diff.docs.items() if k != "removed"]
        links, refs = check_markdown(copy, changed)
        if out is not None and not diff.changed_code:
            examples = await run_examples(changed)
        failed = doc_examples.failures(examples)
        wrong = doc_examples.wrong(examples)
        # A call taken up from a run whose build did not run examples: its
        # correction call, if any, did not hold them; asking one now would be
        # a new request for finished work. Its examples are recorded only.
        # The same for examples found wrong without running them.
        if failed and replayed and not _origin_ran_examples(origin_dir, ticket.id, inputs_sha):
            failed, wrong, held_back = [], [], True
        if wrong and replayed and not _origin_ran_examples(origin_dir, ticket.id, inputs_sha, 2):
            wrong, held_back = [], True
        if out is not None and not diff.changed_code and (links["broken"] or refs["missing"]
                                                          or failed or wrong):
            # One turn to correct what Haskap's own checks found broken.
            corrected = True
            sent_back = [*links["broken"], *({**m, "why": "not a file in the candidate"}
                                             for m in refs["missing"]),
                         *({"file": f["file"], "line": f["line"], "target": f["text"][:200],
                            "check": "example",
                            "why": ("did not finish in time" if f.get("exit_code") is None
                                    else f"exited {f['exit_code']}")} for f in failed),
                         *({"file": w["file"], "line": w["line"], "target": w["text"][:200],
                            "check": "example_" + w["wrong"]["check"],
                            "why": w["wrong"].get("detail", "")} for w in wrong)][:30]
            try:
                again, _conv = await ask(text + correction(links, refs, failed, wrong))
                out = again if again is not None else out
            except Exception as exc:
                if not _at_own_bound(exc) and (find_budget_error(exc) is not None or type(
                        exc).__name__ in ("PlanPaused", "ContinuityRefused")):
                    raise
            diff = compare(before, _manifest(copy))
            changed = [p for p, k in diff.docs.items() if k != "removed"]
            links, refs = check_markdown(copy, changed)
            if not diff.changed_code:
                examples = await run_examples(changed)
    finally:
        doc_tools.ACTIVE.reset(tools_tok)
        request_bounds.CALL_BOUND.reset(bound_tok)
        chain_mod.CURRENT_AGENT.reset(tok)
    if held_back:
        examples = {**examples, "not_sent_back": (
            "the call taken up was made before Haskap ran examples, or checked them without "
            "running them, so a failed or wrong one was not sent back")}
    last = used[-1] if used else None
    model = last.model if last is not None else getattr(member.model, "model", "")
    route = last.route if last is not None else ""
    family = model_family(model) if model else ""
    ran = tuple(dict.fromkeys((e.model, e.route) for e in used if getattr(e, "model", "")))
    account = out.model_dump(mode="json") if out is not None else {}
    common = {"ticket_id": ticket.id, "round": round_no, "candidate_id": candidate_id,
              "builder_id": builder_id, "model": model, "route": route, "family": family,
              "account": account, "links": links, "references": refs, "corrected": corrected,
              "sent_back": sent_back, "inputs_sha": inputs_sha, "examples": examples}
    if out is None:
        audit.record(events.DocumentationUpdate(outcome="failed", detail=error or "no answer",
                                                **common))
        return Outcome("failed", model=model, route=route, family=family)
    if diff.changed_code:
        audit.record(events.DocumentationUpdate(
            outcome="refused", refused_files=diff.changed_code[:50],
            detail=("it changed files that are not Markdown, so none of its work was taken: "
                    + ", ".join(diff.changed_code[:8])), **common))
        return Outcome("refused", model=model, route=route, family=family)
    outside = [p for p in diff.docs if not within_limits(p, limits)] if limits else []
    taken, unsafe = transfer(copy, Path(worktree),
                             {p: k for p, k in diff.docs.items() if p not in outside})
    left = ("; new files that are not Markdown were left out: " + ", ".join(diff.left_out[:8])
            if diff.left_out else "")
    if outside and taken:
        left += f"; not taken, as {limits_words(limits)}: {', '.join(outside[:8])}"
    if unsafe:
        left += "; not written because the path is a link in the builder's copy: " + \
            ", ".join(unsafe[:8])
    if not taken and replayed:
        prior = _origin_update(origin_dir, ticket.id, inputs_sha)
        if prior is not None:
            audit.record(events.DocumentationUpdate(
                outcome="taken_up", files=list(prior.get("files") or []),
                detail=(f"finished in {Path(origin_dir).name}: its Markdown is in the commit "
                        "taken up from there; its answer is taken up and nothing was asked "
                        "again") + left, **common))
            return Outcome("taken_up", list(prior.get("files") or []), model, route, family,
                           ran)
    audit.record(events.DocumentationUpdate(
        outcome="updated" if taken else "unchanged", files=taken,
        detail=("" if taken else
                (f"not applied: {limits_words(limits)}; its change to "
                 f"{', '.join(outside[:8])} was not taken") if outside else
                (out.unchanged_because or "it changed no Markdown file")) + left,
        **common))
    shutil.rmtree(copy, ignore_errors=True)
    return Outcome("updated" if taken else "unchanged", taken, model, route, family, ran)
