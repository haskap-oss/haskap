# harness/specialists/doc_checks.py
# Purpose: Syntax and reference checks of documentation examples Haskap does not run.
# Used by: harness.specialists.doc_examples.

# Two kinds of check, neither of which runs the example. Syntax: a shell command is
# parsed by `bash -n` (placeholders such as <name> replaced by a stand-in word first);
# a code block by its language's parser (JSON, JSON lines, YAML with the safe loader,
# TOML, Python compiled and never run); other languages are not checked. Reference:
# what a command names exists: a make target and the variables given to it in the
# project's Makefile; a subcommand, option or choice of a command line in
# Project.clis (Haskap's own argparse, for its own documentation only); a subcommand
# and option of a pinned provider CLI (Claude Code, Codex, Kimi Code) in its --help,
# run confined through harness.runtime.untrusted (no network, scratch home).
#
# Each check is a dict on the example (Example.checks: check, how, ok, detail, and
# send when true). send means the finding is exact enough to send back to the
# Documentation role: a Makefile miss, a "wrong" from a known argparse, or `bash -n`
# failing on a command example. A code block that does not parse is often a deliberate
# excerpt, and a --help is read as text, so those findings are recorded only.

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path

from harness.runtime.run_env import subprocess_env
from harness.specialists import doc_examples as dx

SYNTAX_TIMEOUT = 10
HELP_TIMEOUT = 30
MAX_HELP = 16
_STAND_IN = re.compile(r"<[A-Za-z_][\w .:/|-]*>|…")


# ------------------------------------------------------------------ syntax

# Parses one command with `bash -n -c` (never run), after removing a trailing comment
# from a single-line command and replacing placeholders with "placeholder".
# Returns: a syntax check dict; ok is None when bash could not be started or timed out
#   (SYNTAX_TIMEOUT), else whether it parsed, with bash's last error line as detail.
# Side effects: starts a bash subprocess with PATH /usr/bin:/bin and no credential
#   variables (run_env.subprocess_env).
def shell_syntax(text: str) -> dict:
    code, _note = dx._comment(text) if "\n" not in text else (text, "")
    code = _STAND_IN.sub("placeholder", code)
    try:
        p = subprocess.run(["bash", "-n", "-c", code], capture_output=True, text=True, check=False,
                           timeout=SYNTAX_TIMEOUT, stdin=subprocess.DEVNULL,
                           env=subprocess_env(base={"PATH": "/usr/bin:/bin",
                                                    "LANG": "C.UTF-8"}, harness_tools=False))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"check": "syntax", "how": "bash -n", "ok": None,
                "detail": f"could not be checked ({type(exc).__name__})"}
    err = (p.stderr or "").strip().splitlines()
    return {"check": "syntax", "how": "bash -n", "ok": p.returncode == 0,
            "detail": "" if p.returncode == 0 else
            (err[-1].replace("bash: -c: ", "") if err else f"exit {p.returncode}")[:200]}


# Parses a code block with its language's parser. A JSON block that is not a whole
# value is retried as the members of an object.
# Returns: a syntax check dict (ok True, or False with the parser's message as detail),
#   or None for a language not parsed here.
def block_syntax(lang: str, body: str) -> dict | None:
    lang = (lang or "").lower()
    try:
        if lang == "json":
            try:
                json.loads(body)
                how = "JSON"
            except ValueError:
                # An excerpt of an object: its members, as the text shows them.
                json.loads("{" + body + "}")
                how = "JSON (the members of an object)"
        elif lang == "jsonl":
            for line in body.splitlines():
                if line.strip():
                    json.loads(line)
            how = "JSON lines"
        elif lang in ("yaml", "yml"):
            import yaml

            list(yaml.safe_load_all(body))
            how = "YAML"
        elif lang == "toml":
            import tomllib

            tomllib.loads(body)
            how = "TOML"
        elif lang in ("python", "py", "python3"):
            compile(body, "<example>", "exec", dont_inherit=True)
            how = "Python (compiled, not run)"
        else:
            return None
    except Exception as exc:  # noqa: BLE001 - any parser's refusal is the finding
        name = {"json": "JSON", "jsonl": "JSON lines", "yaml": "YAML", "yml": "YAML",
                "toml": "TOML"}.get(lang, "Python (compiled, not run)")
        return {"check": "syntax", "how": name, "ok": False,
                "detail": " ".join(str(exc).split())[:200]}
    return {"check": "syntax", "how": how, "ok": True, "detail": ""}


# Returns the syntax check of one example: block_syntax for a code block (None for an
# unparsed language), else shell_syntax.
def syntax(ex: dx.Example) -> dict | None:
    if ex.kind == "code":
        return block_syntax(ex.lang, ex.text)
    return shell_syntax(ex.text)


# ------------------------------------------------------------------ references

