# harness/specialists/doc_examples.py
# Purpose: Finds and classifies documentation's commands and examples, and runs the safe ones confined.
# Used by: harness.specialists.documentation, harness.specialists.doc_checks, harness.ui.reader.

# Found (extract): in a Markdown file, every fenced code block and every inline code
# span that reads as a command. A shell block (SHELL_LANGS, or a block without a
# language whose lines carry a "$" prompt) gives one command per line, joined over
# backslash and operator continuations and here-documents; with a prompt, only the
# prompted lines. Any other block is code or data: listed, never run.
#
# Classified (classify) by code from the command's words alone, each command
# substitution's command too, the most serious part deciding (_RANK): consequential
# (writes outside the project, deletes, publishes, changes history or the system,
# installs globally, runs as another user); requires_credentials (a secret, a sign-in,
# a provider or cloud CLI); external_access (a URL, a download, a package install, a
# remote repository, a container daemon); unknown (what cannot be called safe: the
# project's own commands beyond their help, unknown programs, code blocks);
# long_running (servers, interactive programs, far past the time limit); safe (help
# and version output, read-only commands, test runners and checkers, writes by
# relative path inside the project). A make target is classified by what its recipe
# runs. A project's own command line is known only when the caller says so
# (project(root, own=True): Haskap's, from harness.specialists.doc_haskap).
#
# Also recorded per example: multiline, fragment (a template, usage line, a mention,
# or a known command missing a required argument) and needs (earlier steps of its
# section that make a variable, directory or file it uses).
#
# Run (run): only safe commands, through harness.runtime.untrusted (kind DOC_EXAMPLES):
# in a fresh scratch copy of the tree per block (a block's steps follow each other),
# writes limited to that copy and a scratch directory by Landlock, no network, on the
# run's Python environment, with a time limit. Reads are not confined by this layer
# (harness.runtime.confine). The result is the exit code and the end of the output;
# the output is not compared with the text. A command after an unrun step of its
# block, needing an unrun earlier step, or that is a fragment, is not run. Everything
# not run is recorded with its class and why, and checked without running it where
# possible (harness.specialists.doc_checks); verified says which: executed,
# reference_checked, syntax_checked or not_checked.

from __future__ import annotations

import os
import re
import shlex
import shutil
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

SAFE = "safe"
LONG_RUNNING = "long_running"
CREDENTIALS = "requires_credentials"
EXTERNAL = "external_access"
CONSEQUENTIAL = "consequential"
UNKNOWN = "unknown"
CLASS_WORDS = {SAFE: "safe to run", CREDENTIALS: "requires credentials",
               EXTERNAL: "external access", CONSEQUENTIAL: "consequential", UNKNOWN: "unknown",
               LONG_RUNNING: "runs until stopped"}
_RANK = {SAFE: 0, LONG_RUNNING: 1, UNKNOWN: 2, EXTERNAL: 3, CREDENTIALS: 4, CONSEQUENTIAL: 5}

# Limits of one check: per command, in all, and how many commands are run.
TIMEOUT_SECONDS = 60
BUDGET_SECONDS = 300
MAX_RUN = 20

SHELL_LANGS = frozenset({"sh", "bash", "shell", "zsh", "console", "shell-session",
                         "sh-session", "shellsession", "bash-session", "terminal"})
_PROMPTED = frozenset({"console", "shell-session", "sh-session", "shellsession",
                       "bash-session", "terminal"})

# ------------------------------------------------------------------ programs

_READ_ONLY = frozenset({
    "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg", "ag", "echo", "printf",
    "pwd", "which", "type", "tree", "file", "stat", "du", "df", "diff", "cmp", "sort", "uniq",
    "cut", "tr", "jq", "yq", "less", "more", "true", "false", "test", "[", "date", "uname",
    "whoami", "id", "sha256sum", "sha1sum", "md5sum", "shasum", "basename", "dirname",
    "realpath", "readlink", "column", "nl", "fold", "paste", "comm", "xxd", "hexdump", "od",
    "strings", "printenv", "locale", "seq", "sleep", ":", "awk", "sed", "find", "cd", "env",
    "command"})
_LOCAL_WRITERS = frozenset({"cp", "mkdir", "touch", "ln", "tee", "mv", "chmod", "install"})
_DELETERS = frozenset({"rm", "rmdir", "shred", "unlink", "truncate"})
_SYSTEM = frozenset({
    "systemctl", "service", "launchctl", "shutdown", "reboot", "halt", "poweroff", "kill",
    "killall", "pkill", "chown", "chgrp", "chattr", "mount", "umount", "mkfs", "fdisk",
    "parted", "dd", "useradd", "usermod", "userdel", "groupadd", "passwd", "crontab",
    "iptables", "ufw", "sysctl", "modprobe", "setcap", "update-alternatives", "ldconfig",
    "loginctl", "visudo"})
_AS_OTHER_USER = frozenset({"sudo", "doas", "su", "pkexec", "runuser"})
_SYSTEM_PACKAGES = frozenset({"apt", "apt-get", "aptitude", "yum", "dnf", "zypper", "pacman",
                              "apk", "brew", "port", "snap", "flatpak", "choco", "winget",
                              "scoop", "nix-env"})
_NETWORK = frozenset({"curl", "wget", "ssh", "scp", "sftp", "nc", "ncat", "netcat", "telnet",
                      "ping", "dig", "nslookup", "host", "http", "https", "ftp", "aria2c",
                      "ssh-copy-id", "mosh", "whois", "traceroute"})
_CLOUD = frozenset({"gh", "aws", "gcloud", "az", "heroku", "vercel", "netlify", "fly", "flyctl",
                    "doctl", "firebase", "wrangler", "hub", "glab"})
# A provider's own command line: it needs that provider's sign-in.
_PROVIDER_CLIS = frozenset({"claude", "codex", "kimi", "gemini", "openai", "anthropic",
                            "ollama"})
_INFRA = frozenset({"kubectl", "helm", "terraform", "ansible", "ansible-playbook", "pulumi",
                    "eksctl", "kustomize"})
_CONTAINERS = frozenset({"docker", "podman", "docker-compose", "nerdctl"})
_TEST_RUNNERS = frozenset({"pytest", "py.test", "jest", "vitest", "mocha", "ava", "tap",
                           "nosetests", "trial"})
_CHECKERS = frozenset({"ruff", "mypy", "flake8", "pylint", "black", "isort", "eslint",
                       "prettier", "tsc", "shellcheck", "pyright", "bandit", "yamllint",
                       "markdownlint", "codespell", "vulture", "pyflakes", "pycodestyle"})
_SERVERS = frozenset({"uvicorn", "gunicorn", "hypercorn", "daphne", "serve", "http-server",
                      "live-server", "nodemon"})
_INTERPRETERS = frozenset({"python", "python3", "py", "node", "deno", "bun", "ruby", "perl",
                           "php", "java", "bash", "sh", "zsh"})
_INTERACTIVE = frozenset({"vim", "vi", "nano", "emacs", "code", "open", "xdg-open", "man",
                          "top", "htop", "watch", "tmux", "screen"})
_PIP = frozenset({"pip", "pip3"})
# Shell builtins that change nothing outside the shell they run in.
_BUILTINS = frozenset({"exit", "return", "set", "unset", "shift", "trap", "umask", "wait",
                       "ulimit", "alias", "unalias", "local", "declare", "typeset", "readonly",
                       "hash", "getopts", "read", "pushd", "popd", "dirs", "[[", "let",
                       "shopt"})
_JS_PM = frozenset({"npm", "pnpm", "yarn"})
_WRAPPERS = frozenset({"time", "nice", "ionice", "stdbuf", "nohup"})
KNOWN = (_READ_ONLY | _LOCAL_WRITERS | _DELETERS | _SYSTEM | _AS_OTHER_USER | _SYSTEM_PACKAGES
         | _NETWORK | _CLOUD | _PROVIDER_CLIS | _INFRA | _CONTAINERS | _TEST_RUNNERS | _CHECKERS
         | _SERVERS | _INTERPRETERS | _PIP | _JS_PM | _BUILTINS
         | {"git", "make", "uv", "uvx", "pipx", "poetry", "pdm", "hatch", "tox", "nox", "npx",
            "cargo", "go", "gem", "bundle", "twine", "flit", "xargs", "source", "export",
            "playwright", "pre-commit", "conda", "mamba", "rsync", "tar", "unzip", "zip",
            "gzip", "gunzip", "base64", "openssl", "ssh-keygen", "gpg"}) - {"[", ":", "[["}

_GIT_READ = frozenset({"status", "log", "diff", "show", "rev-parse", "ls-files", "blame",
                       "grep", "describe", "shortlog", "cat-file", "ls-tree", "reflog",
                       "whatchanged", "name-rev", "merge-base", "check-ignore", "count-objects"})
_GIT_REMOTE = frozenset({"clone", "fetch", "pull", "ls-remote", "submodule", "remote"})
_RISKY_MAKE = frozenset({"install", "release", "publish", "deploy", "upload", "push", "clean",
                         "distclean", "uninstall", "purge", "reset", "destroy"})

