# harness/runtime/pathguard.py
# Purpose: The agents' PreToolUse hook: refuses tool calls that would read secrets, escape a sandbox or change a protected or denylisted path.
# Used by: run by file path as a PreToolUse hook process, configured by harness.agents.roles.pathguard_hooks
#   (the SDK's hook executor, also through harness.subscription.tool_server); harness.agents.roles
#   imports it only for its file path.
# PreToolUse hook that judges an agent's tool call before it runs. The SDK's hook
# executor starts it as a command (`<python> <this file>`, with its settings in
# HARNESS_* variables: harness.agents.roles.pathguard_hooks), never as python -m;
# it reads the HookEvent JSON on stdin, prints {"decision": "allow"|"deny", ...} and
# exits 2 to block, so both of the SDK's blocking paths agree.
# Order of judgement (_decide): a malformed event, or a missing HARNESS_CONFIG, is
# denied; so is a command line longer than _MAX_COMMAND; the web tools are allowed
# unjudged (their input names pages, not files);
# for a read-only role, any tool but the file editor, the archive and records
# readers, think, finish and delegate, and any command but view, is denied; for a
# reviewer, any path operand that lands outside HARNESS_SANDBOX_ROOT; for the
# Documentation role, a change to a non-Markdown file in the workspace, or an
# oversized view; a change to a protected input (HARNESS_PROTECTED); then the gate
# configuration: a file-editor view or archive read is checked against secret_paths
# only, and every other call against denylist_paths for every path it mentions, read
# or write alike (attribute access such as os.environ, and a URL that names another
# machine, are not paths: _pathy). Every decision but the malformed-event one and
# main's denial of an exception is appended to HARNESS_HOOK_LOG.
# This hook is defence in depth, not the guarantee. The SDK's command-hook executor
# fails open: a hook that times out, cannot start, exits other than 2 or prints no
# deny is an allow. main denies on any exception, but a timeout (20 s in
# pathguard_hooks) or a missing interpreter still allows. The judgement is textual
# (what a command line names), so a program that computes a path is not seen, nor a
# change of directory made by a shell function, alias or trap the session defined.
# harness.decide.gate re-checks the denylist against the final diff, protected_fs
# mounts protected inputs read-only, and the sandbox and confinement bound what any
# program can reach.

from __future__ import annotations

import glob
import json
import os
import re
import shlex
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

# This module is invoked by absolute file path, not as `-m harness.runtime.pathguard`,
# and the SDK runs it with cwd set to the agent's workspace. Neither the repo
# root nor an installed distribution is guaranteed to be on sys.path there,
# and an import failure exits 1, which the SDK reads as "allowed": the guard
# would fail open silently.
#
# So the import path is bootstrapped from this file's own location. It depends
# on nothing but the file existing, which is the only precondition that cannot
# fail silently the way venv state and PYTHONPATH can.
# Walk up until the directory *containing* the `harness` package is found,
# rather than counting parents: a fixed `.parent.parent` encodes this file's
# depth inside the package and would break silently if the module moved. This
# depends on the package layout only through its name.
_HERE = Path(__file__).resolve()
_REPO_ROOT = _HERE.parent.parent          # fallback; unused while a parent is named harness
for _candidate in _HERE.parents:
    if _candidate.name == "harness":
        _REPO_ROOT = _candidate.parent
        break

if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from harness.config import load_config
from harness.decide.gate import denylisted_paths

_CONFIG_ENV = "HARNESS_CONFIG"
# Set for roles whose workspace is a sealed sandbox (reviewers). Any path that
# resolves outside it is denied outright, before the denylist is consulted.
_SANDBOX_ENV = "HARNESS_SANDBOX_ROOT"
# The task's protected inputs (``Ticket.protected_files``), as a JSON list of
# paths relative to the agent's workspace: files or folders no tool may change
# in this run. The gate refuses a candidate that changed one whatever happened
# here; this stops the agent's own tools first.
_PROTECTED_ENV = "HARNESS_PROTECTED"
# Set for a role that may read its sandbox and nothing else. FileEditorTool is
# one tool carrying `view`, `create`, `str_replace`, `insert` and `undo_edit`,
# so "read-only" cannot be granted by withholding a tool: it has to be
# enforced per command, here, where the decision is already being made.
_READONLY_ENV = "HARNESS_READ_ONLY"
_READING_COMMANDS = frozenset({"view"})
# Set for a role that may change Markdown files and nothing else (the
# Documentation role, harness.models.DOCS_ONLY_ROLES): a write to any other
# path in its workspace is denied (``docs_only_writes``).
_DOCS_ONLY_ENV = "HARNESS_DOCS_ONLY"
# The archive reader's model-facing name: every command of it reads.
ARCHIVE_TOOL_NAME = "inspect_archive"
# The run-scoped records tool (harness.context.records_tool): read-only, and
# scoped by the supervisor that serves it to this run and its lineage, so it
# opens no path a guard here could judge. Offered only to roles whose profile
# lists it.
RECORDS_TOOL_NAME = "run_records"
# The Task Planner's project context tool (harness.context.project_context_tool): read-only
# and local, answered from the project's index by the supervisor of the turn's sandbox
# (harness.runtime.record_scope), so it opens no path either; its query is words, never a
# path to judge.
PROJECT_CONTEXT_TOOL_NAME = "project_context"
# The CAD Reviewer's 3D tool (harness.agents.cad_view_tool): views and measures a checked copy of
# the candidate's export in confined processes, and has no write operation; its arguments name
# views, parts and measurements, never a path.
CAD_VIEW_TOOL_NAME = "haskap_cad_view"
# The CAD reference tool (harness.agents.cad_reference_tool): reads only the CAD tools' own
# reference index; its query and entry id are words looked up there, never a path.
CAD_REFERENCE_TOOL_NAME = "haskap_cad_reference"
# The developer tools that only read (harness.agents.dev_tools): code_search and git_history
# change nothing; only their path names a place, judged as a read, and their other fields
# (a pattern, a commit) are never paths.
DEV_READ_TOOL_NAMES = frozenset({"code_search", "git_history"})
# The Documents tools (harness.agents.document_tools): read_document and query_data only read
# the files their path (and each source's path) names, judged as reads; make_chart writes the
# one file its path names, judged as a write. Their other fields (SQL, labels, data) are
# never paths.
DOC_READ_TOOL_NAMES = frozenset({"read_document", "query_data"})
CHART_TOOL_NAME = "make_chart"
# Append-only record of every hook invocation. `harness.decide.postrun` asserts that
# every role which made tool calls also produced hook records under its
# conversation id: a guard that stops running must fail a run rather than
# disappear.
_HOOK_LOG_ENV = "HARNESS_HOOK_LOG"
# The run the log belongs to. Every artifact carries its run id on every line;
# the hook runs as a subprocess, so it is told rather than inferring it from
# the log's path.
_RUN_ID_ENV = "HARNESS_RUN_ID"
# The role whose tool call this is, told the same way: the conversation id
# joins a record to its span, and the role says whose it was without that
# join.
_ROLE_ENV = "HARNESS_ROLE"

# Path-ish tokens inside a shell command line.
_PATHY = re.compile(r"[A-Za-z0-9_./\\-]*[/\\][A-Za-z0-9_./\\-]+|\.[A-Za-z0-9_-]+")
# _PATHY's matches, found in linear time: _PATHY itself backtracks over a long run of
# path characters with no separator (quadratic), and a guard that runs out of time allows
# the call. A run of path characters holding a separator with something after it is one
# match (_PATHY's first branch, from the run's start to its end); any other run gives its
# dot-words (the second branch).
_PATH_RUN = re.compile(r"[A-Za-z0-9_./\\-]+")
_SEPARATED = re.compile(r"[/\\][A-Za-z0-9_./\\-]")
_DOT_WORD = re.compile(r"\.[A-Za-z0-9_-]+")

# A separator-free run written as attribute access: an identifier, then ".identifier" once
# or more (os.environ, self.key, os.environ.get).
_ATTRIBUTE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
_IDENTIFIER_CHAR = re.compile(r"[A-Za-z0-9_]")

