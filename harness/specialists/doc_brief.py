# harness/specialists/doc_brief.py
# Purpose: Builds the focused brief the Documentation role is given about the change it documents.
# Used by: harness.specialists.documentation.

# Told only the names of the changed files, the role explores instead (lists and reads
# the whole project, asks git for the change although its copy has no history, starts
# servers, fetches pages) over many requests, each of which resends the conversation.
# The brief gives it, from Haskap's frozen copy of the commit: the diff of the
# non-Markdown files the change touched (capped); the Markdown files that name a
# changed file, module, public name, dependency, setting or option (one local
# `git grep`); an index of the project's Markdown files (size and headings, not text);
# and how to work within the call, including its request bound (request_bound,
# enforced through harness.subscription.request_bounds.CALL_BOUND, set by
# documentation.run_for_build).
#
# Markdown is read only at the base revision, so a resumed run that takes up a commit
# already holding the role's Markdown composes the same text and finds the finished
# call by its words.

from __future__ import annotations

import re
from collections.abc import Callable

# The brief's first and last lines, inside the role's message
# (documentation.message), before "WHY THE DOCUMENTATION RULE APPLIES".
HEAD = "WHAT HASKAP FOUND FOR THIS CHANGE (so you need not search for it):"
END = "END OF WHAT HASKAP FOUND"
NEXT = "WHY THE DOCUMENTATION RULE APPLIES ("
NO_DIFF = "(no text diff)\n"
# What its terminal cannot do, and when it is done (against what an unguided
# call does: starting servers, fetching pages, running the tests again,
# re-reading a file after its own edit, and running a command only to end the
# call): whole lines of HOW TO WORK.
OFFLINE = ("- Your terminal has no network: it cannot fetch a web page or serve on a port (a "
           "server you start fails). Check a web application through its tests or its "
           "framework's test client. Do not fetch the pages the task or the documents cite; "
           "say in uncertainties what you could not check.\n")
WRITES = ("- Only Markdown files may be written, by the file editor or a command: a command "
          "that writes another file (a log, an output file) is refused or fails. Read a "
          "command's output where it prints it.\n")
STOP = ("- When your change is made and checked, give your answer. The file editor's reply to "
        "an edit shows the lines it changed: do not read the file whole again. A change to "
        "Markdown alone changes no test result: do not run the tests again for it. Run no "
        "command only to end the call. Haskap then checks your links, references and safe "
        "examples, and sends back once what it finds broken.\n")

DIFF_FILE_CHARS = 5000
DIFF_TOTAL_CHARS = 16000
INDEX_FILES = 40
INDEX_HEADINGS = 6
# A document that names what changed and is longer than this many lines is
# listed with its sections that name it (heading and lines), so
# the role reads those parts of it.
SECTION_LINES = 80
SECTIONS = 6
REFERENCING_FILES = 15
TERMS = 40
# A whole-file view the role's path guard refuses above this many lines
# (harness.runtime.pathguard.docs_whole_view, DOCS_VIEW_LINES): read in parts
# instead. Only tells the role; keep it equal to the guard's constant.
VIEW_LINES = 250
# The requests one call may make: 12, and 2 more for each changed file (up to 10)
# and for each document that names what changed (up to 6); never under 16 or over
# 32, and never over the run's own bound (max_iterations_per_agent).
BOUND_BASE, BOUND_MIN, BOUND_MAX = 12, 16, 32

# Folders whose Markdown is not the project's own documentation.
_NOT_PROJECT = frozenset({"node_modules", "vendor", "third_party", ".venv", "venv",
                          "site-packages", "dist", "build", ".git", ".tox", "__pycache__"})
# Names too common to say which document is about the change.
_GENERIC = frozenset({"__init__", "__main__", "main", "index", "init", "utils", "util",
                      "helpers", "test", "tests", "setup", "config", "src", "lib", "app",
                      "static", "templates", "core", "common", "types", "models", "readme",
                      "scripts", "docs", "package", "default"})
_REQ_LINE = re.compile(r"^[+-]\s*([A-Za-z0-9][A-Za-z0-9_.\-]*)\s*(?:[<>=!~;\[@ ]|$)")
_QUOTED_PKG = re.compile(r"\"(@?[A-Za-z0-9][\w.\-/]*)\"\s*:")
_PYPROJECT_PKG = re.compile(r"\"([A-Za-z0-9][\w.\-]*)\s*(?:[<>=!~;\[]|\")")
_ENV_VAR = re.compile(r"^[+-]\s*(?:export\s+)?([A-Z][A-Z0-9_]{2,})\s*=")
_OPTION = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]{2,})")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")