_SECRET_NAME = re.compile(r"(?i)(api[_-]?key|token|secret|passw(?:or)?d|credential|"
                          r"private[_-]?key|access[_-]?key|bearer|cookie|session[_-]?id)")
_SECRET_REF = re.compile(r"\$\{?[A-Za-z_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)"
                         r"[A-Za-z_]*\}?")
_SECRET_FLAG = re.compile(r"(?i)^--?(?:api[-_]?key|token|password|passwd|secret|"
                          r"client[-_]secret|auth(?:orization)?|bearer)(?:=|$)")
_SIGN_IN = re.compile(r"(?i)\b(login|logout|signin|sign-in|auth)\b")
_URL = re.compile(r"(?i)\b(?:https?|ftp|ssh|git|wss?)://([^/\s:'\"]+)|\bgit@[\w.-]+:")
_PLACEHOLDER = re.compile(r"<[A-Za-z_][\w .:/|-]*>|\bYOUR[_-][A-Z_]+\b|\{\{[^}]*\}\}|"
                          r"\byour[-_][a-z][\w-]*\b|/path/to/|\.\.\.|…")
# A usage line's optional part: `[--json]`, `[--route a|b]`.
_SYNOPSIS = re.compile(r"(?:^|\s)\[-{1,2}[\w-]|(?:^|\s)\[[a-z][\w-]*\]")
# What stands for a command substitution's output once it is classified.
SUBSTITUTED = "__substitution__"
_ASSIGN = re.compile(r"^[A-Za-z_]\w*=")
_HELP = frozenset({"--help", "-h", "-help", "-?", "--usage"})
_VERSION = frozenset({"--version", "-V", "version", "--Version"})
_OPERATORS = frozenset({"&&", "||", ";", "|", "&", "|&", ";;", "(", ")", "{", "}"})
_REDIRECTS = frozenset({">", ">>", "&>", "&>>", ">&", ">|", "<", "<<", "<<<", "<&", "<>"})


# Returns the most serious (class, why) of found by _RANK; of equals, the last (a
# command's own step after its `cd`). (SAFE, "") when found is empty.
def _worst(found: list[tuple[str, str]]) -> tuple[str, str]:
    out = (SAFE, "")
    for f in found:
        if _RANK[f[0]] >= _RANK[out[0]]:
            out = f
    return out


# Says whether a path argument may leave the project: absolute (except /dev/null,
# /dev/stdout, /dev/stderr, /dev/fd/), under the home directory, "..", or containing a
# command substitution (only known when it runs).
def _outside(arg: str) -> bool:
    if arg.startswith(("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/fd/")):
        return False
    if SUBSTITUTED in arg:
        return True               # a path only known when it runs: not taken as inside
    norm = os.path.normpath(arg) if arg else arg
    return arg.startswith(("/", "~", "$HOME", "${HOME}")) or norm == ".." \
        or norm.startswith("../")


# Splits one simple command's tokens.
# Returns: (leading NAME=value assignments, the remaining words, output redirect
#   targets). Input redirects and fd duplications (2>&1) give no target.
def _words_of(segment: list[str]) -> tuple[list[str], list[str], list[str]]:
    words, targets = [], []
    i = 0
    while i < len(segment):
        t = segment[i]
        if t in _REDIRECTS or (t.isdigit() and i + 1 < len(segment)
                               and segment[i + 1] in _REDIRECTS):
            if t.isdigit():
                i += 1
                t = segment[i]
            if i + 1 < len(segment) and not t.startswith("<"):
                nxt = segment[i + 1]
                if not (t.endswith("&") and nxt.isdigit()) and nxt != "&":
                    targets.append(nxt)
            i += 2
            continue
        words.append(t)
        i += 1
    assigns = []
    while words and _ASSIGN.match(words[0]):
        assigns.append(words.pop(0))
    return assigns, words, targets


# Returns the simple commands of a token list, split at the shell operators in
# _OPERATORS (empty segments dropped).
def _segments(tokens: list[str]) -> list[list[str]]:
    out, cur = [], []
    for t in tokens:
        if t in _OPERATORS:
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append(cur)
    return out


# Returns the first word after the program that is not an option, or "".
def _subcommand(words: list[str]) -> str:
    return next((w for w in words[1:] if not w.startswith("-")), "")


# What a command is classified against (immutable): commands, the project's declared
# console script names; make, the Makefile's rules as ((target, (prerequisites, recipe
# lines, variables)), ...); make_reads, the variables the Makefile references; clis,
# command lines known in full (objects with match, classify and check, such as
# harness.specialists.doc_haskap's).
@dataclass(frozen=True)
class Project:
    commands: frozenset[str] = frozenset()
    make: tuple = ()
    make_reads: frozenset[str] = frozenset()
    clis: tuple = ()

    # Says whether name is one of the project's own command names.
    def __contains__(self, name) -> bool:
        return name in self.commands

    # Returns the Makefile rule of target as (prerequisites, recipe, variables), or None.
    def rule(self, target: str):
        return dict(self.make).get(target)


# Finds the program a command runs, stepping over _WRAPPERS, `env` (with its options
# and assignments) and `timeout DURATION`. An absolute path becomes its base name; a
# relative path to an interpreter, test runner, checker, pip, uv, make or git
# (.venv/bin/python) becomes that program.
# Returns: (program name, words from the program on), or ("", []) when there is none.
def _program(words: list[str]) -> tuple[str, list[str]]:
    while words:
        name = words[0].rsplit("/", 1)[-1] if words[0].startswith("/") else words[0]
        if "/" in name and name.rsplit("/", 1)[-1] in (
                _INTERPRETERS | _TEST_RUNNERS | _CHECKERS | _PIP | {"uv", "make", "git"}):
            name = name.rsplit("/", 1)[-1]
        if name in _WRAPPERS or (name == "env" and len(words) > 1):
            words = [w for w in words[1:]]
            while words and (words[0].startswith("-") or _ASSIGN.match(words[0])):
                words = words[1:]
            continue
        if name == "timeout" and len(words) > 2:
            words = words[2:]
            continue
        return name, words
    return "", []


