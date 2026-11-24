# harness/specialists/doc_haskap.py
# Purpose: Haskap's own command line, scripts and test suite, for checking its documentation's examples.
# Used by: harness.specialists.doc_examples.

# Used only for Haskap's own documentation, checked against this checkout's code
# (doc_examples.project(root, own=True); only tests/execution/test_doc_example_kinds.py
# passes own=True, the Documentation role's check does not); never for a candidate,
# whose command line may differ from the one running.
#
# Sources of what is known: the subcommands and options come from the real argparse
# (harness.cli.build_parser); a documented command is parsed with it, placeholders
# filled with a stand-in word. EFFECTS classifies each subcommand, read from its code;
# tests/execution/test_doc_example_kinds.py requires an entry for every subcommand
# argparse has and no extra ones. ./setup.sh hands over to `harness setup <command>`;
# SETUP_COMMANDS is its command list, which the same test compares with setup.sh.
# SCRIPTS covers the project scripts a Makefile recipe runs.

from __future__ import annotations

import argparse
import contextlib
import io
import re
from functools import lru_cache

SAFE = "safe"
LONG_RUNNING = "long_running"
CREDENTIALS = "requires_credentials"
EXTERNAL = "external_access"
CONSEQUENTIAL = "consequential"
UNKNOWN = "unknown"

# What each subcommand does: (class, why), or {flag: (class, why), None:
# (class, why)} when an option changes it (the first listed flag that was given
# decides; None: none of them was given). "<backup>" stands for any positional
# argument (path_of). Read from each command's code.
EFFECTS: dict[str, object] = {
    "access status": (SAFE, "reads the owner's sign-in settings (never a secret)"),
    "access sessions list": (SAFE, "lists the signed-in browsers"),
    "access sessions revoke": (CONSEQUENTIAL, "signs browsers out"),
    "access configure-sessions": (CONSEQUENTIAL, "changes how long a browser stays signed in"),
    "setup run": (CONSEQUENTIAL, ("installs system packages (with sudo) and runtimes, and "
                                  "starts Haskap")),
    "setup status": (SAFE, "reads what is installed and set up, and whether Haskap is running"),
    "setup check": (SAFE, ("checks this computer before anything is installed (installs nothing, "
                           "never runs sudo)")),
    "setup link": (CONSEQUENTIAL, "issues a new setup link for the running Haskap"),
    "setup recover-owner": (CONSEQUENTIAL, ("issues an owner-recovery link for the running "
                                            "Haskap")),
    "setup stop": (CONSEQUENTIAL, "stops the running Haskap"),
    "setup install": (CONSEQUENTIAL, ("downloads and installs a runtime into Haskap's data "
                                      "folder")),
    "models status": (SAFE, "reads each connection's local records"),
    "models list": (SAFE, ("asks each connection's own client which models it offers this "
                           "account; never a model request")),
    "profiles apply-defaults": {"--dry-run": (SAFE, "prints the mapping and changes nothing"),
                                None: (CONSEQUENTIAL, ("changes the saved Agent profiles (after "
                                                       "a backup)"))},
    "profiles restore": {"<backup>": (CONSEQUENTIAL, ("restores saved Agent profiles from a "
                                                      "backup")),
                         None: (SAFE, "lists the backups")},
    "usage refresh": (CREDENTIALS, ("reads each connected subscription's quota with its "
                                    "sign-in")),
    "usage show": (SAFE, "shows the usage last read; sends nothing"),
    "usage endpoints": (SAFE, "lists what refresh would call; sends nothing"),
    "ui": (LONG_RUNNING, "serves the browser UI until stopped"),
    "sandbox-check": (SAFE, "reports what an agent in the sandbox can reach; changes nothing"),
    # Any positional word counts as "<backup>", so list, check and install are not told apart:
    # the one that changes something decides.
    "entries": (CONSEQUENTIAL, ("lists or checks the catalog's entries, or downloads and "
                                "installs one into Haskap's data folder")),
    "host run": (CREDENTIALS, "runs a host workflow's steps on model connections"),
    "host resume": (CREDENTIALS, "runs a host workflow's remaining steps on model connections"),
    "host list": (SAFE, "lists the host runs and their states"),
    "host machines": (SAFE, ("lists the machines from their last connection test; "
                             "contacts none")),
    "host pause": (CONSEQUENTIAL, "asks a running host run to pause before its next node"),
    "host status": (SAFE, "prints a host run's status"),
    "host check": (SAFE, "checks a workflow and prints it; changes nothing"),
    "host estimate": (SAFE, ("prints a workflow's estimate from past runs and Haskap's tests; "
                             "sends nothing")),
    "host explain": (CREDENTIALS, ("asks a small model on a stopped run's connection, on its "
                                   "budget, why it needs you")),
    "host approve-action": (CONSEQUENTIAL, ("answers a running run's browser held before a "
                                            "login, a payment or a purchase")),
    "host answer": (CONSEQUENTIAL, ("answers a question a running run's entry asked you; the "
                                    "run goes on with it")),
    "host steer": (CONSEQUENTIAL, "writes a note into a running host run's next model request"),
    "host hold": (CONSEQUENTIAL, "holds one step of a running host run, or lets it go on"),
    "host publish": (EXTERNAL, "publishes an approved change to GitHub, one step at a time"),
    "host convert": {"-o": (CONSEQUENTIAL, "writes the converted workflow to a file"),
                     "--output": (CONSEQUENTIAL, "writes the converted workflow to a file"),
                     None: (SAFE, "prints the converted workflow")},
    "host import": {"-o": (CONSEQUENTIAL, "writes the imported workflow to a file"),
                    "--output": (CONSEQUENTIAL, "writes the imported workflow to a file"),
                    None: (SAFE, "prints the imported workflow")},
    "host export": {"-o": (CONSEQUENTIAL, "writes the Open Agent Spec document to a file"),
                    "--output": (CONSEQUENTIAL, "writes the Open Agent Spec document to a file"),
                    None: (SAFE, "prints the Open Agent Spec document")},
    # `harness machines` (harness.machines.cli).
    "machines list": (CONSEQUENTIAL, ("lists this PC and the machines added; the first time, "
                                      "adds this PC's Incus to Haskap's own Incus client")),
    "machines add": (EXTERNAL, ("logs in to a machine by ssh, sets it up with Ansible (Incus, "
                                "with sudo there) and adds it")),
    "machines new": (CONSEQUENTIAL, ("records a one-time join code and prints a new machine's "
                                     "cloud-init snippet")),
    "machines finish": (EXTERNAL, ("logs in to a new machine by ssh, joins its Incus to "
                                   "Haskap's client and adds it")),
    "machines check": (EXTERNAL, ("contacts a machine by ssh and its Incus, and records its "
                                  "state")),
    "machines remove": (CONSEQUENTIAL, ("removes a machine from Haskap's list and its Incus "
                                        "client")),
    # Its action is an argument, so the one entry is its furthest-reaching action's (set-up).
    "machines vm": (EXTERNAL, ("this Mac's Linux VM: set-up downloads Debian and Haskap's Linux "
                               "tools; start, stop, remove and settings change the VM; status "
                               "reads it")),
}