# A URL: a scheme that does not continue a path or a word (./https://x is a folder
# "https:"), "://", then only characters a URL carries and shell syntax does not (no
# space, quote, backslash or any of ;&|<>(){}[],*!$`).
_URL = re.compile(r"(?<![A-Za-z0-9_+.:/\\-])([A-Za-z][A-Za-z0-9+.\-]*)://"
                  r"[A-Za-z0-9][A-Za-z0-9._~:/?#@%+=\-]*")
# The schemes whose URLs name another machine. file: and every other scheme stay judged.
_NETWORK_SCHEMES = frozenset({"http", "https", "ws", "wss", "ftp", "ftps", "git", "ssh"})

# How _candidate_paths reads a string, by the tool_input field it came from: the
# terminal's "command" as shell text; these fields as text that no program is given as
# a file name (free text, and the content the file editor writes, whose own path is
# judged on its own); every other field strictly.
_TEXT_FIELDS = ("message", "thought", "task_list", "file_text", "old_str", "new_str")


# Whether name, joined to root (default: this process's cwd), exists. False on OSError
# or ValueError.
def _exists_under(root: Path | None, name: str) -> bool:
    try:
        return ((root or Path(".")) / name).exists()
    except (OSError, ValueError):
        return False


# text with each URL that names another machine replaced by as many spaces.
# A URL is kept when a part of its scheme ("git+https" has two) is not in
# _NETWORK_SCHEMES, when it has a ".." segment, or when a folder "<scheme>:" exists under
# root: then a program given it as a file name could open a path of the workspace.
def _without_urls(text: str, root: Path | None) -> str:
    # The replacement for one URL match.
    def _blank(m: re.Match) -> str:
        url, scheme = m.group(0), m.group(1)
        if not set(scheme.lower().split("+")) <= _NETWORK_SCHEMES:
            return url
        if ".." in url.split("/") or _exists_under(root, scheme + ":"):
            return url
        return " " * len(url)

    return _URL.sub(_blank, text)


# Whether the separator-free run text[start:end] is attribute access in code rather than a
# file name, so that its dot-words are not candidates (`.environ` of os.environ).
# Inputs: mode is "command" or "text" (see _TEXT_FIELDS); root the workspace.
# Returns: False unless the run, without trailing full stops, is _ATTRIBUTE-shaped and
#   does not exist under root. Then,
#   in a command, True only when "(" follows it (cache.key()) or it opens a call's
#   arguments ("(" after an identifier character: print(os.environ)); in text, True
#   unless it is quoted on its own ('server.key').
# Why a command cannot hide a file this way: after an identifier character, a dot-word
# can match only a "*.<suffix>" pattern, and only when the path ends where the run ends,
# which a following "(" rules out. The shell opens no file for either call shape: `name(`
# is a syntax error or a function definition, and an extended glob's "(" follows one of
# ?*+@!, never an identifier character. Nothing else counts in a command, since a command
# can hand any word to a shell (`bash -c "cat server.key; ls"`), and "[" is a glob
# (`server.ke[y]`).
def _reads_as_attribute(text: str, start: int, end: int, mode: str,
                        root: Path | None) -> bool:
    # A sentence's full stop is not part of the name (self.key.).
    run = text[start:end].rstrip(".")
    end = start + len(run)
    if not _ATTRIBUTE.fullmatch(run) or _exists_under(root, run):
        return False
    before = text[start - 1] if start else ""
    after = text[end] if end < len(text) else ""
    if after == "(":
        return True
    if before == "(" and start >= 2 and _IDENTIFIER_CHAR.match(text[start - 2]):
        return True
    if mode == "text":
        return not (before in ("'", '"') and after == before)
    return False


# The substrings of text _PATHY would match, in order (see _PATH_RUN).
# Inputs: mode "strict" (the default) keeps every match. "command" and "text" (see
#   _TEXT_FIELDS) first drop the URLs that name another machine (_without_urls) and then
#   the dot-words of a run that reads as attribute access (_reads_as_attribute).
#   root is the workspace (default: this process's cwd).
def _pathy(text: str, mode: str = "strict", root: Path | None = None) -> list[str]:
    if mode != "strict":
        text = _without_urls(text, root)
    out: list[str] = []
    for run in _PATH_RUN.finditer(text):
        s = run.group(0)
        if _SEPARATED.search(s):
            out.append(s)
        elif mode == "strict" or not _reads_as_attribute(text, run.start(), run.end(),
                                                         mode, root):
            out.extend(m.group(0) for m in _DOT_WORD.finditer(s))
    return out


# Every string in a nested tool_input structure (dicts and lists), depth first.
def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


# How long a command line the guard reads; a longer one is refused (_decide), not skipped.
# Reading one takes time (shlex, several passes), and a guard that runs out of time
# (20 s, harness.agents.roles.pathguard_hooks) allows the call.
_MAX_COMMAND = 200_000


# Collects every path the tool call might name, for the denylist and secret checks.
# Inputs: working_dir is the agent's workspace (default: this process's cwd).
# Returns: Normalised forms (_normalise_all) of: each whitespace-free string that
#   contains "/" or starts with "." (unless, outside a strictly read field, it is a URL
#   naming another machine); every path-like substring (_pathy) of each string, read by
#   its field (_TEXT_FIELDS); and every redirection target of the command line
#   (_placed_commands); each candidate once. A string longer than 4096 characters is
#   skipped whole (file content, such as a file editor's file_text), except the command
#   line, which is read whatever its length (_decide refuses one longer than _MAX_COMMAND
#   first).
def _candidate_paths(tool_input: dict, working_dir: str | None) -> list[str]:
    candidates: list[str] = []
    root = Path(working_dir or ".").resolve()
    command = tool_input.get("command")

    for key, value in tool_input.items():
        mode = ("command" if key == "command" else "text" if key in _TEXT_FIELDS
                else "strict")
        for raw in _strings(value):
            raw = raw.strip()
            if not raw or (len(raw) > 4096 and not (isinstance(command, str)
                                                     and raw == command.strip())):
                continue
            # A bare path argument (no whitespace) is a candidate as-is. Anything
            # with whitespace is a command line, and is handled by the extractor
            # below rather than being treated as one giant path.
            if not any(ch.isspace() for ch in raw) and ("/" in raw or raw.startswith(".")) \
                    and (mode == "strict" or _without_urls(raw, root) == raw):
                candidates.append(raw)
            # Shell command lines: pull out anything that looks like a path.
            candidates.extend(_pathy(raw, mode, root))
            if mode == "command":
                # A redirection target is a file the shell opens, whatever its shape
                # (`echo x>uv.lock`).
                candidates.extend(t for _, targets, _ in _placed_commands(raw, root)
                                  for t in targets)

    return _normalise_all(list(dict.fromkeys(candidates)), root)


# path expressed under root, or None if it is not inside it. Component-wise
# (Path.relative_to), so /repo-evil/x is not taken for a child of /repo; lexical, no
# link is resolved.
def _relative_to(path: Path, root: Path) -> str | None:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return None