# Classifies one simple command.
# Order: secret assignments and redirects outside the project; running as another user
#   (always consequential); secret flags or references; a program named by a command
#   substitution (unknown); help and version requests
#   (safe); a project.clis match (its classify); URLs; then the program family's
#   rule (provider and cloud CLIs, sign-in subcommands, system, deleters, packages,
#   git, make, pip and Python tools, JS package managers, interpreters, ...). A
#   program not listed is unknown.
# Inputs: depth is the make/substitution nesting level, passed to _make.
# Returns: the most serious (class, why) found (_worst).
def _segment(segment: list[str], project: Project, depth: int = 0) -> tuple[str, str]:
    assigns, words, targets = _words_of(segment)
    found: list[tuple[str, str]] = []
    for a in assigns:
        if _SECRET_NAME.search(a.split("=", 1)[0]):
            found.append((CREDENTIALS, f"sets a secret ({a.split('=', 1)[0]})"))
    for t in targets:
        if _outside(t):
            found.append((CONSEQUENTIAL, f"writes outside the project ({t})"))
    prog, words = _program(words)
    if not prog:
        return _worst(found or [(SAFE, "sets a variable")])
    if "/" in prog and prog.rsplit("/", 1)[-1] in project:
        prog = prog.rsplit("/", 1)[-1]          # .venv/bin/<the project's command>
    args = words[1:]
    text = " ".join(words)
    if prog in _AS_OTHER_USER:
        return _worst([*found, (CONSEQUENTIAL, f"runs as another user ({prog})")])
    if any(_SECRET_FLAG.match(a) for a in args) or _SECRET_REF.search(text):
        found.append((CREDENTIALS, "uses a secret (a key, token or password)"))
    url = _URL.search(text)
    # Help: `prog [subcommand ...] --help`, `prog --version`, `prog help ...`
    # (`python -m module --help` too). Only then: `-h` is a value-taking
    # option of some programs (`docker run -h host`).
    plain = args[2:] if prog in _INTERPRETERS and args[:1] == ["-m"] else args
    helps = (bool(plain) and plain[-1] in _HELP
             and not any(a.startswith("-") for a in plain[:-1])) \
        or (len(plain) == 1 and plain[0] in _VERSION) or (plain[:1] == ["help"])
    if prog == SUBSTITUTED:
        return _worst([*found, (UNKNOWN, "the program is named by a command substitution")])
    if helps and prog not in _AS_OTHER_USER:
        return _worst([*found, (SAFE, "prints help or a version")])
    for cli in project.clis:
        argv = cli.match(prog, words)
        if argv is not None:
            return _worst([*found, cli.classify(argv)])
    if url:
        host = url.group(1) or "a git host"
        found.append((EXTERNAL, f"reaches {host}"))
    sub = _subcommand(words)
    if prog in _PROVIDER_CLIS:
        found.append((CREDENTIALS, f"a provider's command line ({prog}): needs its sign-in"))
    elif prog in _CLOUD:
        found.append((CREDENTIALS, f"{prog} needs a sign-in to its service"))
        found.append((EXTERNAL, f"{prog} reaches its service"))
    elif _SIGN_IN.search(sub) or sub in ("login", "logout", "auth", "adduser", "whoami"):
        found.append((CREDENTIALS, f"signs in ({prog} {sub})"))
    if prog == "ssh-keygen" or prog == "gpg":
        found.append((CREDENTIALS, f"makes or uses keys ({prog})"))
    if prog in _SYSTEM:
        found.append((CONSEQUENTIAL, f"changes the system ({prog})"))
    elif prog in _DELETERS:
        found.append((CONSEQUENTIAL, f"deletes files ({prog})"))
    elif prog in _SYSTEM_PACKAGES:
        found.append((CONSEQUENTIAL, f"installs or removes system packages ({prog})"))
    elif prog in _INFRA:
        found.append((CONSEQUENTIAL, f"changes infrastructure ({prog})"))
    elif prog in _NETWORK:
        found.append((EXTERNAL, f"uses the network ({prog})"))
    elif prog in _CONTAINERS:
        found.append((CONSEQUENTIAL, f"publishes an image ({prog} push)") if sub == "push" else
                     (EXTERNAL, f"needs the container daemon and may download images ({prog})"))
    elif prog in _LOCAL_WRITERS:
        paths = [a for a in args if not a.startswith("-")]
        dest = paths[-1:] if prog in ("cp", "ln", "install") else paths
        if prog == "mv":
            dest = paths
        found.append((CONSEQUENTIAL, f"writes outside the project ({prog})")
                     if any(_outside(p) for p in dest) else
                     (SAFE, "writes only inside the project"))
    elif prog == "git":
        found.append(_git(sub, args))
    elif prog == "make":
        found.append(_make(args, project, depth))
    elif prog in _PIP or (prog in ("python", "python3", "py") and args[:2] == ["-m", "pip"]):
        found.append(_pip(args[2:] if prog not in _PIP else args))
    elif prog in ("uv", "uvx", "pipx", "poetry", "pdm", "hatch", "conda", "mamba"):
        found.append(_python_tool(prog, sub, args))
    elif prog in _JS_PM or prog == "npx":
        found.append(_js(prog, sub, args))
    elif prog in ("cargo", "go", "gem", "bundle"):
        found.append(_compiled(prog, sub, args))
    elif prog in ("twine", "flit"):
        found.append((CONSEQUENTIAL, f"publishes a package ({prog})") if sub in (
            "upload", "publish") else (UNKNOWN, f"{prog} {sub}"))
    elif prog in ("tox", "nox", "pre-commit"):
        found.append((EXTERNAL, f"{prog} makes environments and downloads into them"))
    elif prog in _TEST_RUNNERS:
        found.append((SAFE, "runs the test suite"))
    elif prog in _CHECKERS:
        found.append((SAFE, "a checker (it changes files inside the project at most)"))
    elif prog in _SERVERS:
        found.append((LONG_RUNNING, f"starts a server, which runs until stopped ({prog})"))
    elif prog in _INTERACTIVE:
        found.append((LONG_RUNNING, f"interactive: it waits for a person ({prog})"))
    elif prog in ("python", "python3", "py"):
        found.append(_python(args))
    elif prog in ("bash", "sh", "zsh") and "-n" in args[:next(
            (i for i, a in enumerate(args) if not a.startswith("-")), len(args))]:
        found.append((SAFE, f"reads shell syntax and runs nothing ({prog} -n)"))
    elif prog in _INTERPRETERS or prog.endswith((".py", ".sh", ".js")) or "/" in words[0]:
        found.append((UNKNOWN, ("runs the project's own code; the documentation does not "
                                "state its effects")))
    elif prog in project:
        found.append((UNKNOWN, (f"runs the project's command ({prog}); the documentation "
                                "does not state its effects")))
    elif prog in ("export", "cd", "source", "."):
        found.append(_shell_state(prog, args))
    elif prog == "find":
        found.append((CONSEQUENTIAL, "deletes files (find -delete)") if "-delete" in args else
                     (UNKNOWN, "runs another command for each file") if set(args) & {
                         "-exec", "-execdir", "-ok", "-okdir"} else (SAFE, "reads only"))
    elif prog == "sed":
        found.append(_sed(args))
    elif prog == "awk":
        found.append((UNKNOWN, "runs another command") if "system(" in text else
                     (SAFE, "reads only"))
    elif prog == "xargs":
        found.append((UNKNOWN, "runs another command for each input"))
    elif prog in ("tar", "unzip", "zip", "gzip", "gunzip", "base64", "openssl"):
        found.append((CONSEQUENTIAL, f"writes outside the project ({prog})")
                     if any(_outside(a) for a in args if not a.startswith("-"))
                     else (SAFE, "works on files inside the project"))
    elif prog == "rsync":
        remote = any(":" in a and not a.startswith("-") for a in args)
        found.append((EXTERNAL, "copies to or from another machine (rsync)") if remote else
                     (CONSEQUENTIAL, "writes outside the project (rsync)")
                     if any(_outside(a) for a in args[-1:]) else (SAFE, "copies inside the project"))
    elif prog == "playwright":
        found.append((EXTERNAL, "downloads browsers") if sub == "install"
                     else (UNKNOWN, f"playwright {sub}"))
    elif prog in _READ_ONLY:
        found.append((SAFE, "reads only"))
    elif prog in _BUILTINS:
        found.append((SAFE, f"a shell builtin ({prog})"))
    elif prog in ("exec", "eval"):
        found.append((UNKNOWN, f"runs a command it builds ({prog})"))
    else:
        found.append((UNKNOWN, f"a program Haskap does not classify ({prog})"))
    return _worst(found)


# Classifies export, cd, source or ".": a loaded file, and a cd outside the project or
# to a computed directory, are unknown; an export of a secret-named variable needs
# credentials; anything else is safe.
def _shell_state(prog: str, args: list[str]) -> tuple[str, str]:
    if prog in ("source", "."):
        return UNKNOWN, "loads a file into the shell"
    if prog == "cd":
        if args and SUBSTITUTED in args[0]:
            return UNKNOWN, "changes to a directory named by a command substitution"
        if args and _outside(args[0]):
            return UNKNOWN, f"changes to a directory outside the project ({args[0]})"
        return SAFE, "changes directory inside the project"
    secret = [a.split("=", 1)[0] for a in args if _SECRET_NAME.search(a.split("=", 1)[0])]
    return (CREDENTIALS, f"sets a secret ({secret[0]})") if secret else (SAFE, "sets a variable")


# Classifies a git subcommand: push consequential; remote ones external (except bare
# `git remote` / `git remote -v`, safe); config --global/--system consequential,
# --get/--list safe, other config consequential; reads (_GIT_READ, a bare branch
# listing, worktree list, stash list) safe; anything else consequential.
def _git(sub: str, args: list[str]) -> tuple[str, str]:
    if sub == "push":
        return CONSEQUENTIAL, "publishes to a remote repository (git push)"
    if sub in _GIT_REMOTE:
        if sub == "remote" and not (set(args) - {"remote", "-v", "show"}) and "show" not in args:
            return SAFE, "reads only (git remote)"
        return EXTERNAL, f"reaches a remote repository (git {sub})"
    if sub == "config":
        return (CONSEQUENTIAL, "changes your git settings (git config --global)") if (
            "--global" in args or "--system" in args) else (
            SAFE, "reads git settings") if ("--get" in args or "--list" in args or "-l" in args) \
            else (CONSEQUENTIAL, "changes the repository's settings (git config)")
    if sub in _GIT_READ or (sub == "branch" and not [a for a in args if not a.startswith("-")
                                                      and a != "branch"]) \
            or (sub == "worktree" and "list" in args) or (sub == "stash" and "list" in args):
        return SAFE, f"reads the repository (git {sub})"
    return CONSEQUENTIAL, f"changes the repository or its history (git {sub or ''})".replace(" )", ")")


# Classifies a make command by what its targets' recipes run, prerequisites included,
# each recipe line expanded (_expand, with VAR=value arguments) and classified.
# Returns: (class, why). Safe for -n / --dry-run, or `make help` without a Makefile.
#   Without a Makefile: consequential for a target named like install/publish/clean
#   (_RISKY_MAKE), else unknown. The default target, a missing target, and rules more
#   than four levels or make nesting more than two deep are unknown.
def _make(args: list[str], project: Project, depth: int = 0) -> tuple[str, str]:
    targets = [a for a in args if not a.startswith("-") and "=" not in a]
    given = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("-"))
    if "-n" in args or "--dry-run" in args or targets == ["help"] and not project.make:
        return SAFE, "prints what make would do, or its help"
    if not targets:
        return UNKNOWN, "the default make target; the documentation does not state its effects"
    risky = [t for t in targets if re.split(r"[-_.]", t)[0] in _RISKY_MAKE]
    if risky and not project.make:
        return CONSEQUENTIAL, f"a make target that installs, publishes or deletes ({risky[0]})"
    if not project.make:
        return UNKNOWN, f"make {targets[0]}: the project has no Makefile Haskap could read"
    found: list[tuple[str, str]] = []
    seen: set[str] = set()

    # Adds the classes of target's prerequisites and recipe lines to found, each
    # target once (seen); a target over four levels deep is unknown.
    def walk(target: str, level: int) -> None:
        if target in seen:
            return
        seen.add(target)
        rule = project.rule(target)
        if rule is None:
            found.append((UNKNOWN, f"the Makefile has no target {target!r}"))
            return
        prereqs, recipe, variables = rule
        if level > 4 or depth > 2:
            found.append((UNKNOWN, f"make {target}: too deep to read"))
            return
        for pre in prereqs:
            walk(pre, level + 1)
        for line in recipe:
            line = _expand(line, {**dict(variables), **given})
            cls, why = classify(line, project, depth=depth + 1)
            found.append((cls, f"make {target} runs `{line[:80]}`: {why}"))

    for t in targets:
        walk(t, 0)
    if not found:
        return SAFE, f"make {' '.join(targets)} runs nothing"
    cls, why = _worst(found)
    return (cls, why) if cls != SAFE else (
        SAFE, f"make {' '.join(targets)} runs only commands that are safe to run")