# ./setup.sh's own commands (its "arguments" section); any other first word
# goes to `setup run`.
SETUP_COMMANDS = ("run", "status", "stop", "link", "recover-owner", "install", "check")

# The project scripts its Makefile runs: (class, why), or {flag: ...} as above.
SCRIPTS: dict[str, object] = {
    "scripts/run_tests.py": {
        "--prune-stale": (CONSEQUENTIAL, "removes the folders of finished test runs"),
        "--write-seed": (SAFE, "rewrites the test timing seed inside the project"),
        None: (LONG_RUNNING, ("runs the test suite in parallel: much longer than one "
                              "example's time limit"))},
    "scripts/demo_ui.py": (LONG_RUNNING, "serves the demo UI until stopped"),
    "scripts/dev_ui.py": (LONG_RUNNING, "serves the UI on development state until stopped"),
}

PLACEHOLDER_WORD = "placeholder"


# Returns Haskap's real argparse parser (harness.cli.build_parser), built once and cached.
@lru_cache(maxsize=1)
def parser() -> argparse.ArgumentParser:
    from harness.cli import build_parser

    return build_parser()


# Returns a parser's subcommand parsers by name, or {} when it has none.
def _subparsers(p: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for a in p._actions:
        if isinstance(a, argparse._SubParsersAction):
            return dict(a.choices)
    return {}


# Returns the parser's action for an option word ("--x" or "--x=v"), or None.
def _option(p: argparse.ArgumentParser, word: str):
    flag = word.split("=", 1)[0]
    for a in p._actions:
        if flag in a.option_strings:
            return a
    return None


# Returns every leaf subcommand path under p (default: Haskap's parser), as
# space-joined strings such as "access sessions list" or "audit". Recursive.
def commands(p: argparse.ArgumentParser | None = None, path: tuple = ()) -> list[str]:
    p = p or parser()
    subs = _subparsers(p)
    if not subs:
        return [" ".join(path)] if path else []
    return [c for name, sp in subs.items() for c in commands(sp, (*path, name))]


# Reads argv with argparse's own tables, without parsing it.
# Returns: (the subcommand path argv names, the option flags given at its last level
#   without "=value", plus "<backup>" when any positional argument was given there).
#   The value word after an option that takes one is skipped.
def path_of(argv: list[str]) -> tuple[list[str], list[str]]:
    p = parser()
    path: list[str] = []
    flags: list[str] = []
    positionals: list[str] = []
    i = 0
    while i < len(argv):
        w = argv[i]
        i += 1
        if w.startswith("-") and w != "-":
            act = _option(p, w)
            flags.append(w.split("=", 1)[0])
            if act is not None and act.nargs != 0 and "=" not in w:
                i += 1
            continue
        subs = _subparsers(p)
        if w in subs:
            p = subs[w]
            path.append(w)
            flags, positionals = [], []
            continue
        positionals.append(w)
    return path, flags + (["<backup>"] if positionals else [])


# Classifies `harness <argv>` from EFFECTS, using the longest prefix of its
# subcommand path that has an entry.
# Returns: (class, why). UNKNOWN when argv names a command group rather than a leaf,
#   or when no prefix is in EFFECTS.
def effect(argv: list[str]) -> tuple[str, str]:
    path, given = path_of(argv)
    p = parser()
    for name in path:
        p = _subparsers(p)[name]
    if _subparsers(p):
        return UNKNOWN, (f"names the group harness {' '.join(path)}, not one of its commands ("
                         + ", ".join(_subparsers(p)) + ")")
    for n in range(len(path), 0, -1):
        e = EFFECTS.get(" ".join(path[:n]))
        if e is not None:
            return _by_flag(e, given, f"harness {' '.join(path)}")
    return UNKNOWN, "a Haskap command Haskap's table does not list"


# Returns (class, why) from an EFFECTS or SCRIPTS entry: the entry itself when it is
# a tuple; else the first flag in the entry's order that is in given; else its None entry.
def _by_flag(e, given: list[str], name: str) -> tuple[str, str]:
    if isinstance(e, tuple):
        return e[0], f"{name}: {e[1]}"
    for flag, ce in e.items():
        if flag is not None and flag in given:
            return ce[0], f"{name} {flag}: {ce[1]}"
    return e[None][0], f"{name}: {e[None][1]}"


# Parses `harness <argv>` with the real argparse, capturing its output.
# Returns: {"status", "detail"}. status is "ok" (parsed, printed help, or the only
#   invalid choice was the placeholder word), "incomplete" (a required argument or an
#   option's value left out) or "wrong" (any other argparse error, such as an unknown
#   subcommand, option or choice); detail is argparse's message cut to 200 characters
#   or a short description.
def check(argv: list[str]) -> dict:
    out = io.StringIO()
    try:
        with contextlib.redirect_stderr(out), contextlib.redirect_stdout(io.StringIO()):
            parser().parse_args(argv)
    except SystemExit as exc:
        msg = out.getvalue().strip().splitlines()
        msg = msg[-1].split("error: ", 1)[-1] if msg else ""
        if exc.code in (0, None):
            return {"status": "ok", "detail": "prints help"}
        if f"invalid choice: '{PLACEHOLDER_WORD}'" in msg:
            return {"status": "ok", "detail": "the placeholder stands for one of"
                    + msg.split("(choose from", 1)[-1].rstrip(")")}
        # A value an argument's own type check refused that is only a placeholder, or a
        # prefix whose placeholder was taken out ("entry:<id>" read as "entry:").
        if re.search(rf"argument [^:]+: '(?:{PLACEHOLDER_WORD}|[\w.-]+:)' ", msg):
            return {"status": "ok", "detail": "the placeholder stands for a value the "
                    "argument takes"}
        incomplete = ("arguments are required" in msg or "expected one argument" in msg
                      or "expected at least one argument" in msg)
        return {"status": "incomplete" if incomplete else "wrong", "detail": msg[:200]}
    return {"status": "ok", "detail": "harness " + " ".join(path_of(argv)[0])}


# Haskap's command line in the known-CLI interface doc_examples uses: match (the argv
# after the program, or None), classify and check. Stateless.
class HaskapCli:
    name = "harness"
    source = "Haskap's argparse (harness.cli.build_parser)"

    # Returns the argv after `harness`, `.venv/bin/harness`, `python -m harness[.cli]`,
    # or for `./setup.sh` the `harness setup` argv it hands over to (setup_argv);
    # None for any other command.
    def match(self, prog: str, words: list[str]) -> list[str] | None:
        first = words[0] if words else ""
        if prog == "harness" and first in ("harness", ".venv/bin/harness"):
            return list(words[1:])
        if prog in ("python", "python3") and words[1:3] in (["-m", "harness.cli"],
                                                           ["-m", "harness"]):
            return list(words[3:])
        if first in ("./setup.sh", "setup.sh"):
            return setup_argv(words[1:])
        return None

    # Returns (class, why): SAFE for no arguments or a help request, else effect(argv).
    def classify(self, argv: list[str]) -> tuple[str, str]:
        if not argv or argv[0] in ("-h", "--help", "help"):
            return SAFE, "prints help"
        return effect(argv)

    # Returns the module-level check() result for argv with placeholder words
    # (_template) replaced by PLACEHOLDER_WORD, plus "source".
    def check(self, argv: list[str]) -> dict:
        fill = [PLACEHOLDER_WORD if _template(w) else w for w in argv]
        return {**check(fill), "source": self.source}


# The project scripts Haskap's Makefile runs (SCRIPTS), in the known-CLI interface.
class HaskapScripts:
    name = "scripts"
    source = "Haskap's scripts"

    # Returns [script path without "./", its arguments...] for a script SCRIPTS lists,
    # run directly or with python/python3; None otherwise.
    def match(self, prog: str, words: list[str]) -> list[str] | None:
        rest = words[1:] if prog in ("python", "python3") else words
        if rest and rest[0].removeprefix("./") in SCRIPTS:
            return [rest[0].removeprefix("./"), *rest[1:]]
        return None

    # Returns (class, why) for the script with these arguments, from SCRIPTS.
    def classify(self, argv: list[str]) -> tuple[str, str]:
        return _by_flag(SCRIPTS[argv[0]], argv[1:], argv[0])

    # Returns None: there is nothing to check a script's arguments against.
    def check(self, argv: list[str]) -> dict | None:
        return None


# pytest on Haskap's own tests, in the known-CLI interface: the whole suite takes far
# longer than one example may; named tests are run.
class HaskapSuite:
    name = "pytest"
    source = "Haskap's tests"

    # Returns the arguments of `pytest`, `py.test` or `python -m pytest`; None otherwise.
    def match(self, prog: str, words: list[str]) -> list[str] | None:
        if prog in ("pytest", "py.test"):
            return list(words[1:])
        if prog in ("python", "python3") and words[1:3] == ["-m", "pytest"]:
            return list(words[3:])
        return None

    # Returns LONG_RUNNING when no test path is named or "tests" or "." is, else SAFE.
    # Values of -m, -k, -n, -p, -c, -o, --ignore and --deselect are not taken as paths.
    def classify(self, argv: list[str]) -> tuple[str, str]:
        paths = [a for i, a in enumerate(argv) if not a.startswith("-") and not (
            i and argv[i - 1] in ("-m", "-k", "-n", "-p", "-c", "-o", "--ignore", "--deselect"))]
        if not paths or any(a.rstrip("/") in ("tests", ".") for a in paths):
            return LONG_RUNNING, ("Haskap's whole test suite: far longer than one example's "
                                  "time limit")
        return SAFE, "runs the named tests"

    # Returns None: there is nothing to check pytest's arguments against.
    def check(self, argv: list[str]) -> dict | None:
        return None


# Returns the `harness` argv that `./setup.sh <args>` hands over to: ["setup", "--help"]
# for a help request, ["setup", <command>, ...] for one of SETUP_COMMANDS, else
# ["setup", "run", ...]. -y / --yes are dropped.
def setup_argv(args: list[str]) -> list[str]:
    if args and args[0] in ("help", "-h", "--help"):
        return ["setup", "--help"]
    rest = [a for a in args if a not in ("-y", "--yes")]
    if any(a in ("-h", "--help") for a in rest):
        return ["setup", "--help"]
    if rest and rest[0] in SETUP_COMMANDS:
        return ["setup", *rest]
    return ["setup", "run", *rest]


# Says whether a word is a placeholder to fill in: <name>, an all-caps NAME of three
# or more characters, or a word containing "..." or "…".
def _template(word: str) -> bool:
    return (word.startswith("<") and word.endswith(">")) or "..." in word or "…" in word \
        or re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", word) is not None


# Returns the known command lines doc_examples.project(own=True) uses: Haskap's CLI,
# its scripts and its test suite.
def clis() -> tuple:
    return HaskapCli(), HaskapScripts(), HaskapSuite()