# Normalises every candidate to workspace-relative POSIX forms, each of which is
# matched against the patterns.
# Returns: For each candidate (quotes and "./" prefixes stripped, the prefix never as a
#   character set, which would eat the dot of .github): the ".."-collapsed form; for a
#   relative one also its raw form; and the form resolved through links (relative ones
#   through root), so a link into a denylisted directory is judged by its target too.
#   A form inside root is made relative to it; one outside keeps its normalised path
#   with the leading "/" removed. Backslashes become "/"; "" and "." are dropped.
def _normalise_all(candidates: list[str], root: Path) -> list[str]:
    out: list[str] = []
    for raw in candidates:
        c = raw.strip().strip("'\"")
        if not c:
            continue
        # Strip "./" only as a prefix.
        while c.startswith("./"):
            c = c[2:]
        if not c:
            continue

        try:
            path = Path(c)
        except (ValueError, OSError):
            continue

        forms: set[str] = set()

        if path.is_absolute():
            # posixpath.normpath collapses ".." without touching the disk.
            flat = Path(os.path.normpath(str(path)))
            rel = _relative_to(flat, root)
            forms.add(rel if rel is not None else str(flat))
            try:
                resolved = path.resolve()
            except (OSError, RuntimeError):
                resolved = flat
            rel_resolved = _relative_to(resolved, root)
            forms.add(rel_resolved if rel_resolved is not None else str(resolved))
        else:
            flat = os.path.normpath(c)
            forms.add(flat)
            forms.add(c)
            # Resolve through the root to catch symlinks and ".." escapes.
            try:
                resolved = (root / c).resolve()
            except (OSError, RuntimeError):
                resolved = None
            if resolved is not None:
                rel = _relative_to(resolved, root)
                forms.add(rel if rel is not None else str(resolved))

        for form in forms:
            form = form.replace("\\", "/").lstrip("/")
            if form and form != ".":
                out.append(form)
    return out


# Characters that do not appear in a path operand a shell would act on, but do
# appear constantly in expressions, heredoc bodies and quoted code.
_NOT_IN_A_PATH = set("()[]{}=;|&$`<>\"'*?!\n\t")


# Whether a token is written like a path, ignoring whether it exists.
# Returns: False without "/" and without a leading "."; False for a relative token
#   carrying expression punctuation (_NOT_IN_A_PATH); otherwise whether it has a
#   letter or digit. An absolute token is judged whatever punctuation it carries.
#   A bare "/" (no letter or digit) is not a path by this test.
def _has_path_shape(token: str) -> bool:
    if not token:
        return False
    if "/" not in token and not token.startswith("."):
        return False
    # Punctuation is evidence of prose only in a *relative* token. An absolute
    # one names a location whatever it carries: `cat /etc/pass*` and `cat
    # /etc/passwd;` are both the shell reading /etc/passwd, and declining to
    # judge them over the `*` and the `;` would make a single character a
    # bypass of the guard. The prose this test
    # exists for is relative or rootless (`n // 2`, and `/ordered` out of
    # `ordered[n // 2]`), and is still caught: by the alnum test below, and by
    # the existence test in `_is_path_operand`, which refuses to judge a token
    # whose parent is `/`.
    if not token.startswith("/") and any(ch in _NOT_IN_A_PATH for ch in token):
        return False
    # "//", "/2" and friends: slash arithmetic, not a location.
    return any(ch.isalnum() for ch in token)


# Whether a command-line token names a filesystem location the shell would act on,
# so that prose a reviewer writes about code (n // 2, /ordered from ordered[n // 2])
# is not judged as a path.
# Returns: True for any token with a ".." segment (traversal is always judged); else
#   _has_path_shape and either the path exists or its parent exists and is not the
#   root ("/", or "//", which pathlib keeps as written) or "." (relative tokens are
#   tested against this process's cwd, which the SDK sets to the agent's workspace).
#   False on OSError or ValueError.
def _is_path_operand(token: str) -> bool:
    if not token:
        return False
    # Traversal is always judged, before any other test (the shape test
    # included), so widening what counts as prose cannot widen what is reachable.
    if ".." in token.replace("\\", "/").split("/"):
        return True
    if not _has_path_shape(token):
        return False
    try:
        path = Path(token)
        if path.exists():
            return True
        parent = path.parent
        # A parent of "/" means the token names something directly under the
        # filesystem root that does not exist ("/ordered" and the like). A
        # real operand there would exist. pathlib keeps a leading "//" as
        # written, so `//2]` out of `ordered[n //2]` has the parent "//".
        return parent.exists() and str(parent).strip("/") not in ("", ".")
    except (OSError, ValueError):
        return False


# The structured fields that may name a filesystem target. Of the tools this
# harness grants an agent, the file editor and the archive reader carry one, as
# `path`; every other path an agent can reach is inside the terminal's `command`
# string.
# TaskTrackerTool's `task_list`, ThinkTool's `thought` and FinishTool's
# `message` are free text that nothing opens. The remaining three names cost
# nothing and cover a future tool that spells it differently.
_PATH_FIELDS = ("path", "file_path", "target", "destination")

# `$VAR` and `${VAR}`. A name must start with a letter or underscore, so `$1`
# and `$@` are left alone: they are shell positional/special parameters, not
# locations, and `awk '{print $1}'` must not be mistaken for one.
_SHELL_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


# Glob metacharacters, and how many matches one pattern may contribute. The
# cap is there because the operand list is an input to a judgement, not a
# directory listing: a pattern matching ten thousand files should cost the
# hook a bounded amount of work and still be refused on its first match
# outside the sandbox.
_GLOB_CHARS = set("*?[")
_MAX_GLOB_MATCHES = 64


# What the shell would open for an absolute glob pattern (/e?c/passwd, /etc/pass*).
# Returns: Up to _MAX_GLOB_MATCHES sorted matches; [] for a relative token, a token
#   without *, ? or [, or a pattern the filesystem will not answer for (then judged
#   on its literal text like any other token).
def _glob_matches(token: str) -> list[str]:
    if not token.startswith("/") or not any(ch in _GLOB_CHARS for ch in token):
        return []
    try:
        return sorted(glob.glob(token))[:_MAX_GLOB_MATCHES]
    except (OSError, ValueError, RecursionError):
        # A pattern the filesystem will not answer for is judged on its
        # literal text like any other token; it is not thereby allowed.
        return []


# Shell syntax that can end up glued to the right of a path operand. `shlex`
# is a tokeniser and not a shell: it does not split on `;`, `&&`, `|` or a
# closing paren, so `ls /snapshot/dir; cat x` yields the token `/snapshot/dir;`,
# which is not the directory the shell lists.
#
# Only the operators that separate one command from the next. Brackets and
# quotes are deliberately absent: `shlex` removes balanced quoting itself, so
# punctuation still attached to a token is expression syntax rather than shell
# syntax: it is prose, usually a string literal in a heredoc body. Trimming
# `)` would turn `_sandbox_path_operands(tool_input, "/tmp")` inside a heredoc
# into the operand `/tmp`, and deny the call. Nothing is lost by leaving it:
# `(cat /etc/passwd)` tokenises as `/etc/passwd)`, whose parent `/etc` exists,
# so it is judged and refused without any trimming at all.
_TRAILING_SHELL = ";&|"


# The path the shell would open for a token shlex left ;, & or | on
# (`ls /snapshot/dir;`), so a reviewer listing its own tree is not taken for a sibling.
# Returns: The token without trailing ;&| when the untrimmed spelling does not exist;
#   otherwise the token unchanged. Trimming only shortens a path, so it cannot move
#   an outside path inside the sandbox.
def _shell_trimmed(token: str) -> str:
    trimmed = token.rstrip(_TRAILING_SHELL)
    if trimmed == token or not trimmed:
        return token
    try:
        if Path(token).exists():
            return token
    except (OSError, ValueError):
        pass
    return trimmed


# Whether a token names a location only after expansion: it starts with "~" or holds a
# $VAR or ${VAR}. _is_path_operand would reject both shapes, so without this they
# would never be judged.
def _needs_resolution(token: str) -> bool:
    return token.startswith("~") or bool(_SHELL_VARIABLE.search(token))


# The path operands of a tool call, for the sandbox containment check.
# Inputs: tool_name is not used.
# Returns: _field_operands, then _command_operands of the command string. Duplicates are
#   possible.
def _path_operands(tool_input: dict, tool_name: str | None) -> list[str]:
    command = tool_input.get("command")
    return [*_field_operands(tool_input),
            *(_command_operands(command) if isinstance(command, str) else [])]


# The stripped string values of a tool call's _PATH_FIELDS.
def _field_operands(tool_input: dict) -> list[str]:
    out: list[str] = []
    for key in _PATH_FIELDS:
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            out.append(value.strip())
    return out