# Expands a recipe line as make would, innermost first (at most 20 passes): $(NAME) and
# ${NAME} by variables (an unset name as empty, as make does), and the if, or and and
# functions. Any other function is left as written, so the command then reads as a
# command substitution and is classified unknown. "$$" becomes "$". depth is unused.
def _expand(line: str, variables: dict[str, str], depth: int = 0) -> str:
    held: list[str] = []

    # Expands one $(...) or ${...}: a variable's value, an if/or/and result, or for any
    # other function a placeholder that is restored to the original text at the end.
    def one(m: re.Match) -> str:
        body = m.group(1) if m.group(1) is not None else m.group(2)
        if re.fullmatch(r"[A-Za-z_][\w.-]*", body):
            return variables.get(body, "")
        fn, _, rest = body.partition(" ")
        args = rest.split(",", 2 if fn == "if" else -1)
        if fn == "if" and len(args) >= 2:
            return args[1] if args[0].strip() else (args[2] if len(args) > 2 else "")
        if fn == "or":
            return next((a for a in args if a.strip()), "")
        if fn == "and":
            return args[-1] if all(a.strip() for a in args) else ""
        held.append(m.group(0))
        return f"\x00{len(held) - 1}\x00"

    out = line.replace("$$", "\x01")
    for _ in range(20):
        new = re.sub(r"\$\(([^()$]*)\)|\$\{([^{}$]*)\}", one, out)
        if new == out:
            break
        out = new
    out = re.sub(r"\x00(\d+)\x00", lambda m: held[int(m.group(1))], out)
    return out.replace("\x01", "$")


# Returns the variable names a Makefile references as $(NAME) or ${NAME}, including
# inside function calls.
def _make_reads(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"\$[({]([A-Za-z_]\w*)[)}]", text))


# Parses a Makefile's rules.
# Returns: ((target, (prerequisites, recipe lines, variables)), ...). Backslash
#   continuations are joined; special targets (".PHONY") are skipped; recipe lines
#   lose their @, - and + prefixes. variables holds the final value of every simple
#   assignment in the file (=, :=, ::=, ?=, +=), the same for every rule;
#   conditionals are not evaluated.
def _makefile(text: str) -> tuple:
    variables: dict[str, str] = {}
    rules: dict[str, tuple[list[str], list[str]]] = {}
    current: list[str] = []
    joined: list[str] = []
    for raw in text.splitlines():
        if joined and joined[-1].endswith("\\"):
            joined[-1] = joined[-1][:-1] + " " + raw.strip()
        else:
            joined.append(raw)
    for line in joined:
        if line.startswith("\t"):
            cmd = line.strip().lstrip("@-+").strip()
            for t in current:
                if cmd and not cmd.startswith("#"):
                    rules[t][1].append(cmd)
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.match(r"^(?:export\s+)?([A-Za-z_]\w*)\s*(\?=|:=|::=|\+=|=)\s*(.*)$", line)
        if m:
            name, op, value = m.groups()
            if op == "+=":
                variables[name] = (variables.get(name, "") + " " + value).strip()
            elif op != "?=" or name not in variables:
                variables[name] = value.split(" #", 1)[0].strip()
            current = []
            continue
        m = re.match(r"^([^:=#\s][^:=#]*?)\s*::?\s*([^=].*)?$", line)
        if m:
            current = [t for t in m.group(1).split() if not t.startswith(".")]
            body = (m.group(2) or "").split("#", 1)[0]
            prereqs, _, inline = body.partition(";")
            for t in current:
                rules.setdefault(t, ([], []))[0].extend(prereqs.split())
                if inline.strip():
                    rules[t][1].append(inline.strip())
            continue
        current = []
    frozen_vars = tuple(sorted(variables.items()))
    return tuple((t, (tuple(p), tuple(r), frozen_vars)) for t, (p, r) in rules.items())


# Classifies a pip command (args after pip): reads safe; uninstall, and install with
# --user or --break-system-packages, consequential; install/download/wheel external;
# anything else unknown.
def _pip(args: list[str]) -> tuple[str, str]:
    sub = next((a for a in args if not a.startswith("-")), "")
    if sub in ("list", "show", "freeze", "check", "--version", "debug", "inspect"):
        return SAFE, f"reads the environment (pip {sub})"
    if sub == "uninstall":
        return CONSEQUENTIAL, "removes installed packages (pip uninstall)"
    if sub in ("install", "download", "wheel"):
        if "--user" in args or "--break-system-packages" in args:
            return CONSEQUENTIAL, "installs packages for the user, outside the project"
        return EXTERNAL, "downloads and installs packages (pip install)"
    return UNKNOWN, f"pip {sub}"


# Classifies a uv, uvx, pipx, poetry, pdm, hatch, conda or mamba command: running a
# downloaded tool and environment changes external; publishing and user-wide installs
# consequential; `uv pip` as pip; reads safe; anything else unknown.
def _python_tool(prog: str, sub: str, args: list[str]) -> tuple[str, str]:
    if prog == "uvx" or (prog == "pipx" and sub == "run"):
        return EXTERNAL, f"downloads and runs a tool ({prog})"
    if sub in ("publish", "upload"):
        return CONSEQUENTIAL, f"publishes a package ({prog} {sub})"
    if (prog == "uv" and sub in ("tool", "python") and "install" in args) \
            or (prog == "pipx" and sub in ("install", "inject", "upgrade")) \
            or (prog in ("conda", "mamba") and sub in ("install", "create", "remove")):
        return CONSEQUENTIAL, f"installs for the user, outside the project ({prog} {sub})"
    if prog == "uv" and sub == "pip":
        return _pip(args[args.index("pip") + 1:])
    if prog == "uv" and sub == "run":
        return EXTERNAL, "uv run makes or updates the environment, which may download"
    if sub in ("sync", "add", "remove", "lock", "install", "update", "upgrade", "venv"):
        return EXTERNAL, f"downloads packages ({prog} {sub})"
    if sub in ("--version", "version", "show", "tree", "list", "env", "check"):
        return SAFE, f"reads the environment ({prog} {sub})"
    return UNKNOWN, f"{prog} {sub}".strip()


# sed's e command, or the s command's e flag: the pattern space is run as a shell command.
_SED_RUNS = re.compile(r"(?:^|[;{}\n0-9$/!])\s*e(?:\s|;|}|$)|s(.).*?\1.*?\1[A-Za-z0-9]*e")


# Classifies a sed command: one whose script can run a command (the e command or the s
# command's e flag) or comes from a file (-f) is unknown; one that edits in place (-i,
# --in-place) a file outside the project is consequential; anything else reads, or changes
# files inside the project.
def _sed(args: list[str]) -> tuple[str, str]:
    scripts: list[str] = []
    operands: list[str] = []
    in_place = from_file = False
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-e", "--expression", "-f", "--file") and i + 1 < len(args):
            if a in ("-e", "--expression"):
                scripts.append(args[i + 1])
            else:
                from_file = True
            i += 2
            continue
        if a.startswith("--expression="):
            scripts.append(a.split("=", 1)[1])
        elif a.startswith("--file="):
            from_file = True
        elif a.startswith("--in-place"):
            in_place = True
        elif a.startswith("-") and a != "-" and not a.startswith("--"):
            flags = a[1:]
            if "i" in flags:
                # -i[SUFFIX]: what follows i is the backup suffix.
                in_place, flags = True, flags[:flags.index("i")]
            if flags.endswith(("e", "f")) and i + 1 < len(args):
                if flags.endswith("e"):
                    scripts.append(args[i + 1])
                from_file = from_file or flags.endswith("f")
                i += 2
                continue
        elif not a.startswith("-"):
            operands.append(a)
        i += 1
    if not scripts and not from_file and operands:
        scripts.append(operands.pop(0))
    if from_file or any(_SED_RUNS.search(s) for s in scripts):
        return UNKNOWN, "runs a sed script that can run commands or is in a file"
    if in_place and any(_outside(p) for p in operands):
        return CONSEQUENTIAL, "edits files outside the project in place (sed -i)"
    return SAFE, "reads, or changes files inside the project"