# Says whether a path is a Markdown file outside dependency, build and VCS folders.
def _project_doc(path: str) -> bool:
    return path.lower().endswith(".md") and not any(
        part in _NOT_PROJECT for part in path.split("/")[:-1])


# Returns a diff's added and removed lines, without the +++ / --- file lines.
def _changed_lines(diff: str) -> list[str]:
    return [ln for ln in diff.splitlines()
            if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]


# Splits `git diff` output by file.
# Returns: {b-side path: that file's diff text, from its "diff --git" line to the next}.
def split_diff(diff: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in re.split(r"(?m)^(?=diff --git )", diff):
        m = re.match(r"diff --git a/(.+?) b/(.+)\n", part)
        if m:
            out[m.group(2)] = part
    return out


# Returns the diff text for the brief: the files of order that have a diff, each cut
# to DIFF_FILE_CHARS and all to DIFF_TOTAL_CHARS (cut at a line end, with a note of the
# characters left out); files past the total are listed as not shown.
def diff_block(by_file: dict[str, str], order: list[str]) -> str:
    shown, left, used = [], [], 0
    for path in order:
        text = by_file.get(path)
        if text is None:
            continue
        if used >= DIFF_TOTAL_CHARS:
            left.append(f"- {path}: not shown ({len(text)} characters); read it in your copy")
            continue
        room = min(DIFF_FILE_CHARS, DIFF_TOTAL_CHARS - used)
        if len(text) > room:
            text = (text[:room].rsplit("\n", 1)[0] + f"\n[... {len(text) - room} more characters "
                    "of this file's diff not shown: read the file in your copy]\n")
        shown.append(text if text.endswith("\n") else text + "\n")
        used += len(text)
    return "".join(shown) + ("\n".join(left) + "\n" if left else "")


# Returns the public names a source file added, removed or changed the signature of,
# read as the rule reads them (documentation._public_python for Python top-level
# names, documentation._exports for JS/TS exports, "default" left out). [] for other
# files and for Python that does not parse on either side.
def public_names(path: str, before: str | None, after: str | None) -> list[str]:
    from harness.specialists import documentation as docs

    if path.endswith(".py"):
        a, b = docs._public_python(before), docs._public_python(after)
        if a is None or b is None:
            return []
        return sorted(set(a) ^ set(b)) + sorted(n for n in set(a) & set(b) if a[n] != b[n])
    if path.endswith((".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")):
        return sorted((docs._exports(before) ^ docs._exports(after)) - {"default"})
    return []


# Collects the words a document about the change would name, for referencing().
# Inputs: changes holds (status A/M/D, path); read(path, "base"|"head") returns a
#   file's text or None; by_file is split_diff's output. Markdown and test files
#   are skipped.
# Returns: at most TERMS terms, in order found: each file's path and name, its stem
#   and folders of four or more characters, its changed public names, packages on
#   changed dependency-manifest lines (requirements*, constraints*, Pipfile,
#   package.json, pyproject.toml), variables on changed .env-style example lines,
#   and --options on any changed line.
def terms(changes: list[tuple[str, str]], read: Callable[[str, str], str | None],
          by_file: dict[str, str], *, is_docs, is_test) -> list[str]:
    out: list[str] = []

    # Adds a stripped term once, when it has at least three characters and is not in
    # _GENERIC.
    def add(t: str) -> None:
        t = t.strip()
        if len(t) >= 3 and t not in out and t.lower() not in _GENERIC:
            out.append(t)

    for status, path in changes:
        if is_docs(path) or is_test(path):
            continue
        add(path)
        name = path.rsplit("/", 1)[-1]
        add(name)
        stem = name.split(".", 1)[0]
        if len(stem) >= 4:
            add(stem)
        for part in path.split("/")[:-1]:
            if len(part) >= 4 and not part.startswith("."):
                add(part)
        before = read(path, "base") if status != "A" else None
        after = read(path, "head") if status != "D" else None
        for n in public_names(path, before, after):
            add(n)
        lines = _changed_lines(by_file.get(path, ""))
        lower = name.lower()
        for ln in lines:
            if lower.startswith(("requirements", "constraints")) or lower == "pipfile":
                m = _REQ_LINE.match(ln)
                if m and not ln[1:].lstrip().startswith(("#", "-")):
                    add(m.group(1))
            elif lower == "package.json":
                for m in _QUOTED_PKG.finditer(ln):
                    add(m.group(1))
            elif lower == "pyproject.toml":
                for m in _PYPROJECT_PKG.finditer(ln):
                    add(m.group(1))
            if lower.startswith(".env") or lower.endswith((".env.example", ".env.sample")):
                m = _ENV_VAR.match(ln)
                if m:
                    add(m.group(1))
            for m in _OPTION.finditer(ln):
                add(m.group(1))
    return out[:TERMS]


# Finds the project's Markdown files at base that name a term (whole word, case
# sensitive), with one fixed-string `git grep` over the revision.
# Inputs: git(*args) runs git in the frozen repository and returns a CompletedProcess.
# Returns: at most REFERENCING_FILES dicts, most distinct terms first: {"path", "terms":
#   {term: up to 5 line numbers} for up to 6 terms, and "sections" (sections()) for a
#   document of more than SECTION_LINES lines}. [] when found is empty or git grep
#   fails (exit status other than 0 or 1).
# Side effects: runs git grep, and git show for each file listed.
def referencing(git: Callable[..., object], base: str, found: list[str]) -> list[dict]:
    if not found:
        return []
    args = ["grep", "-n", "-z", "-I", "-w", "-F"]
    for t in found:
        args += ["-e", t]
    proc = git(*args, base, "--", "*.md")
    if getattr(proc, "returncode", 1) not in (0, 1):
        return []
    hits: dict[str, dict[str, list[int]]] = {}
    for row in str(getattr(proc, "stdout", "") or "").splitlines():
        parts = row.split("\0", 2)
        if len(parts) != 3 or not parts[1].isdigit():
            continue
        path = parts[0].split(":", 1)[1] if parts[0].startswith(base + ":") else parts[0]
        if not _project_doc(path):
            continue
        for t in found:
            if re.search(r"(?<![\w])" + re.escape(t) + r"(?![\w])", parts[2]):
                hits.setdefault(path, {}).setdefault(t, []).append(int(parts[1]))
    ranked = sorted(hits.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    out = []
    for p, ts in ranked[:REFERENCING_FILES]:
        terms_of = {t: lines[:5] for t, lines in list(ts.items())[:6]}
        shown = git("show", f"{base}:{p}")
        text = str(getattr(shown, "stdout", "") or "") \
            if getattr(shown, "returncode", 1) == 0 else ""
        parts = sections(text, sorted({n for ls in ts.values() for n in ls})) \
            if text.count("\n") > SECTION_LINES else []
        out.append({"path": p, "terms": terms_of, **({"sections": parts} if parts else {})})
    return out


# Returns the sections of a Markdown text that hold the given line numbers, as
# {"heading", "start", "end"} without repeats and at most SECTIONS. A section runs from
# its heading (levels 1 to 6, outside code fences) to the line before the next heading
# of the same or a higher level; lines before the first heading form a section named
# "(before the first heading)".
def sections(text: str, lines: list[int]) -> list[dict]:
    marks: list[tuple[int, int, str]] = []
    fenced = False
    rows = text.splitlines()
    for n, line in enumerate(rows, 1):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        m = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if m and not fenced:
            marks.append((n, len(m.group(1)), m.group(2)[:70]))
    out: list[dict] = []
    for want in lines:
        at = [k for k, (n, _lvl, _h) in enumerate(marks) if n <= want]
        if not at:
            start, title, end = 1, "(before the first heading)", (marks[0][0] - 1 if marks
                                                                 else len(rows))
        else:
            start, lvl, title = marks[at[-1]]
            end = next((n - 1 for n, lv, _h in marks[at[-1] + 1:] if lv <= lvl), len(rows))
        part = {"heading": title, "start": start, "end": end}
        if part not in out:
            out.append(part)
    return out[:SECTIONS]


# Indexes the project's Markdown files at base with two `git grep` calls.
# Returns: (up to INDEX_FILES dicts {"path", "lines", "headings"}, shallowest paths
#   first; the total number of project Markdown files). headings holds up to
#   INDEX_HEADINGS level 1-2 headings outside code fences, or level 3 ones when the
#   file has none of level 1-2. A git failure gives an empty index.
def index(git: Callable[..., object], base: str) -> tuple[list[dict], int]:
    counts = git("grep", "-c", "-z", "", base, "--", "*.md")
    sizes: dict[str, int] = {}
    for row in str(getattr(counts, "stdout", "") or "").splitlines():
        name, _, n = row.partition("\0")
        path = name.split(":", 1)[1] if name.startswith(base + ":") else name
        if _project_doc(path) and n.isdigit():
            sizes[path] = int(n)
    marks = git("grep", "-n", "-z", "-E", r"^(#{1,3}[[:space:]]|[[:space:]]*(```|~~~))",
                base, "--", "*.md")
    heads: dict[str, list[tuple[int, str]]] = {}
    fenced: dict[str, bool] = {}
    for row in str(getattr(marks, "stdout", "") or "").splitlines():
        parts = row.split("\0", 2)
        if len(parts) != 3:
            continue
        path = parts[0].split(":", 1)[1] if parts[0].startswith(base + ":") else parts[0]
        if path not in sizes:
            continue
        if _FENCE.match(parts[2]):
            fenced[path] = not fenced.get(path, False)
            continue
        m = _HEADING.match(parts[2])
        if m and not fenced.get(path):
            heads.setdefault(path, []).append((len(m.group(1)), m.group(2)[:70]))
    order = sorted(sizes, key=lambda p: (p.count("/"), p.lower()))
    out = []
    for path in order[:INDEX_FILES]:
        hs = heads.get(path, [])
        top = [h for lvl, h in hs if lvl <= 2] or [h for _lvl, h in hs]
        out.append({"path": path, "lines": sizes[path], "headings": top[:INDEX_HEADINGS]})
    return out, len(order)


# Returns the model requests one Documentation call may make: BOUND_BASE plus 2 per
# changed file (up to 10) and per referencing document (up to 6), clamped to
# BOUND_MIN..BOUND_MAX, then to ceiling (the run's own bound) when one is given.
def request_bound(code_files: int, documents: int, ceiling: int | None = None) -> int:
    n = BOUND_BASE + 2 * min(code_files, 10) + 2 * min(documents, 6)
    n = max(BOUND_MIN, min(BOUND_MAX, n))
    return min(n, ceiling) if ceiling else n


# Returns the brief's indented line listing the sections of a long referencing
# document to read, or "" when it has none.
def section_line(ref: dict, base: str) -> str:
    parts = ref.get("sections") or []
    if not parts:
        return ""
    return (f"  {SECTIONS_SAY} {base[:12]}): "
            + "; ".join(f"\"{p['heading']}\" {p['start']}-{p['end']}" for p in parts) + "\n")


SECTIONS_SAY = "read these sections of it (lines at"


# Returns the brief text, from HEAD to END followed by a blank line: the diff, the
# referencing documents, the index, and HOW TO WORK with the request bound.
# Inputs: offline adds the OFFLINE line (the role's terminal has no network, as
#   terminal_net.mode_for says).
def compose(*, base: str, diff: str, refs: list[dict], docs: list[dict], total_docs: int,
            bound: int, offline: bool = True) -> str:
    ref_lines = "".join(
        f"- {r['path']}: " + "; ".join(
            f"{t} (line{'s' if len(ls) > 1 else ''} {', '.join(map(str, ls))})"
            for t, ls in r["terms"].items()) + "\n" + section_line(r, base) for r in refs) \
        or "- none\n"
    idx = "".join(f"- {d['path']} ({d['lines']} lines)"
                  + (": " + " | ".join(d["headings"]) if d["headings"] else "") + "\n"
                  for d in docs) or "- none\n"
    more = (f"- ... and {total_docs - len(docs)} more Markdown files\n"
            if total_docs > len(docs) else "")
    return (
        f"{HEAD}\n"
        f"THE DIFF (code and configuration files only, from {base[:12]}):\n"
        f"{diff or NO_DIFF}"
        f"DOCUMENTS THAT NAME WHAT CHANGED (Haskap searched the project's Markdown as it was at "
        f"{base[:12]}, before the change, for the changed files, names, dependencies, settings "
        f"and options):\n{ref_lines}"
        f"PROJECT DOCUMENTS (an index, not their text: lines and headings, at {base[:12]}):\n"
        f"{idx}{more}"
        "HOW TO WORK IN THIS CALL:\n"
        "- Start from the diff and the documents that name what changed. Open another document "
        "only when its headings show that it describes something the change affected. Markdown "
        "files the change itself added or changed are in your copy.\n"
        f"- Read only what you need. Read a file of more than {VIEW_LINES} lines in parts "
        f"(the file editor's view_range, at most {VIEW_LINES} lines each).\n"
        "- Your copy has no git history. A git command there fails or reads another repository, not "
        "this change. The diff above is the change.\n"
        f"{OFFLINE if offline else ''}{WRITES}"
        "- Check what you write or correct, and the commands and examples next to it. Haskap "
        "itself checks the links and file references in the Markdown files you change, and runs "
        "their examples that are safe to run.\n"
        f"{STOP}"
        "- When no document describes what changed and the change adds nothing a reader must "
        "know, change nothing: give your answer at once, with unchanged_because naming the "
        "documents you looked at.\n"
        f"- This call may make at most {bound} model requests. Plan your reads to finish well "
        "within them.\n"
        f"{END}\n\n")