# The path operands of a command string.
# Returns: Its tokens (shlex, posix; whitespace split when the quotes are unbalanced),
#   trimmed by _shell_trimmed, that are path operands or need expansion, then the matches
#   of absolute glob patterns; [] for a blank command. Duplicates are possible.
#   Redirection targets glued to a word (`echo hi>/tmp/x`) are not among them: the
#   containment check takes those from _placed_commands.
def _command_operands(command: str) -> list[str]:
    out: list[str] = []
    if command.strip():
        try:
            tokens = shlex.split(command, comments=False, posix=True)
        except ValueError:
            # Unbalanced quotes: fall back to whitespace, which keeps heredoc
            # bodies together far better than a regex over the raw text.
            tokens = command.split()
        for token in tokens:
            # Command tokens only: a structured `path` field is a filename the
            # tool opens directly, with no shell between them to add syntax.
            t = _shell_trimmed(token)
            if _is_path_operand(t) or _needs_resolution(t):
                out.append(t)
            # The literal and what it expands to are both judged: a pattern
            # whose own parent does not exist is not a path operand by the
            # test above, and is still a path the shell will open.
            for match in _glob_matches(t):
                if match not in out:
                    out.append(match)

    return out


# Expands ~ and $VAR / ${VAR} in an operand, failing closed.
# Inputs: env is the environment to expand from (the hook process's own, which can
#   differ from the agent shell's); $PWD is working_dir when given.
# Returns: (expanded, None), or (None, reason) when a variable is not set or a bare ~
#   or ~/ is used without HOME. ~user is expanded through the passwd database
#   (os.path.expanduser).
def _resolve_operand(raw: str, env: dict[str, str],
                     working_dir: str | None) -> tuple[str | None, str | None]:
    missing: list[str] = []

    # Replacement for one variable match: working_dir for PWD, else env's value; an unset
    # name is noted in missing and left as written.
    def _substitute(match: re.Match) -> str:
        name = match.group(1) or match.group(2)
        if name == "PWD" and working_dir:
            return working_dir
        if name not in env:
            missing.append(name)
            return match.group(0)
        return env[name]

    expanded = _SHELL_VARIABLE.sub(_substitute, raw)
    if missing:
        return None, (f"${missing[0]} is not set, so the path it names "
                      f"could not be resolved")

    if expanded.startswith("~"):
        # `expanduser` falls back to the passwd database when HOME is absent,
        # which would resolve a path the hook's own environment cannot account
        # for. A bare `~` is HOME's job, and it fails closed like any other
        # unset name; `~user` is the database's, and stays its job.
        if (expanded == "~" or expanded.startswith("~/")) and "HOME" not in env:
            return None, "HOME is not set, so ~ could not be resolved"
        expanded = os.path.expanduser(expanded)

    return expanded, None


# The device files a shell names as an operand: redirection targets and the
# standard streams. Everything else under /dev, and all of /proc and /sys, is
# judged like any other absolute path.
#
# A prefix exemption (every operand under /proc, /dev or /sys) would be the
# whole filesystem by another name: `/proc/self/root` is a symlink to `/`, so
# `cat /proc/self/root/etc/passwd` reads the file `cat /etc/passwd` is refused
# for; `/proc/<pid>/cwd` reaches any process's working directory; and
# `/proc/<pid>/environ` reads the exec-time environment of the orchestrator,
# which can still hold provider keys (`harden_environment` removes names from
# the live `os.environ`, not from the memory block that file serves). The
# judgement here uses `os.path.normpath`, not `Path.resolve()`, so such a
# symlink is not followed; hence only these named devices are allowed.
_ALLOWED_DEVICES = frozenset({
    "/dev/null", "/dev/zero", "/dev/random", "/dev/urandom",
    "/dev/stdin", "/dev/stdout", "/dev/stderr", "/dev/tty",
})


# Whether path is one of _ALLOWED_DEVICES or a numbered /dev/fd/<n>.
def _is_allowed_device(path: str) -> bool:
    if path in _ALLOWED_DEVICES:
        return True
    tail = path.removeprefix("/dev/fd/")
    return tail != path and tail.isdigit()


# The shell's operators, longest first, for splitting a run of operator characters
# (`&&\n`, `;>`) the way the shell reads it.
_OPERATOR = re.compile(r"&&|\|\||;;|&>>|&>|>>|>\||>&|<<<|<<|<>|<&|\|&|[;&|<>\n]")
# A word's operators, for the fallback when the quotes are unbalanced (`echo hi>/tmp/x`).
_GLUED_OPERATOR = re.compile(r"(&&|\|\||&>>|&>|>>|>\||>&|<<<|<<|<>|<&|\|&|[;&|<>])")


# A command line as the shell's words and operators: shlex (posix) with ;&|<> and newline
# as punctuation and no comments, each run of operator characters split into operators
# (_OPERATOR).
# Returns: (tokens, exact). With unbalanced quotes, (each line's whitespace-separated
#   words split at operators, with "\n" after each line; False): quoting is not known.
def _shell_tokens(command: str) -> tuple[list[str], bool]:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>\n")
        # A newline ends a command, as the shell reads it; inside quotes it stays text.
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        # shlex would end the line at any "#", the shell only at one that starts a
        # word: `echo a#b; cd /` must not lose the cd. A comment is read as words.
        lexer.commenters = ""
        raw = list(lexer)
    except ValueError:
        tokens = [part for line in command.split("\n")
                  for t in (*line.split(), "\n")
                  for part in (_GLUED_OPERATOR.split(t) if t != "\n" else [t]) if part]
        return tokens, False
    tokens: list[str] = []
    for tok in raw:
        if tok and set(tok) <= set(";&|<>\n"):
            tokens.extend(_OPERATOR.findall(tok))
        else:
            tokens.append(tok)
    return tokens, True


# Splits a command line into simple commands (lists of words) at ;, &&, ||, |, & and
# unquoted newlines, as _shell_tokens reads it (redirections are words of their own).
def _simple_commands(command: str) -> list[list[str]]:
    tokens, _ = _shell_tokens(command)
    simple: list[list[str]] = [[]]
    for tok in tokens:
        if set(tok) <= set(";&|\n"):
            simple.append([])
        else:
            simple[-1].append(tok)
    return [words for words in simple if words]