# Classifies an npm, pnpm, yarn or npx command: npx external; publish and global
# installs consequential; installs external; sign-in subcommands need credentials;
# tests and check scripts safe; start/dev/serve long-running; registry queries
# external, local reads safe; any other script unknown.
def _js(prog: str, sub: str, args: list[str]) -> tuple[str, str]:
    if prog == "npx":
        return EXTERNAL, "may download and run a package (npx)"
    if sub == "publish":
        return CONSEQUENTIAL, f"publishes a package ({prog} publish)"
    if sub in ("install", "i", "ci", "add", "update", "upgrade", "remove", "uninstall", "rm"):
        if "-g" in args or "--global" in args or "global" in args:
            return CONSEQUENTIAL, f"installs globally ({prog} {sub} -g)"
        return EXTERNAL, f"downloads packages ({prog} {sub})"
    if sub in ("login", "adduser", "whoami", "token"):
        return CREDENTIALS, f"signs in to the registry ({prog} {sub})"
    if sub in ("test", "t") or (sub in ("run", "run-script") and
                                any(re.match(r"^(test|lint|check|typecheck)", a) for a in args)):
        return SAFE, f"runs the project's tests or checks ({prog})"
    if sub in ("start", "dev", "serve") or (sub == "run" and any(
            a in ("start", "dev", "serve", "preview") for a in args)):
        return LONG_RUNNING, f"starts a server, which runs until stopped ({prog} {sub})"
    if sub in ("ls", "list", "view", "outdated", "--version", "-v", "config"):
        return (EXTERNAL, f"asks the registry ({prog} {sub})") if sub in ("view", "outdated") \
            else (SAFE, f"reads the project ({prog} {sub})")
    return UNKNOWN, f"runs a project script ({prog} {' '.join(args[:2])})"


# Classifies a cargo, go, gem or bundle command: publishing and cargo/go/gem install
# consequential; anything else external (it may download dependencies).
def _compiled(prog: str, sub: str, args: list[str]) -> tuple[str, str]:
    if sub == "publish" or (prog == "gem" and sub == "push"):
        return CONSEQUENTIAL, f"publishes a package ({prog} {sub})"
    if sub == "install" and prog in ("cargo", "go", "gem"):
        return CONSEQUENTIAL, f"installs for the user, outside the project ({prog} install)"
    return EXTERNAL, f"may download dependencies ({prog} {sub})"


# Classifies a python command (args after the interpreter): test modules, checkers,
# read-only modules and a venv inside the project safe; http.server/smtpd
# long-running; build/twine external (consequential with upload); a venv outside the
# project consequential; an interactive interpreter, -c and anything else unknown.
def _python(args: list[str]) -> tuple[str, str]:
    if not args:
        return UNKNOWN, "an interactive interpreter"
    if args[0] == "-c":
        return UNKNOWN, "runs inline code (python -c)"
    if args[0] == "-m" and len(args) > 1:
        mod = args[1]
        if mod in ("pytest", "unittest", "doctest"):
            return SAFE, f"runs the test suite (python -m {mod})"
        if mod in ("venv", "virtualenv"):
            dest = [a for a in args[2:] if not a.startswith("-")]
            return (CONSEQUENTIAL, "makes an environment outside the project") if any(
                _outside(d) for d in dest) else (SAFE, "makes an environment inside the project")
        if mod in ("json.tool", "tabnanny", "py_compile", "compileall", "pydoc", "site",
                   "sysconfig", "platform"):
            return SAFE, f"reads only (python -m {mod})"
        if mod in ("http.server", "smtpd"):
            return LONG_RUNNING, f"starts a server, which runs until stopped (python -m {mod})"
        if mod in _CHECKERS or mod in ("mypy", "ruff", "black", "flake8", "pylint"):
            return SAFE, f"a checker (python -m {mod})"
        if mod in ("build", "twine"):
            return (CONSEQUENTIAL, "publishes a package") if "upload" in args else (
                EXTERNAL, f"python -m {mod} downloads its build requirements")
        return UNKNOWN, (f"runs the project's code (python -m {mod}); the documentation does "
                         "not state its effects")
    return UNKNOWN, "runs the project's own code; the documentation does not state its effects"


# Words in a command's trailing comment that say it needs an account or costs money,
# or that it reaches the network.
_COSTS = re.compile(r"(?i)\b(cents?|paid|costs? money|billed|real (?:call|request)s?|"
                    r"api keys?|sign[- ]in|log ?in|tokens?|credentials?|password)\b")
_REACHES = re.compile(r"(?i)\b(downloads?|network|internet|online)\b")


# Splits a command line at its trailing comment: a "#" that starts a word outside
# quotes. Returns: (the code before it, the comment's text), or (text, "") when none.
def _comment(text: str) -> tuple[str, str]:
    quote = ""
    escaped = False
    for i, c in enumerate(text):
        if escaped:
            escaped = False
        elif c == "\\" and quote != "'":
            escaped = True
        elif quote:
            if c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
        elif c == "#" and (i == 0 or text[i - 1] in " \t;&|("):
            return text[:i].rstrip(), text[i + 1:].strip()
    return text, ""


# Classifies one command (a shell line joined over its continuations). Only the first
# line of a here-document command is read. A trailing comment that says it costs
# money or needs a sign-in, or reaches the network, counts too; each command
# substitution's command is classified (up to three levels deep).
# Inputs: project is a Project or a set of the project's command names.
# Returns: the most serious (class, why); unknown when the text cannot be tokenized.
def classify(command: str, project: Project | frozenset[str] = frozenset(),
             depth: int = 0) -> tuple[str, str]:
    if not isinstance(project, Project):
        project = Project(frozenset(project))
    # A here-document's lines are what its command reads, not commands.
    head, _nl, body = command.strip().partition("\n")
    heredoc = bool(body) and re.search(r"<<-?\s*['\"]?\w+", head) is not None
    text, note = _comment(head if heredoc else command.strip())
    if not text:
        return (SAFE, "a comment") if note else (UNKNOWN, "empty")
    found: list[tuple[str, str]] = []
    if _COSTS.search(note):
        found.append((CREDENTIALS, f"the text says it uses an account or costs money ({note[:60]})"))
    elif _REACHES.search(note):
        found.append((EXTERNAL, f"the text says it reaches the network ({note[:60]})"))
    if "$(" in text or "`" in text:
        # Each command substitution's command is classified as a command.
        text, inner = _substitutions(text)
        for c in inner:
            cls, why = classify(c, project, depth + 1) if depth < 3 else (
                UNKNOWN, "nested too deep to read")
            if cls != SAFE:
                found.append((cls, f"its command substitution `{c[:60]}`: {why}"))
    try:
        tokens = _tokens(re.sub(r"<[A-Za-z_][\w .:/|-]*>", "placeholder", text))
    except ValueError:
        return _worst([*found, (UNKNOWN, "Haskap could not read the command")])
    segs = _segments(tokens)
    if not segs:
        return _worst(found or [(UNKNOWN, "no command")])
    for seg in segs:
        found.append(_segment(seg, project, depth))
    return _worst(found)


# Tokenizes shell text with shlex (POSIX, operators as separate tokens, "#" not a
# comment). Errors: ValueError on unbalanced quotes or a trailing escape.
def _tokens(text: str) -> list[str]:
    lex = shlex.shlex(text, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


# Finds command substitutions ($(...) and backquotes; not inside single quotes; not
# arithmetic $((...))).
# Returns: (text with each replaced by SUBSTITUTED, the non-empty commands they held).
def _substitutions(text: str) -> tuple[str, list[str]]:
    out: list[str] = []
    inner: list[str] = []
    i, quote = 0, ""
    while i < len(text):
        c = text[i]
        if c == "\\" and quote != "'" and i + 1 < len(text):
            out.append(text[i:i + 2])
            i += 2
            continue
        if quote == "'":
            quote = "" if c == "'" else quote
            out.append(c)
            i += 1
            continue
        if c == "'" and not quote:
            quote = "'"
        elif c == '"':
            quote = "" if quote == '"' else '"'
        if c == "$" and text[i + 1:i + 2] == "(" and text[i + 2:i + 3] != "(":
            depth, j, q = 1, i + 2, ""
            while j < len(text) and depth:
                d = text[j]
                if q:
                    q = "" if d == q else q
                elif d in "'\"":
                    q = d
                elif d == "(":
                    depth += 1
                elif d == ")":
                    depth -= 1
                j += 1
            inner.append(text[i + 2:j - 1].strip())
            out.append(SUBSTITUTED)
            i = j
            continue
        if c == "`":
            j = text.find("`", i + 1)
            j = len(text) if j < 0 else j
            inner.append(text[i + 1:j].strip())
            out.append(SUBSTITUTED)
            i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out), [c for c in inner if c]


# ------------------------------------------------------------------ finding them

_FENCE_OPEN = re.compile(r"^(\s*)(`{3,}|~{3,})\s*([^\s`{]*)")
_INLINE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")