# Splits a command into its simple commands with doc_examples' shell reader. A command
# with a heredoc is read from its first line only.
# Inputs: usage reads text as a usage line: optional parts ([--json]) are kept and only
#   the first word of each choice (a|b) is taken.
# Returns: (program, words) for each simple command that has a program; [] when the
#   text cannot be tokenized.
def _parts(text: str, usage: bool = False) -> list[tuple[str, list[str]]]:
    code, _note = dx._comment(text.split("\n", 1)[0] if "<<" in text else text)
    if usage:
        code = re.sub(r"(\S+?)(?:\|[^\s|\]]+)+", r"\1", code)
        code = code.replace("[", " ").replace("]", " ")
    code, _inner = dx._substitutions(code)
    try:
        tokens = dx._tokens(code)
    except ValueError:
        return []
    out = []
    for seg in dx._segments(tokens):
        _a, words, _t = dx._words_of(seg)
        prog, words = dx._program(words)
        if prog:
            out.append((prog, words))
    return out


# Checks a make command against the project's Makefile: every target named exists and
# every VAR=value given is read by it.
# Returns: a reference check dict (send True when it fails), or None when the project
#   has no Makefile rules.
def _make(words: list[str], project: dx.Project) -> dict | None:
    if not project.make:
        return None
    rules = {t for t, _r in project.make}
    targets = [a for a in words[1:] if not a.startswith("-") and "=" not in a]
    given = [a.split("=", 1)[0] for a in words[1:] if "=" in a and not a.startswith("-")]
    missing = [t for t in targets if t not in rules]
    unread = [v for v in given if v not in project.make_reads]
    if missing or unread:
        return {"check": "reference", "how": "Makefile", "ok": False, "send": True,
                "detail": "; ".join([*(f"the Makefile has no target {t!r}" for t in missing),
                                     *(f"the Makefile does not read {v}" for v in unread)])}
    return {"check": "reference", "how": "Makefile", "ok": True,
            "detail": "target " + (", ".join(targets) or "(default)") + " exists"
            + (f"; it reads {', '.join(given)}" if given else "")}


# Checks what each simple command of a command example names against what defines it:
# make against the Makefile, a command a Project.clis entry matches against that CLI,
# and a pinned provider CLI against its --help when helps is given.
# Returns: the reference check dicts ([] for a code block). A known-CLI check is ok
#   unless its status is "wrong", and only "wrong" is sent back.
# Errors: through PinnedHelp.check (confinement failures from harness.runtime.untrusted).
def references(ex: dx.Example, project: dx.Project, helps: PinnedHelp | None = None
               ) -> list[dict]:
    if ex.kind == "code":
        return []
    out = []
    for prog, words in _parts(ex.text, usage=ex.fragment.startswith("a usage line")):
        if prog == "make":
            r = _make(words, project)
            if r:
                out.append(r)
            continue
        cli = next(((c, a) for c in project.clis
                    if (a := c.match(prog, words)) is not None), None)
        if cli is not None:
            got = cli[0].check(cli[1])
            if got:
                out.append({"check": "reference", "how": got["source"],
                            "ok": got["status"] != "wrong", "send": got["status"] == "wrong",
                            "status": got["status"], "detail": got["detail"]})
            continue
        if prog in PINNED and helps is not None:
            r = helps.check(prog, words[1:])
            if r:
                out.append(r)
    return out


# ------------------------------------------------------------------ pinned CLIs' help

PINNED = ("claude", "codex", "kimi")
_SECTION = re.compile(r"(?im)^\s*(commands|subcommands|available commands)\s*:\s*$")


# Returns the subcommand names listed in a --help text's "Commands:" (or
# "Subcommands:", "Available commands:") sections, including aliases after | or ",".
def commands_in(help_text: str) -> set[str]:
    names: set[str] = set()
    inside = False
    for line in help_text.splitlines():
        if _SECTION.match(line):
            inside = True
            continue
        if inside:
            if line.strip() and not line[:1].isspace():
                inside = False
                continue
            m = re.match(r"^\s{1,6}([a-z][\w-]*)((?:\s*[|,]\s*[a-z][\w-]*)*)", line)
            if m:
                names.add(m.group(1))
                names |= set(re.findall(r"[a-z][\w-]*", m.group(2)))
    return names