# `<<WORD`, `<<-WORD`, `<< 'WORD'` (not `<<<`, a here-string).
_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(['\"]?)([A-Za-z0-9_.-]+)\2")


# The command line split at here-documents: (the line without their bodies, the bodies).
# A body is the lines after a line with `<<WORD`, up to the line WORD (leading tabs ignored
# for `<<-`). Read textually, so a `<<` in quotes or in arithmetic is taken for one too.
def _split_heredocs(command: str) -> tuple[str, str]:
    out: list[str] = []
    bodies: list[str] = []
    pending: list[tuple[bool, str]] = []
    for line in command.split("\n"):
        if pending:
            tabs, word = pending[0]
            if (line.lstrip("\t") if tabs else line) == word:
                pending.pop(0)
            else:
                bodies.append(line)
            continue
        out.append(line)
        pending = [(m.group(1) == "-", m.group(3)) for m in _HEREDOC.finditer(line)]
    return "\n".join(out), "\n".join(bodies)


# The command line without the bodies of its here-documents (_split_heredocs). Only
# _shell_locations and _placed_commands use this; the operands _command_operands finds
# are judged on the whole command line regardless.
def _without_heredoc_bodies(command: str) -> str:
    return _split_heredocs(command)[0]


# The operators that open the word after them as a file. After ">&" or "<&" a number or
# "-" is a file descriptor, not a file; after "<<" or "<<<" the word is text.
_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>", "<", "<>", ">&", "<&"})
_LIST_OPERATORS = frozenset({";", "&", "&&", "||", "|", "|&", ";;", "\n"})


# The cd or pushd destination a simple command certainly moves to when it succeeds, or
# None: the verb is cd or pushd (or builtin cd/pushd) with one operand after
# _CD_OPTIONS, and the operand is written plainly (no $, `, ~, quote, glob or bracket
# character, no leading "-" or "+").
def _plain_cd(words: list[str]) -> str | None:
    if words[:1] == ["builtin"]:
        words = words[1:]
    if not words or words[0] not in _CHANGES_DIRECTORY:
        return None
    ops = [w for w in words[1:] if w not in _CD_OPTIONS]
    if len(ops) != 1 or not ops[0] or ops[0][0] in "-+~" \
            or any(ch in "$`'\"*?[]{}()\\" for ch in ops[0]):
        return None
    return ops[0]


# Each simple command of a command line (here-document bodies left out), with what the
# shell does with its words, for the containment check and the denylist.
# Inputs: base is the directory the command line starts in.
# Returns: (words, targets, here) per simple command, in order: its words other than
#   redirections and their targets; the targets of its redirections (_REDIRECTS); and
#   the directory it certainly runs in, or None when that is not known.
# The first command runs in base. A later one runs in a known directory only when an
# unbroken && chain links it to a command that ran in one, so that it runs only if every
# command before it in the chain succeeded; a plain cd or pushd (_plain_cd) in the chain
# moves that directory. Any other operator (;, newline, ||, |, &) between two commands
# leaves the second's directory unknown, and so does a line that mentions CDPATH or has
# unbalanced quotes. What a shell function, alias or trap defined earlier does is not
# seen: the judgement is textual.
def _placed_commands(command: str,
                     base: Path) -> list[tuple[list[str], list[str], Path | None]]:
    tokens, exact = _shell_tokens(_without_heredoc_bodies(command))
    known = exact and "CDPATH" not in command
    # (operator before, words, operator after) per simple command.
    parts: list[tuple[str | None, list[str], str | None]] = []
    before: str | None = None
    words: list[str] = []
    for tok in tokens:
        if tok not in _LIST_OPERATORS:
            words.append(tok)
        elif words:
            parts.append((before, words, tok))
            before, words = tok, []
        elif tok != "\n":
            # Two list operators in a row: a list this reading does not follow.
            before = "?"
        # A newline alone is a blank line, or a line continued after && || or |.
    if words:
        parts.append((before, words, None))

    out: list[tuple[list[str], list[str], Path | None]] = []
    after: Path | None = base if known else None
    for i, (op_before, ws, op_after) in enumerate(parts):
        here = after if i == 0 or op_before == "&&" else None
        plain: list[str] = []
        targets: list[str] = []
        skip_next = False
        for j, w in enumerate(ws):
            if skip_next:
                skip_next = False
                continue
            if w in ("<<", "<<<"):
                skip_next = True
            elif w in _REDIRECTS:
                nxt = ws[j + 1] if j + 1 < len(ws) else ""
                if nxt and not (w in (">&", "<&") and (nxt.isdigit() or nxt == "-")):
                    targets.append(nxt)
                skip_next = True
            else:
                plain.append(w)
        out.append((plain, targets, here))
        dest = _plain_cd(plain) if plain else None
        if op_after != "&&" or here is None:
            after = None
        elif dest is not None:
            after = Path(os.path.normpath(str(here / dest)))
        else:
            after = here
    return out


# The directory changes `cd` and `pushd` make, as words; their options.
_CHANGES_DIRECTORY = frozenset({"cd", "pushd"})
_CD_OPTIONS = frozenset({"-L", "-P", "-e", "-@", "--"})


# The locations a command line names that _path_operands does not see, for the
# containment check, each with the directory it is judged from.
# Returns: (token, directory, reason) triples: every operand of cd or pushd whatever its
#   shape (none: "~", the home directory), judged from the directory the line is in by
#   then; the root written alone ("/", "/.", "//.", but not "//"); and, after a cd, every
#   token with a ".." segment judged from the directory the cd went to. reason is not empty for a
#   change whose destination cannot be told (`cd -`, `pushd` with no operand or a +N/-N
#   one), which is refused. After popd the line's directory is not known either, and
#   later ".." tokens are judged from the sandbox root, where any ".." leaves it.
# Inputs: base is the directory the command starts in; sandbox the reviewer's root.
# Read without here-document bodies (_without_heredoc_bodies). A cd inside a command
# substitution or another program's argument is read as a cd too.
def _shell_locations(command: str, base: Path,
                     sandbox: Path) -> list[tuple[str, Path, str]]:
    out: list[tuple[str, Path, str]] = []
    here, moved = base, False
    for words in _simple_commands(_without_heredoc_bodies(command)):
        for w in words:
            # Not "//" alone: integer division in prose (`n // 2`).
            root_alone = w == "/" or (w.startswith("/") and "." in w
                                      and not os.path.normpath(w).strip("/"))
            climbs = moved and ".." in w.replace("\\", "/").split("/")
            if root_alone or climbs:
                out.append((w, here, ""))
        words = [w for w in words if w not in ("sudo", "command", "builtin", "nohup")]
        if not words:
            continue
        verb = words[0].lstrip("({")
        if verb == "popd":
            here, moved = sandbox, True
            continue
        if verb not in _CHANGES_DIRECTORY:
            continue
        ops = [w for w in words[1:] if w not in _CD_OPTIONS]
        dest = ops[0] if ops else ("~" if verb == "cd" else "")
        if dest in ("", "-") or (verb == "pushd" and dest[:1] in "+-"):
            out.append((f"{verb} {dest}".strip(), here,
                        "the directory it changes to cannot be told"))
            here, moved = sandbox, True
            continue
        out.append((dest, here, ""))
        resolved, _ = _resolve_operand(dest, dict(os.environ), str(here))
        if resolved is None:
            here, moved = sandbox, True
            continue
        here, moved = Path(os.path.normpath(str(here / resolved))), True
    return out


# The command's path operands (_command_operands), each with the directory it is judged
# from, as _escapes reads them.
# Inputs: placed is _placed_commands(command, base).
# Returns: (operand, directory, "") pairs. A relative operand that needs no expansion is
#   judged from each known directory it is used in when every simple command using it as
#   a word runs in a known directory (_placed_commands) and no here-document body holds
#   its text; any other operand is judged from base.
def _placed_operands(command: str, placed: list[tuple[list[str], list[str], Path | None]],
                     base: Path) -> list[tuple[str, Path, str]]:
    _, bodies = _split_heredocs(command)
    known: dict[str, set[Path]] = {}
    unplaced: set[str] = set()
    for words, targets, here in placed:
        for w in (*words, *targets):
            if here is None:
                unplaced.add(w)
            else:
                known.setdefault(w, set()).add(here)
    out: list[tuple[str, Path, str]] = []
    for raw in _command_operands(command):
        heres = known.get(raw)
        if heres and raw not in unplaced and raw not in bodies \
                and not os.path.isabs(raw) and not _needs_resolution(raw):
            out.extend((raw, h, "") for h in sorted(heres))
        else:
            out.append((raw, base, ""))
    return out


# The path operands of a tool call that land outside sandbox (a reviewer's root):
# read, write or argument alike.
# Returns: The raw operands outside it; "<operand: reason>" for an operand that cannot
#   be expanded (_resolve_operand) or a directory change that cannot be told
#   (_shell_locations); a single "<sandbox ... could not be resolved>" entry when the
#   sandbox root cannot be resolved (fail closed: [] means no escape).
# Each operand is expanded, joined to working_dir (default: the sandbox) when
# relative and normalised lexically (os.path.normpath). Links are not followed, so a
# link inside the sandbox pointing outside is not an escape here, and /proc/self/root
# style paths are judged by their spelling. Named devices are allowed. The command
# line's own locations are judged too (_shell_locations): every cd and pushd operand,
# the root written alone, and ".." tokens from where a cd went, so
# `cd / && cat etc/passwd` is refused. A relative operand is joined to the directory its
# simple command certainly runs in when that is known (_placed_operands), so
# `cd src && pytest ../tests` stays inside; every redirection target is judged, glued to
# a word or not (`echo hi>/tmp/x`).
def _escapes(tool_input: dict, working_dir: str | None, sandbox: Path) -> list[str]:
    try:
        sandbox = sandbox.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        # An empty list is read by the caller as "no escapes", so returning it
        # here would disable containment for the whole tool call (a symlink
        # loop at the sandbox root would be enough). If the root cannot be
        # resolved, nothing can be judged against it, and the only answer that
        # is not a guess is refusal.
        return [(f"<sandbox {sandbox} could not be resolved: "
                 f"{type(exc).__name__}>")]
    base = Path(working_dir or str(sandbox))
    env = dict(os.environ)
    out: list[str] = []
    command = tool_input.get("command")
    located = [(raw, base, "") for raw in _field_operands(tool_input)]
    if isinstance(command, str) and command.strip():
        placed = _placed_commands(command, base)
        located += _placed_operands(command, placed, base)
        # A redirection target is judged whatever its shape: the shell opens it.
        located += [(t, here or base, "") for _, targets, here in placed for t in targets]
        located += _shell_locations(command, base, sandbox)

    for raw, here, why in located:
        if why:
            out.append(f"<{raw}: {why}>")
            continue
        resolved, unresolvable = _resolve_operand(raw, env, str(here) if here != base
                                                  else working_dir)
        if unresolvable is not None or resolved is None:
            # Both halves refuse. `assert resolved is not None` would read the
            # same and vanish under `python -O`, turning a refusal into a
            # crash in the one build where it matters.
            out.append(f"<{raw}: {unresolvable or 'could not be resolved'}>")
            continue
        # An expanded token is judged on where it lands, with no second test
        # for whether it still *looks* like a path.
        #
        # Either such test would be worse. Requiring existence
        # (`_is_path_operand`) misses `~/.ssh/config` on a host with no
        # `~/.ssh`, which `create` would then bring into being. Requiring shape
        # (`_has_path_shape`) skips an absolute path containing a bracket or a
        # semicolon (the escape this whole function exists to catch) and
        # buys almost nothing back, because the prose it was meant to protect
        # is *relative* after expansion and therefore lands inside the sandbox
        # and is allowed regardless. Only a token that is absolute after
        # expansion can be refused here, so prose is safe without the test and
        # punctuation is not an exemption.
        try:
            target = (Path(resolved) if Path(resolved).is_absolute()
                      else here / resolved)
            flat = Path(os.path.normpath(str(target)))
        except (ValueError, OSError):
            continue
        if flat == sandbox or sandbox in flat.parents:
            continue
        if _is_allowed_device(str(flat)):
            continue
        if raw not in out:
            out.append(raw)
    return out


# Appends one JSON line (hook_line) for this decision to HARNESS_HOOK_LOG, when set.
# Side effects: Creates the log's folder; on a PermissionError (an agent changed the
#   log's mode) restores access once through harness.record.reclaim.restore and
#   retries. Best effort: any other OSError, or a failed restore, drops the line
#   silently; harness.decide.postrun fails a run whose role made tool calls without
#   hook records, so a guard that stops recording is still noticed.
def _record(event: dict, decision: str, reason: str = "") -> None:
    path = os.getenv(_HOOK_LOG_ENV)
    if not path:
        return
    line = json.dumps(hook_line(
        event, decision, reason, run_id=os.getenv(_RUN_ID_ENV) or "",
        role=os.getenv(_ROLE_ENV) or "")) + "\n"
    p = Path(path)
    for attempt in (1, 2):
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as fh:
                fh.write(line)
            return
        except PermissionError:
            # An agent changed the log's mode (it cannot write the log itself);
            # this process is the owner and restores access, once. The run's
            # own directory is the only record tree its agents can reach.
            if attempt == 2:
                return
            from harness.record.reclaim import restore

            if not restore(p, root=p.parent):
                return
        except OSError:
            return


# The SDK's session id in the form spans record and conversations/ is named by.
# Returns: uuid.UUID(session_id).hex (the SDK hands hooks the hyphenated form), or the
#   string unchanged when it is not a UUID.
def conversation_id_of(session_id: object) -> str:
    raw = str(session_id or "")
    try:
        return uuid.UUID(raw).hex
    except ValueError:
        return raw


# What the tool was asked to do, in one line: tool_input's command and path joined,
# at most 300 characters ("" when tool_input is not a dict). File contents (file_text)
# are never copied: this line is written for every call.
def attempted_of(event: dict) -> str:
    tool_input = event.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return ""
    parts = [str(tool_input.get(k) or "") for k in ("command", "path")]
    return " ".join(p for p in parts if p)[:300]


# The model-facing names of the research tools (harness.research.tools).
WEB_TOOLS = frozenset({"web_search", "fetch_url"})


# The hooks.jsonl row for one decision: ts, run_id, role, conversation_id (the join to
# the role's span and transcript), tool_name, working_dir, attempted, decision and
# reason (at most 300 characters).
def hook_line(event: dict, decision: str, reason: str, *, run_id: str, role: str = "") -> dict:
    return {
        "ts": datetime.now(UTC).isoformat(),
        "run_id": run_id,
        "role": role,
        "conversation_id": conversation_id_of(event.get("session_id")),
        "tool_name": event.get("tool_name"),
        "working_dir": event.get("working_dir"),
        "attempted": attempted_of(event),
        "decision": decision,
        "reason": reason[:300],
    }


# The protected inputs from HARNESS_PROTECTED, each stripped of spaces and of "/" at
# both ends; [] when unset, not JSON, or not a list. Non-string items are dropped.
def _protected_list() -> list[str]:
    raw = os.getenv(_PROTECTED_ENV) or ""
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except ValueError:
        return []
    return [str(x).strip().strip("/") for x in items if isinstance(x, str) and x.strip()] \
        if isinstance(items, list) else []


# The protected entry path equals or lies under (component-wise), or "".
def _is_protected(path: str, protected: list[str]) -> str:
    for p in protected:
        if path == p or path.startswith(p + "/"):
            return p
    return ""


# Commands that change every path operand they are given; and those that
# change only one of them (the last: cp, install, ln; the first: zip, 7z).
_CHANGES_ALL = frozenset({"rm", "unlink", "shred", "truncate", "touch", "chmod", "chown",
                          "chgrp", "mv", "rmdir", "srm"})
_CHANGES_LAST = frozenset({"cp", "install", "ln", "rsync", "scp"})
_CHANGES_FIRST = frozenset({"zip", "7z", "7za", "jar"})
_IN_PLACE = frozenset({"sed", "perl", "ruby"})
_GIT_CHANGES = frozenset({"rm", "mv"})


# Applies judge to every path operand this tool call would change, by reading the call
# textually; shared by protected_writes and docs_only_writes.
# Inputs: judge(token, here, root) returns what it found for one written operand, or
#   ""; here is the directory after any cd or pushd earlier on the line; root is
#   working_dir resolved (default: this process's cwd).
# Returns: The non-empty judge results, duplicates possible. [] for a file-editor
#   view, the archive and records readers, and a call without a command string.
# The file editor: its path, for any command but view. A command line: split into
# simple commands at ;, &&, ||, |, & and unquoted newlines (_simple_commands); every
# redirection target (>, >>, >|, &>, &>>) is judged; the wrappers sudo, command,
# builtin, nohup and env are skipped; then by verb: every operand of _CHANGES_ALL,
# the last of _CHANGES_LAST, the first of _CHANGES_FIRST, the files of sed, perl or
# ruby with -i, dd's of=, tee's operands, and git rm or git mv operands. Anything
# else (an interpreter or script that writes files, find -delete, tar, git checkout)
# is not seen.
def _written(tool_name: str, tool_input: dict, working_dir: str | None,
             judge) -> list[str]:
    root = Path(working_dir or ".").resolve()

    here = [root]

    # judge applied to token from the current directory of the line.
    def hit(token: str) -> str:
        return judge(token, here[0], root)

    if tool_name in ("file_editor", "str_replace_editor"):
        if str(tool_input.get("command") or "") in _READING_COMMANDS:
            return []
        found = hit(str(tool_input.get("path") or ""))
        return [found] if found else []
    if tool_name in (ARCHIVE_TOOL_NAME, RECORDS_TOOL_NAME, PROJECT_CONTEXT_TOOL_NAME):
        return []
    if tool_name == CHART_TOOL_NAME:
        found = hit(str(tool_input.get("path") or ""))
        return [found] if found else []
    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        return []
    out: list[str] = []
    # The tokeniser splits "2>f" into "2", ">", "f": a descriptor-prefixed redirection is
    # judged by its operator.
    redirect = (">", ">>", ">|", "&>", "&>>")
    for words in _simple_commands(command):
        for i, tok in enumerate(words):
            if tok in redirect and i + 1 < len(words):
                found = hit(words[i + 1])
                if found:
                    out.append(found)
        # The redirections are not operands of the command.
        words = [w for i, w in enumerate(words) if w not in redirect
                 and not (i and words[i - 1] in redirect) and w != "<"]
        words = [w for w in words if w not in ("sudo", "command", "builtin", "nohup", "env")]
        if not words:
            continue
        verb = os.path.basename(words[0])
        ops = [w for w in words[1:] if not w.startswith("-")]
        if verb in ("cd", "pushd"):
            here[0] = Path(os.path.normpath(str(here[0] / ops[0]))) if ops and not \
                ops[0].startswith(("~", "$")) else root
            continue
        flags = [w for w in words[1:] if w.startswith("-")]
        targets: list[str] = []
        if verb in _CHANGES_ALL:
            targets = ops
        elif verb in _CHANGES_LAST and ops:
            targets = ops[-1:]
        elif verb in _CHANGES_FIRST and ops:
            targets = ops[:1]
        elif verb in _IN_PLACE and any(f.startswith(("-i", "--in-place"))
                                       for f in flags):
            # The script is an operand too (the first, or one per `-e`/`-f`,
            # `sed -i -e s/a/b/ -e s/c/d/ f`): it names no file changed.
            scripts = sum(1 for f in flags if f in ("-e", "-f", "--expression", "--file"))
            targets = ops[max(scripts, 1):]
        elif verb == "dd":
            targets = [w[3:] for w in words[1:] if w.startswith("of=")]
        elif verb == "tee":
            targets = ops
        elif verb == "git" and ops and ops[0] in _GIT_CHANGES:
            targets = ops[1:]
        for t in targets:
            found = hit(t)
            if found:
                out.append(found)
    return out


# The protected inputs this tool call would change, read as _written does.
# Returns: The protected entries hit, or []. Reading one (unzip -l, cp data.zip /tmp)
#   is allowed.
# This is the early, explained refusal of the agent's own commands. What stops any
# program from changing one is protected_fs, which mounts protected inputs read-only
# in the run's sandbox, and the gate, which refuses a candidate whose diff changes
# one.
def protected_writes(tool_name: str, tool_input: dict, working_dir: str | None,
                     protected: list[str]) -> list[str]:
    # The protected entry token names, judged from here as workspace-relative forms
    # (_normalise_all: lexical and link-resolved), or "". ~ and $ are not expanded.
    def judge(token: str, here: Path, root: Path) -> str:
        # Judged from where the command is (after a `cd` in the same line), as
        # a path relative to the workspace.
        p = Path(token) if os.path.isabs(token) else here / token
        for form in _normalise_all([os.path.normpath(str(p))], root):
            found = _is_protected(form, protected)
            if found:
                return found
        return ""

    return _written(tool_name, tool_input, working_dir, judge)


DOCS_SUFFIXES = (".md",)


# Whether a workspace-relative path is a Markdown file (*.md, any case).
def is_docs_path(rel: str) -> bool:
    return rel.lower().endswith(DOCS_SUFFIXES)


# The workspace paths this tool call would change that are not Markdown files, for a
# role that may change Markdown and nothing else (HARNESS_DOCS_ONLY), read as _written
# does.
# Returns: Those paths (workspace-relative), or [].
# Paths outside the workspace and tokens starting with $ or ~ are not judged here (the
# role's sandbox lets it write only its workspace and scratch directory), nor is the
# workspace itself ("."). What this cannot see (a program that writes a file) is still
# refused, because Haskap takes only the Markdown files back from the role's copy
# (harness.specialists.documentation).
def docs_only_writes(tool_name: str, tool_input: dict, working_dir: str | None) -> list[str]:
    # The non-Markdown workspace-relative form of token (by its lexical path or, for a
    # link, by its target), or "" when it is Markdown, outside the workspace, the
    # workspace itself, or starts with $ or ~.
    def judge(token: str, here: Path, root: Path) -> str:
        if token.startswith(("$", "~")):
            # Expanded by the shell, not here: its scratch directory or home,
            # both outside the workspace.
            return ""
        p = Path(token) if os.path.isabs(token) else here / token
        flat = Path(os.path.normpath(str(p)))
        rel = _relative_to(flat, root)
        try:
            real = _relative_to(flat.resolve(), root.resolve())
        except (OSError, RuntimeError):
            real = rel
        for form in (rel, real):
            # A link inside the workspace that points at code is judged by
            # what it points at, as well as by its own name.
            if form is not None and form not in ("", ".") and not is_docs_path(form):
                return form
        return ""

    return _written(tool_name, tool_input, working_dir, judge)


# How much of a file the Documentation role's file editor shows in one view:
# a whole view of a longer file, or a longer range, is refused
# with where to look instead. Each result is sent again with every later
# request of the call. As doc_brief.VIEW_LINES, which tells the role.
DOCS_VIEW_LINES = 250


# Why a file-editor view by the Documentation role is too large, or "".
# Returns: A message with the file's line count and how to read it in parts, when the
#   view is of a regular file longer than DOCS_VIEW_LINES and has no integer
#   view_range of 1 to DOCS_VIEW_LINES lines (end -1 means the last line). "" for any
#   other tool or command, a folder, a path starting with $ or ~, or an unreadable
#   file.
def docs_whole_view(tool_name: str, tool_input: dict, working_dir: str | None) -> str:
    if tool_name not in ("file_editor", "str_replace_editor") \
            or str(tool_input.get("command") or "") != "view":
        return ""
    raw = str(tool_input.get("path") or "")
    if not raw or raw.startswith(("$", "~")):
        return ""
    path = Path(raw) if os.path.isabs(raw) else Path(working_dir or ".") / raw
    try:
        if not path.is_file():
            return ""
        with path.open("rb") as fh:
            lines = sum(1 for _ in fh)
    except OSError:
        return ""
    if lines <= DOCS_VIEW_LINES:
        return ""
    span = tool_input.get("view_range")
    if isinstance(span, list | tuple) and len(span) == 2 and all(
            isinstance(n, int) for n in span):
        start, end = span
        last = lines if end == -1 else end
        if 0 < last - start + 1 <= DOCS_VIEW_LINES:
            return ""
    return (f"{raw} has {lines} lines: view it in parts, with view_range [start, end] of at "
            f"most {DOCS_VIEW_LINES} lines, or search it first (grep -n) for the part you need.")


# Judges the hook event on stdin in the order the module comment gives.
# Inputs: argv is not used.
# Returns: 0 (allow) or 2 (deny).
# Errors: Whatever the configuration load or a check raises propagates (main denies).
# Side effects: Reads stdin and the pipeline configuration; prints the decision
#   document; records the decision (_record), except for a malformed event.
def _decide(argv: list[str] | None = None) -> int:
    try:
        event = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        # Malformed event: block. The SDK would otherwise fail open here.
        print(json.dumps({"decision": "deny", "reason": "unparseable hook event"}))
        return 2

    config_path = os.getenv(_CONFIG_ENV)
    if not config_path or not Path(config_path).exists():
        print(
            json.dumps(
                {
                    "decision": "deny",
                    "reason": (
                        f"{_CONFIG_ENV} is unset or missing; refusing to allow "
                        "edits without a denylist to check against"
                    ),
                }
            )
        )
        _record(event, "deny", f"{_CONFIG_ENV} unset or missing")
        return 2

    tool_input = event.get("tool_input") or {}

    # Before anything reads it: a command line too long to read in the hook's time.
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if isinstance(command, str) and len(command) > _MAX_COMMAND:
        reason = (f"The command is {len(command)} characters long, more than the "
                  f"{_MAX_COMMAND} this guard reads. Write long content to a file with the "
                  "file editor, or split the command.")
        print(json.dumps({"decision": "deny", "reason": reason}))
        _record(event, "deny", f"command too long to judge ({len(command)} characters)")
        return 2

    # The web tools touch no file, so nothing in their input is a path: a
    # URL ending in `/auth/login` or `key.pem` names a page, not a secret.
    # Which addresses they may reach is the fetch guard's decision
    # (harness.research.fetch), and what a search may cost the ledger's.
    # The same for project_context: it reads only the project's index,
    # through the supervisor, which decides what the conversation may see;
    # and for the CAD reference, which reads only the installed reference.
    if str(event.get("tool_name") or "") in WEB_TOOLS | {PROJECT_CONTEXT_TOOL_NAME,
                                                         CAD_REFERENCE_TOOL_NAME}:
        print(json.dumps({"decision": "allow"}))
        _record(event, "allow")
        return 0

    # Read-only before containment: a role that may not write is refused
    # whatever the path, so there is no point asking where it points. Denying
    # by command rather than by tool because the tool is not divisible.
    if os.getenv(_READONLY_ENV):
        command = str(tool_input.get("command") or "")
        tool = str(event.get("tool_name") or "")
        # `delegate` changes no file: it asks the harness for a helper, which
        # the harness runs with this role's permissions or fewer.
        if tool and tool not in ("finish", "think", "str_replace_editor",
                                 "file_editor", "delegate", ARCHIVE_TOOL_NAME,
                                 RECORDS_TOOL_NAME, PROJECT_CONTEXT_TOOL_NAME,
                                 CAD_VIEW_TOOL_NAME, *DEV_READ_TOOL_NAMES,
                                 *DOC_READ_TOOL_NAMES):
            reason = (f"{tool!r} is not available to a read-only role")
            print(json.dumps({"decision": "deny", "reason": reason}))
            _record(event, "deny", reason)
            return 2
        if command and command not in _READING_COMMANDS and tool not in (
                ARCHIVE_TOOL_NAME, RECORDS_TOOL_NAME, PROJECT_CONTEXT_TOOL_NAME):
            reason = (
                f"{command!r} would modify a file. This role may read the "
                "repository and nothing else; describe what you found instead."
            )
            print(json.dumps({"decision": "deny", "reason": reason}))
            _record(event, "deny", reason)
            return 2

    dev_read = str(event.get("tool_name") or "") in DEV_READ_TOOL_NAMES
    if dev_read:
        tool_input = {"path": str(tool_input.get("path") or "")}
    doc_tool = str(event.get("tool_name") or "")
    doc_read = doc_tool in DOC_READ_TOOL_NAMES
    if doc_read:
        sources = tool_input.get("sources")
        tool_input = {"path": [str(tool_input.get("path") or ""), *(
            str(s.get("path") or "") for s in (sources if isinstance(sources, list) else [])
            if isinstance(s, dict))]}
    elif doc_tool == CHART_TOOL_NAME:
        tool_input = {"path": str(tool_input.get("path") or "")}

    # Containment first. A reviewer's snapshot is sanitized, but sanitising the
    # tree says nothing about what surrounds it: `../../../harness/decide/gate.py`
    # is an ordinary file read, and moving snapshots out of the git tree stops
    # `git log` without stopping that. So escapes are denied by path, not by
    # tool: any command can name a path.
    sandbox = os.getenv(_SANDBOX_ENV)
    if sandbox:
        escapes = _escapes(tool_input, event.get("working_dir"), Path(sandbox))
        if escapes:
            # One string, to the agent and to the record, ending with "is
            # outside <sandbox>" so the record cannot be read as naming the
            # sandbox itself as the escape.
            reason = ("path escapes the sandbox: "
                      + "; ".join(sorted(escapes)[:5])
                      + f" is outside {sandbox}")
            print(json.dumps({"decision": "deny", "reason": reason}))
            _record(event, "deny", reason)
            return 2

    if os.getenv(_DOCS_ONLY_ENV):
        hits = docs_only_writes(str(event.get("tool_name") or ""), tool_input,
                                event.get("working_dir"))
        if hits:
            reason = ("This role may change Markdown documentation (*.md) and nothing else: "
                      + ", ".join(sorted(set(hits))[:5]) + " is not a Markdown file. Say in "
                      "your answer what in the code or configuration should change instead.")
            print(json.dumps({"decision": "deny", "reason": reason}))
            _record(event, "deny", "docs only: " + ", ".join(sorted(set(hits))[:5]))
            return 2
        large = docs_whole_view(str(event.get("tool_name") or ""), tool_input,
                                event.get("working_dir"))
        if large:
            print(json.dumps({"decision": "deny", "reason": large}))
            _record(event, "deny", "docs view: " + large[:200])
            return 2

    protected = _protected_list()
    if protected:
        hits = protected_writes(str(event.get("tool_name") or ""), tool_input,
                                event.get("working_dir"), protected)
        if hits:
            reason = ("This task protects " + ", ".join(sorted(set(hits))[:5])
                      + ": it is an input that must stay unchanged, so no tool may change, "
                      "move or delete it. Read it, and write what you make elsewhere.")
            print(json.dumps({"decision": "deny", "reason": reason}))
            _record(event, "deny", "protected input: " + ", ".join(sorted(set(hits))[:5]))
            return 2

    gate = load_config(config_path).gate
    paths = _candidate_paths(tool_input, event.get("working_dir"))
    # A read is judged against the files that hold secrets, and nothing more:
    # CI workflows, Dockerfiles and deployment definitions may be read (an
    # agent asked about a pipeline has to see it) and never written, which
    # every other command is still checked for below.
    # The archive reader and the reading developer tools only read: judged as a read.
    reading = ((str(event.get("tool_name") or "") in ("str_replace_editor", "file_editor")
                and str(tool_input.get("command") or "") in _READING_COMMANDS)
               or str(event.get("tool_name") or "") == ARCHIVE_TOOL_NAME or dev_read
               or doc_read)
    if reading:
        secret = denylisted_paths(paths, gate.secret_paths)
        if secret:
            detail = "; ".join(f"{f} matches {p!r}" for f, p in sorted(set(secret))[:5])
            print(json.dumps({"decision": "deny", "reason": (
                f"This file may hold credentials, so no agent may read it: {detail}. "
                "Say what you needed from it instead.")}))
            _record(event, "deny", f"secret path: {detail}")
            return 2
        print(json.dumps({"decision": "allow"}))
        _record(event, "allow")
        return 0
    hits = denylisted_paths(paths, gate.denylist_paths)

    if hits:
        detail = "; ".join(f"{f} matches {p!r}" for f, p in sorted(set(hits))[:5])
        print(
            json.dumps(
                {
                    "decision": "deny",
                    "reason": (
                        "This path is outside what any agent in this pipeline may "
                        f"modify: {detail}. This is not negotiable and there is no "
                        "override. If the ticket genuinely requires this change, "
                        "stop and say so in your final message."
                    ),
                }
            )
        )
        _record(event, "deny", f"denylisted path: {detail}")
        return 2

    print(json.dumps({"decision": "allow"}))
    _record(event, "allow")
    return 0


# Runs _decide and denies (exit 2, with the exception named in the reason) if it raises
# anything, BaseException included: the SDK blocks only on exit 2, so the exit 1 of an
# unhandled exception (a malformed pipeline.yaml, say) would otherwise be an allow.
# Nothing in _decide raises SystemExit, so nothing legitimate is swallowed. A denial
# on this path is not recorded.
def main(argv: list[str] | None = None) -> int:
    try:
        return _decide(argv)
    except BaseException as exc:  # noqa: BLE001 - deliberate: deny and say why
        print(json.dumps({
            "decision": "deny",
            "reason": (
                f"pathguard failed with {type(exc).__name__}: {exc}. Refusing "
                "the operation rather than allowing it unchecked."
            ),
        }))
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