# One command or code block found in a Markdown file, with what Haskap made of it:
# its class and reason (classify), its run result and the checks made without
# running it. record() is the form the documentation_update event keeps.
@dataclass
class Example:
    file: str
    line: int
    kind: str          # "command" (in a shell block), "inline" (inline code), "code"
    lang: str
    text: str
    block: int = -1    # its fenced block's number in the file (-1: inline)
    cls: str = ""
    reason: str = ""
    result: str = ""   # passed | failed | unavailable | not_executed
    exit_code: int | None = None
    excerpt: str = ""
    seconds: float | None = None
    not_executed: str = ""
    # Spans several lines (continuations, a here-document); not a
    # whole command, and why; the lines of the earlier steps it needs (in
    # its section) and what each makes; its section's heading line; what
    # Haskap did with it (executed | reference_checked | syntax_checked |
    # not_checked) and the checks made without running it (doc_checks).
    multiline: bool = False
    fragment: str = ""
    needs: list = field(default_factory=list)
    section: int = 0
    verified: str = ""
    checks: list = field(default_factory=list)

    # Returns the example as a dict for the record: cls renamed to "class", text cut to
    # 400 characters.
    def record(self) -> dict:
        out = asdict(self)
        out["class"] = out.pop("cls")
        out["text"] = out["text"][:400]
        return out


# Reads the commands of one shell block. With prompted, only "$ " lines are commands
# (a "> " continuation prefix is removed); otherwise a leading "$ " is dropped. Empty
# and "#" lines are skipped. A line ending in a backslash, "&&", "||" or "|" is joined
# with the next with a space; a here-document takes the following lines up to its
# terminator, joined with newlines.
# Returns: (line number, command, whether it spans several lines) per command.
def _commands(lines: list[tuple[int, str]], prompted: bool) -> list[tuple[int, str, bool]]:
    out: list[tuple[int, str]] = []
    i = 0
    while i < len(lines):
        n, raw = lines[i]
        line = raw.strip()
        i += 1
        if prompted:
            if not line.startswith(("$ ", "$\t")) and line != "$":
                continue
            line = line[1:].strip()
        else:
            line = re.sub(r"^\$\s+", "", line)
        if not line or line.startswith("#"):
            continue
        parts = [line]
        # Continuations: a trailing backslash, an operator, an open here-document.
        heredoc = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", line)
        while i < len(lines) and (parts[-1].endswith("\\") or
                                  re.search(r"(&&|\|\||\|)\s*$", parts[-1])):
            nxt = lines[i][1].strip()
            if prompted and nxt.startswith(("> ", ">\t")):
                nxt = nxt[1:].strip()
            parts[-1] = parts[-1].rstrip("\\").rstrip()
            parts.append(nxt)
            i += 1
        if heredoc:
            end = heredoc.group(1)
            while i < len(lines):
                parts.append(lines[i][1])
                i += 1
                if lines[i - 1][1].strip() == end:
                    break
        out.append((n, (" " if not heredoc else "\n").join(parts), len(parts) > 1))
    return out


# Returns the Project for the tree at root: its declared commands, its Makefile's rules
# and references (empty when there is no readable Makefile).
# Inputs: own marks the tree as Haskap's own checkout, adding doc_haskap.clis() so
#   commands are checked against this Haskap's command line; never for a candidate.
def project(root: Path, *, own: bool = False) -> Project:
    try:
        text = (Path(root) / "Makefile").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    clis = ()
    if own:
        from harness.specialists import doc_haskap

        clis = doc_haskap.clis()
    return Project(project_commands(root), _makefile(text) if text else (), _make_reads(text),
                   clis)


# Returns the project's declared command names: pyproject.toml [project.scripts],
# [project.gui-scripts] and [tool.poetry.scripts], and package.json "bin" (the package
# name for a string). A missing or unreadable file adds nothing.
def project_commands(root: Path) -> frozenset[str]:
    import json
    import tomllib

    names: set[str] = set()
    root = Path(root)
    try:
        data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        proj = data.get("project") or {}
        names |= set((proj.get("scripts") or {}).keys()) | set(
            (proj.get("gui-scripts") or {}).keys())
        names |= set(((data.get("tool") or {}).get("poetry") or {}).get("scripts") or {})
    except (OSError, ValueError, AttributeError):
        pass
    try:
        pkg = json.loads((root / "package.json").read_text(encoding="utf-8"))
        b = pkg.get("bin")
        names |= ({pkg.get("name", "")} if isinstance(b, str) else set(b or {}))
    except (OSError, ValueError, AttributeError):
        pass
    return frozenset(n for n in names if n)


# Says whether an inline code span reads as a command: at least two words, not starting
# with "-" or "/", its first word (after a "$" prompt) a KNOWN program, one of the
# project's commands, or a ./ path.
def _inline_command(code: str, project: Project) -> bool:
    words = code.strip().split()
    if len(words) < 2 or code.strip().startswith(("-", "/")):
        return False
    first = words[0].lstrip("$").strip() or (words[1] if len(words) > 1 else "")
    if words[0] == "$":
        first = words[1]
    return first in KNOWN or first in project or first.startswith("./")


# Finds the examples of one Markdown text, in order: each shell block's commands (a
# shell block with no commands, and any other block, as one "code" example) and each
# inline command. Commands are classified and given fragment and needs; code blocks
# are unknown and never run.
# Inputs: file is the path recorded on each example; project as for classify.
# Returns: the examples.
def extract(text: str, file: str, project: Project | frozenset[str] = frozenset()
            ) -> list[Example]:
    if not isinstance(project, Project):
        project = Project(frozenset(project))
    out: list[Example] = []
    lines = text.splitlines()
    i = 0
    block = 0
    section = 0
    while i < len(lines):
        m = _FENCE_OPEN.match(lines[i])
        if not m:
            if re.match(r"^#{1,6}\s", lines[i]):
                section = i + 1
            for code in _INLINE.findall(lines[i]):
                if _inline_command(code, project):
                    out.append(Example(file, i + 1, "inline", "", code.strip().removeprefix(
                        "$ "), section=section))
            i += 1
            continue
        indent, fence, lang = len(m.group(1)), m.group(2), m.group(3).lower().strip(".")
        start = i + 1
        body: list[tuple[int, str]] = []
        i += 1
        while i < len(lines):
            close = lines[i].strip()
            if close.startswith(fence[0] * len(fence)) and not close.strip(fence[0]):
                break
            # Its own indentation kept (a YAML block's is its meaning); only
            # the fence's is taken off.
            body.append((i + 1, lines[i][indent:] if not indent or lines[i][:indent].isspace()
                         else lines[i].lstrip()))
            i += 1
        i += 1
        block += 1
        prompted = any(b.strip().startswith(("$ ", "$\t")) for _n, b in body)
        if lang in SHELL_LANGS or (not lang and prompted):
            cmds = _commands(body, prompted or lang in _PROMPTED)
            for n, c, multi in cmds:
                out.append(Example(file, n, "command", lang or "shell", c, block,
                                   multiline=multi, section=section))
            if not cmds and body:
                out.append(Example(file, start, "code", lang, "\n".join(b for _n, b in body),
                                   block, section=section))
        elif body:
            out.append(Example(file, start, "code", lang or "text",
                               "\n".join(b for _n, b in body), block, section=section))
    for ex in out:
        if ex.kind == "code":
            ex.cls, ex.reason = UNKNOWN, (f"a {ex.lang} block, not a command: Haskap does not "
                                          "run code or data blocks")
        else:
            ex.cls, ex.reason = classify(ex.text, project)
            ex.fragment = fragment(ex, project)
    _link_steps(out)
    return out


# Programs that do nothing without an operand: named with only options, in
# the text, they are a mention, not a command.
_NEEDS_OPERAND = frozenset({"grep", "egrep", "fgrep", "rg", "ag", "sed", "awk", "jq", "yq",
                            "xargs", "cp", "mv", "ln", "install", "tee", "chmod", "openssl",
                            "bash", "sh", "zsh"})


# Says why an example is not a whole command, or "" when it is: a placeholder
# (_PLACEHOLDER, or a template word in a known CLI's argv), a usage line with [...]
# parts; and for an inline mention only, a known CLI's "incomplete" check or a
# _NEEDS_OPERAND program named with only options.
# Side effects: a known CLI's check runs its parser (doc_haskap: argparse, no I/O).
def fragment(ex: Example, project: Project) -> str:
    head = ex.text.split("\n", 1)[0] if ex.multiline else ex.text
    code, _note = _comment(head)
    ph = _PLACEHOLDER.search(code)
    if ph:
        return f"a template: {ph.group(0)} is to be filled in"
    if _SYNOPSIS.search(code):
        return "a usage line: [...] marks what is optional"
    try:
        words = _tokens(code)
    except ValueError:
        return ""
    for seg in _segments(words):
        _a, w, _t = _words_of(seg)
        prog, w = _program(w)
        for cli in project.clis:
            argv = cli.match(prog, w)
            if argv is None:
                continue
            if any(_template_word(a) for a in argv):
                return "a template: " + next(a for a in argv if _template_word(a)) + \
                    " is to be filled in"
            got = cli.check(argv) or {}
            if ex.kind == "inline" and got.get("status") == "incomplete":
                return f"not a whole command: {got.get('detail', '')}"
        if ex.kind == "inline" and prog in _NEEDS_OPERAND and len(w) > 1 \
                and all(a.startswith("-") for a in w[1:]):
            return f"names {prog} and an option, not a whole command"
    return ""