# Says whether flag appears in a --help text not joined to other word characters or "-".
def has_option(help_text: str, flag: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", help_text) is not None


# Reads the --help of Haskap's pinned provider CLIs (claude, codex, kimi) for one
# documentation check. Each help is run confined through harness.runtime.untrusted
# (kind DOC_EXAMPLES: no network, scratch HOME, in an empty temporary directory),
# once per (program, subcommands) key, and at most MAX_HELP runs in all.
# State: cache of (exit code, output) per key; calls counts runs; _found caches each
# program's argv and display name.
class PinnedHelp:
    # Inputs: runner(argv, timeout) replaces the confined run (tests); stop is an event
    #   whose being set stops further help runs.
    def __init__(self, runner=None, stop=None):
        self.runner = runner
        self.stop = stop
        self.cache: dict[tuple, tuple[int | None, str]] = {}
        self.calls = 0
        self._found: dict[str, tuple[list[str], str] | None] = {}

    # Returns (argv prefix, "Name version") of a pinned CLI from harness.runtime.toolchains,
    # or None when it is not installed or its toolchain record cannot be read. Cached.
    def program(self, prog: str) -> tuple[list[str], str] | None:
        if prog not in self._found:
            from harness.runtime import toolchains

            try:
                if prog == "claude":
                    t = toolchains.claude_code()
                    found = ([str(t["binary"])], f"Claude Code {t.get('version', '')}") if t \
                        else None
                elif prog == "codex":
                    from harness.subscription import native_codex

                    # The native Mac app's verified Codex there.
                    t = native_codex.installed() if native_codex.enabled() \
                        else toolchains.codex()
                    found = ([str(t["binary"])], f"Codex {t.get('version', '')}") if t else None
                else:
                    t = toolchains.kimi_code()
                    found = ([str(t["node"]), str(t["entry"])],
                             f"Kimi Code {t.get('version', '')}") if t else None
            except Exception:  # noqa: BLE001 - not installed, or unreadable: not checked
                found = None
            self._found[prog] = found
        return self._found[prog]

    # Returns the --help output (stdout and stderr) of `prog sub...`, or None when the
    # program is not installed, the run failed, exited nonzero or printed nothing, or
    # MAX_HELP or a stop was reached before it ran.
    # Errors: through harness.runtime.untrusted.run (ConfinementRefused,
    #   ProtectionUnavailable); OSError and a timeout are recorded as a failed run.
    # Side effects: runs the CLI confined (HELP_TIMEOUT); caches the result.
    def text(self, prog: str, sub: tuple[str, ...]) -> str | None:
        found = self.program(prog)
        if found is None:
            return None
        key = (prog, sub)
        if key not in self.cache:
            if self.calls >= MAX_HELP or (self.stop is not None and self.stop.is_set()):
                return None
            self.calls += 1
            argv = [*found[0], *sub, "--help"]
            try:
                if self.runner is not None:
                    p = self.runner(argv, HELP_TIMEOUT)
                else:
                    from harness.runtime import untrusted

                    with tempfile.TemporaryDirectory(prefix="haskap-docs-help-") as cwd:
                        p = untrusted.run(argv, kind=untrusted.DOC_EXAMPLES, cwd=Path(cwd),
                                          timeout=HELP_TIMEOUT)
                self.cache[key] = (p.returncode, (p.stdout or "") + (p.stderr or ""))
            except (OSError, subprocess.TimeoutExpired):
                self.cache[key] = (None, "")
        code, out = self.cache[key]
        return out if code == 0 and out.strip() else None

    # Follows the leading subcommands of `prog args` through their --help texts, then
    # checks that each option given appears in the deepest help reached or the top one.
    # A word that is not a listed subcommand ends the subcommand path (a prompt or a value).
    # Returns: a reference check dict (send False: --help is read as text), or None when
    #   the top-level --help is unavailable.
    # Errors: through text().
    def check(self, prog: str, args: list[str]) -> dict | None:
        root = self.text(prog, ())
        if root is None:
            return None
        name = self.program(prog)[1]
        path: list[str] = []
        current = root
        flags: list[str] = []
        done = False
        for a in args:
            if a.startswith("-") and len(a) > 1:
                flags.append(a.split("=", 1)[0])
                continue
            if done or a not in commands_in(current):
                done = True       # a prompt or a value: no subcommand after it
                continue
            nxt = self.text(prog, (*path, a))
            if nxt is None:
                break
            path.append(a)
            current = nxt
        where = " ".join([prog, *path])
        bad = [f for f in flags if not has_option(current, f) and not has_option(root, f)]
        how = f"{name} --help"
        if bad:
            return {"check": "reference", "how": how, "ok": False, "send": False,
                    "detail": f"{', '.join(bad)} not in `{where} --help`"}
        return {"check": "reference", "how": how, "ok": True,
                "detail": f"`{where}`" + (f" with {', '.join(flags)}" if flags else "")
                + " is in its --help"}


# ------------------------------------------------------------------ all of it

# Syntax- and reference-checks every example that was not run.
# Returns: the same list. Each example's verified is set to "executed" (result passed,
#   failed or unavailable), "reference_checked", "syntax_checked" or "not_checked", and
#   checks is set for the ones not executed. A syntax check whose ok is None is dropped;
#   a failed bash -n on a command example is marked send.
# Errors: through references().
# Side effects: mutates the examples; runs bash and pinned CLIs' --help as above.
def verify(examples: list[dx.Example], project: dx.Project, *, helps: PinnedHelp | None = None
           ) -> list[dx.Example]:
    for ex in examples:
        if ex.result in ("passed", "failed", "unavailable"):
            ex.verified = "executed"
            continue
        checks = [c for c in [syntax(ex)] if c is not None and c.get("ok") is not None]
        if checks and ex.kind == "command" and checks[0]["ok"] is False:
            checks[0]["send"] = True
        checks += references(ex, project, helps)
        ex.checks = checks
        kinds = {c["check"] for c in checks}
        ex.verified = ("reference_checked" if "reference" in kinds else
                       "syntax_checked" if "syntax" in kinds else "not_checked")
    return examples