# Says whether a word is an all-caps placeholder: NAME_WITH_UNDERSCORE or three or more
# capitals.
def _template_word(word: str) -> bool:
    return re.fullmatch(r"[A-Z][A-Z0-9]*_[A-Z0-9_]+|[A-Z]{3,}", word) is not None


# ------------------------------------------------------------------ steps that need earlier ones

# Returns what a command makes that a later one may use, {name: what}: variables set
# or exported (as "$NAME"), redirect targets, a git clone's directory, mkdir/touch
# paths, the destination of cp/mv/ln/tee/install and docker/podman cp, and the -o /
# --output style file of curl, wget, openssl and ssh-keygen. Only the first line is read.
def _made(ex: Example) -> dict[str, str]:
    out: dict[str, str] = {}
    code, _note = _comment(ex.text.split("\n", 1)[0])
    code, _inner = _substitutions(code)
    try:
        tokens = _tokens(code)
    except ValueError:
        return out
    for seg in _segments(tokens):
        assigns, words, targets = _words_of(seg)
        prog, words = _program(words)
        args = [a for a in words[1:] if not a.startswith("-")]
        if not prog:
            out.update({f"${a.split('=', 1)[0]}": "sets it" for a in assigns})
        if prog == "export":
            out.update({f"${a.split('=', 1)[0]}": "exports it" for a in args})
        for t in targets:
            out[t.removeprefix("./")] = "writes it"
        if prog == "git" and args[:1] == ["clone"] and len(args) > 1:
            dest = args[2] if len(args) > 2 else re.sub(r"\.git$", "", args[1].rstrip("/")
                                                         .rsplit("/", 1)[-1].rsplit(":", 1)[-1])
            out[dest] = "clones it"
        elif prog in ("mkdir", "touch") and args:
            out.update({a.removeprefix("./"): "makes it" for a in args})
        elif prog in ("cp", "mv", "ln", "tee", "install") and args:
            out[_dest(args[-2] if len(args) > 1 else "", args[-1])] = "writes it"
        elif prog in ("docker", "podman") and args[:1] == ["cp"] and len(args) > 2:
            out[_dest(args[-2].rsplit(":", 1)[-1], args[-1])] = "copies it out of a container"
        for flag in ("-o", "--output", "-O", "-out", "-f"):
            if flag in words[:-1] and prog in ("curl", "wget", "openssl", "ssh-keygen"):
                out[words[words.index(flag) + 1].removeprefix("./")] = "writes it"
    return out


# Returns the normalized path a copy makes: dest, or for a directory destination
# (".", "./", "dir/") the source's base name inside it.
def _dest(src: str, dest: str) -> str:
    if dest in (".", "./") or dest.endswith("/"):
        dest = dest.rstrip("/") + "/" + src.rstrip("/").rsplit("/", 1)[-1]
    return os.path.normpath(dest)


# Returns (line, description) for each earlier step in made whose variable this
# command references ($NAME or ${NAME}) or whose path one of its arguments equals or
# lies under.
def _uses(ex: Example, made: dict[str, tuple[int, str]]) -> list[tuple[int, str]]:
    found = []
    for name, (line, what) in made.items():
        if name.startswith("$"):
            if re.search(rf"\$\{{?{re.escape(name[1:])}\b", ex.text):
                found.append((line, f"{name} ({what} at line {line})"))
            continue
        try:
            words = _tokens(_comment(ex.text.split("\n", 1)[0])[0])
        except ValueError:
            continue
        if any(w.removeprefix("./") == name or w.removeprefix("./").startswith(name + "/")
               for w in words[1:] if not w.startswith("-")):
            found.append((line, f"{name} ({what} at line {line})"))
    return found


# Sets each command's needs: the earlier commands that made a variable it uses (in the
# same section) or a directory or file it uses (anywhere earlier in the same file).
# The first command that makes a name is the one recorded.
# Side effects: mutates the examples' needs.
def _link_steps(examples: list[Example]) -> None:
    made: dict[tuple[str, int], dict[str, tuple[int, str]]] = {}
    for ex in examples:
        if ex.kind == "code":
            continue
        # A variable lives in its section's shell; a file stays where it was made.
        scope = {**made.setdefault((ex.file, -1), {}), **made.setdefault((ex.file, ex.section), {})}
        ex.needs = [{"line": n, "what": w} for n, w in _uses(ex, scope) if n != ex.line]
        for name, what in _made(ex).items():
            made[(ex.file, ex.section if name.startswith("$") else -1)].setdefault(
                name, (ex.line, what))


# ------------------------------------------------------------------ running them

# The record's description of how examples were checked (summary "how").
HOW = ("Run by Haskap in a fresh scratch copy of the candidate for each code block, with its "
       "writes confined to that copy (reads are not confined) and without network, on the "
       "run's Python environment, "
       "with {timeout}s for each command. A result is the command's exit code and the end of "
       "its output; the output is not compared with what the text says. A command not run is "
       "checked without running it where Haskap can: its shell syntax (bash -n) and what it "
       "names (a make target in the Makefile; a pinned provider command line's subcommands "
       "and options in its --help); a JSON, YAML, TOML or Python block is parsed, never run.")


# Returns the end of an output: its last lines lines, then its last chars characters.
def _excerpt(out: str, lines: int = 12, chars: int = 800) -> str:
    tail = "\n".join(out.strip().splitlines()[-lines:])
    return tail[-chars:]


# Copies root (its .git included when present; symlinks kept as links; __pycache__ and
# .pytest_cache left out) to <new temporary directory>/copy under parent (the system
# temp directory when None).
# Returns: the copy's path; the caller removes its parent.
# Errors: OSError and shutil.Error through shutil.copytree.
def _copy(root: Path, parent: Path | None) -> Path:
    work = Path(tempfile.mkdtemp(prefix="haskap-docs-example-", dir=parent))
    dest = work / "copy"
    # Its git directory too, when it has one (a git command then reads a copy
    # of its history); the Documentation role's copy has none.
    shutil.copytree(root, dest, symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    return dest


# Haskap's own places, should an example run Haskap, in the confined
# command's scratch home: never the installation's data.
SCRATCH_PLACES = ('export HASKAP_LAYOUT=xdg HASKAP_HOME="$HOME/haskap" '
                  'XDG_CONFIG_HOME="$HOME/.config" XDG_STATE_HOME="$HOME/.local/state" '
                  'XDG_DATA_HOME="$HOME/.local/share" XDG_CACHE_HOME="$HOME/.cache" '
                  'OPENHANDS_SUPPRESS_BANNER=1')


# Runs script with bash (or /bin/sh) through untrusted.run, kind DOC_EXAMPLES (writes
# limited to cwd and a scratch home, no network), after SCRATCH_PLACES.
# Returns: the CompletedProcess. Errors: through untrusted.run (subprocess.TimeoutExpired,
#   ConfinementRefused, ProtectionUnavailable).
def _runner(script: str, cwd: Path, timeout: float):
    from harness.runtime import untrusted

    shell = shutil.which("bash") or "/bin/sh"
    return untrusted.run([shell, "-c", SCRATCH_PLACES + "\n" + script],
                         kind=untrusted.DOC_EXAMPLES, cwd=cwd, timeout=timeout)


# Runs the safe examples found in the tree at root and fills in each one's result.
# A command is not run when it is not safe, a fragment, after an unrun step of its
# block, needing an earlier step that did not pass in the same copy, a git command when
# root has no .git, or once stop is set, max_run commands ran or budget seconds passed.
# Each block runs in its own copy (_copy); earlier passed cd/export/variable-only steps
# of the block are replayed before each command.
# Inputs: runner(script, cwd, timeout) returns a CompletedProcess (default _runner);
#   stop is a threading.Event; inline also runs safe inline mentions, each on its own
#   (only tests set it; the Documentation role's check does not).
# Returns: the same list. result is passed (exit 0), unavailable (exit 127 with "not
#   found"/"No such file"), failed (other exits or a timeout, exit_code None) or
#   not_executed with not_executed saying why.
# Errors: through runner (except TimeoutExpired, which is a failure) and _copy.
# Side effects: mutates the examples; creates scratch copies under scratch_parent and
#   removes them before returning.
def run(root: Path, examples: list[Example], *, timeout: float = TIMEOUT_SECONDS,
        budget: float = BUDGET_SECONDS, max_run: int = MAX_RUN, scratch_parent: Path | None = None,
        runner=None, stop=None, inline: bool = False) -> list[Example]:
    import subprocess

    runner = runner or _runner
    started = time.monotonic()
    ran = 0
    copies: dict[tuple[str, int], Path] = {}
    state: dict[tuple[str, int], list[str]] = {}
    blocked: dict[tuple[str, int], str] = {}
    done: dict[tuple[str, int], tuple[tuple[str, int], str]] = {}
    try:
        for ex in examples:
            key = (ex.file, ex.block if ex.block >= 0 else -ex.line)
            done[(ex.file, ex.line)] = (key, "")
            if ex.kind == "inline" and not (inline and ex.cls == SAFE and not ex.fragment):
                ex.result = "not_executed"
                ex.not_executed = (f"{CLASS_WORDS[ex.cls]}; an inline mention in the text: only "
                                   "commands in code blocks are run") if not ex.fragment else (
                    f"{ex.fragment}; an inline mention in the text")
                continue
            if ex.fragment and ex.kind != "code" and ex.cls == SAFE:
                ex.result = "not_executed"
                ex.not_executed = ex.fragment
                blocked.setdefault(key, f"line {ex.line}: not a whole command")
                continue
            if ex.cls != SAFE:
                ex.result = "not_executed"
                ex.not_executed = CLASS_WORDS[ex.cls] + (f": {ex.reason}" if ex.reason else "")
                if ex.kind != "code":
                    blocked.setdefault(key, f"line {ex.line}: {CLASS_WORDS[ex.cls]}")
                continue
            if key in blocked:
                ex.result = "not_executed"
                ex.not_executed = f"follows a step of its block that was not run ({blocked[key]})"
                continue
            # An earlier step it needs: run before it in the same copy, and passed.
            unmet = [n for n in ex.needs if done.get((ex.file, n["line"])) != (key, "passed")]
            if unmet:
                ex.result = "not_executed"
                n = unmet[0]
                ex.not_executed = (f"needs an earlier step that was not run here: {n['what']}"
                                   if done.get((ex.file, n["line"]), (key,))[0] == key else
                                   f"needs an earlier step in another place: {n['what']}")
                blocked.setdefault(key, f"line {ex.line}: needs an earlier step")
                continue
            if re.match(r"^\s*git\b", ex.text) and not (Path(root) / ".git").exists():
                ex.result = "not_executed"
                ex.not_executed = ("it reads the repository's git history, which the scratch "
                                   "copy does not have")
                blocked.setdefault(key, f"line {ex.line}: needs git history")
                continue
            if (stop is not None and stop.is_set()) or ran >= max_run \
                    or time.monotonic() - started > budget:
                ex.result = "not_executed"
                ex.not_executed = (f"Haskap's limit for one check was reached ({max_run} "
                                   f"commands, {int(budget)}s)")
                blocked.setdefault(key, f"line {ex.line}: limit reached")
                continue
            if key not in copies:
                copies[key] = _copy(root, scratch_parent)
            prefix = state.setdefault(key, [])
            t0 = time.monotonic()
            try:
                proc = runner("\n".join([*prefix, ex.text]), copies[key], timeout)
                code, out = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
            except subprocess.TimeoutExpired as exc:
                code = None
                out = ((exc.stdout or "") if isinstance(exc.stdout, str) else "") + \
                    f"\n(stopped: it did not finish within {int(timeout)}s)"
            ran += 1
            ex.seconds = round(time.monotonic() - t0, 2)
            ex.exit_code = code
            # Where it ran is a scratch name of no meaning to a reader.
            ex.excerpt = _excerpt(re.sub(r"\S*haskap-untrusted-\w+", "$HOME", out.replace(
                str(copies[key]), ".")))
            if code == 0:
                ex.result = "passed"
                done[(ex.file, ex.line)] = (key, "passed")
                # What the next steps of its block start from: its directory
                # and its variables.
                if re.match(r"^\s*(cd|export)\b", ex.text) or (
                        _made(ex) and all(k.startswith("$") for k in _made(ex))):
                    prefix.append(ex.text)
            elif code == 127 and re.search(r"not found|No such file", out):
                ex.result = "unavailable"
            else:
                ex.result = "failed"
    finally:
        for c in copies.values():
            shutil.rmtree(c.parent, ignore_errors=True)
    return examples


# Finds, classifies and runs the examples of the Markdown files (relative to root;
# missing files and symlinks skipped), then checks the rest without running them.
# Inputs: own as for project; helps is a doc_checks.PinnedHelp (a new one with kw's
#   stop by default); kw goes to run().
# Returns: summary(), the dict documentation_update keeps as "examples".
# Errors: through run() and doc_checks.verify.
# Side effects: confined example runs and pinned CLI --help runs.
def check(root: Path, files: list[str], *, own: bool = False, helps=None, **kw) -> dict:
    from harness.specialists import doc_checks

    root = Path(root)
    proj = project(root, own=own)
    found: list[Example] = []
    for rel in files:
        f = root / rel
        if not f.is_file() or f.is_symlink():
            continue
        found += extract(f.read_text(encoding="utf-8", errors="replace"), rel, proj)
    run(root, found, **kw)
    doc_checks.verify(found, proj, helps=helps if helps is not None else doc_checks.PinnedHelp(
        stop=kw.get("stop")))
    return summary(found, timeout=kw.get("timeout", TIMEOUT_SECONDS))


# Returns the record of one check: counts of commands found, executed, passed, failed,
# unavailable and not_executed; not_executed_by_class (by class, with "inline" for
# mentions, "fragment", and "safe_not_run" for safe ones blocked or past a limit);
# code_blocks and how many parsed; the verified counts and checks_failed; kinds;
# version 2; items (up to 120 example records); how (HOW); output_compared False.
def summary(found: list[Example], *, timeout: float = TIMEOUT_SECONDS) -> dict:
    cmds = [e for e in found if e.kind != "code"]
    blocks = [e for e in found if e.kind == "code"]
    count = {r: sum(1 for e in cmds if e.result == r)
             for r in ("passed", "failed", "unavailable", "not_executed")}
    by_class: dict[str, int] = {}
    for e in cmds:
        if e.result == "not_executed":
            k = "inline" if e.kind == "inline" else e.cls if e.cls != SAFE else \
                "fragment" if e.fragment else "safe_not_run"
            by_class[k] = by_class.get(k, 0) + 1
    verified = {v: sum(1 for e in cmds if e.verified == v)
                for v in ("reference_checked", "syntax_checked", "not_checked")}
    parsed = [e for e in blocks if e.checks]
    return {"found": len(cmds), "executed": count["passed"] + count["failed"]
            + count["unavailable"], **count, "not_executed_by_class": by_class,
            "code_blocks": len(blocks),
            # What was checked without running it (doc_checks).
            **verified,
            "checks_failed": sum(1 for e in cmds if any(c.get("ok") is False for c in e.checks)),
            "code_blocks_parsed": sum(1 for e in parsed if e.checks[0].get("ok")),
            "code_blocks_unparsed": sum(1 for e in parsed if e.checks[0].get("ok") is False),
            "kinds": {"multiline": sum(1 for e in cmds if e.multiline),
                      "fragment": sum(1 for e in cmds if e.fragment),
                      "needs_earlier_step": sum(1 for e in cmds if e.needs)},
            "version": 2,
            "items": [e.record() for e in found[:120]], "how": HOW.format(timeout=int(timeout)),
            "output_compared": False}


# Returns the recorded items whose result is "failed" (safe examples that ran and failed).
def failures(examples: dict) -> list[dict]:
    return [i for i in (examples or {}).get("items") or [] if i.get("result") == "failed"]


# Returns the recorded items with a failed check marked send (doc_checks), each with
# that first check under "wrong".
def wrong(examples: dict) -> list[dict]:
    out = []
    for i in (examples or {}).get("items") or []:
        bad = [c for c in i.get("checks") or [] if c.get("ok") is False and c.get("send")]
        if bad:
            out.append({**i, "wrong": bad[0]})
    return out


# Returns a one-line account of what was run, not run and checked, for the UI
# (harness.ui.reader); "" when nothing was found.
def words(examples: dict) -> str:
    if not examples or not (examples.get("found") or examples.get("code_blocks")):
        return ""
    ran = examples.get("executed", 0)
    # "ran 0 of 0" would read as a check made: with no command, none is counted.
    said = [f"Haskap ran {ran} of {examples['found']} commands" if examples.get("found")
            else "no commands to run"]
    parts = [f"{examples[k]} {w}" for k, w in (("passed", "passed"), ("failed", "failed"),
                                               ("unavailable", "not installed"))
             if examples.get(k)]
    if parts:
        said[0] += " (" + ", ".join(parts) + ")"
    by = examples.get("not_executed_by_class") or {}
    if by:
        said.append("not executed: " + ", ".join(
            f"{n} {NOT_RUN_WORDS.get(c, c)}" for c, n in sorted(
                by.items(), key=lambda x: -_RANK.get(x[0], -1))))
    ref, syn = examples.get("reference_checked", 0), examples.get("syntax_checked", 0)
    if ref or syn:
        said.append("not run but checked: " + ", ".join(
            [*([f"{ref} by reference"] if ref else []), *([f"{syn} by syntax"] if syn else [])])
            + (f" ({examples['checks_failed']} wrong)" if examples.get("checks_failed") else ""))
    if examples.get("code_blocks"):
        ok, bad = examples.get("code_blocks_parsed", 0), examples.get("code_blocks_unparsed", 0)
        said.append(f"{examples['code_blocks']} code or data block(s) not run" + (
            " (" + ", ".join([*([f"{ok} parsed"] if ok else []),
                              *([f"{bad} did not parse"] if bad else [])]) + ")"
            if ok or bad else ""))
    return "; ".join(said)


NOT_RUN_WORDS = {**CLASS_WORDS, "safe_not_run": "safe but not run (after a step that was not "
                 "run, or past a limit)", "inline": "mentioned in the text (only commands in "
                 "code blocks are run)", "fragment": "not a whole command"}
