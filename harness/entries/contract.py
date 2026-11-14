# harness/entries/contract.py
# Purpose: What an adapter's runner is given and what it returns: the run's context in
#   (RunContext), the command to start inside the jail out (LaunchPlan), and after it
#   exits, the outputs it produced and how it ended (Outcome). Every adapter implements
#   the same two methods (Runner), so every entry is started, confined, metered,
#   checked and recorded by the same code (harness.entries.run).
# Used by: adapters/<id>_adapter/runner.py (each implements Runner), harness.entries.run,
#   tests/entries.
#
# A runner decides only what is specific to its project: the command line, the
# environment variables that point its model client at the proxy, and how to read its
# exit. It never starts a process, opens a socket or touches the run's records.

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from harness.entries.manifest import EntryPoint
from harness.entries.registry import Entry


# What a runner is given for one run of one entry point.
@dataclass(frozen=True)
class RunContext:

    entry: Entry
    entry_point: EntryPoint
    # The entry's installation (harness.entries.install.installed).
    install_dir: Path
    # The copy it works in (writable: a candidate's worktree, or an empty folder), the
    # folder it must write its declared outputs to, and its own scratch (HOME, TMPDIR).
    workspace: Path
    outputs_dir: Path
    scratch: Path
    # Input files by the entry point's input names.
    inputs: dict[str, Path]
    # The connection kind (manifest.CONNECTIONS) and the model it was given.
    connection: str
    model: str
    # How its model client reaches the proxy from inside the jail: the loopback port the
    # forwarder listens on and the grant's token (never a provider key).
    proxy_port: int
    proxy_token: str
    # The socket its in-jail risk client asks before each command, bound at this path
    # inside the jail ("" when the entry runs no commands).
    risk_socket: str = ""


# What to start inside the entry's jail. ``ro`` and ``rw`` are bound in at the same path;
# ``argv[0]`` must be inside one of them. ``env`` is the whole environment (nothing is
# inherited).
@dataclass(frozen=True)
class LaunchPlan:

    argv: tuple[str, ...]
    env: dict[str, str]
    chdir: Path
    ro: tuple[Path, ...] = ()
    rw: tuple[Path, ...] = ()


# One output the entry produced, as checked and hashed.
@dataclass(frozen=True)
class OutputFile:

    name: str
    kind: str
    path: Path
    sha256: str


# How a run of an entry ended. ``completed`` only when it exited as success and every
# required output is present and valid for its kind.
@dataclass(frozen=True)
class Outcome:

    status: Literal["completed", "failed", "stopped"]
    outputs: tuple[OutputFile, ...] = ()
    detail: str = ""
    problems: tuple[str, ...] = field(default_factory=tuple)


# What every adapter's runner implements.
class Runner(Protocol):

    # Returns: The command to start for ``ctx`` (inside the jail), its environment, its
    #   working directory and what it must be able to read and write.
    # Errors: ValueError when ``ctx`` cannot be run (an input missing, a model its client
    #   cannot use); nothing has started.
    def prepare(self, ctx: RunContext) -> LaunchPlan: ...

    # Returns: How the run ended, from its exit code and the outputs harness.entries.run
    #   collected and checked (``outputs``, ``problems``).
    def interpret(self, ctx: RunContext, returncode: int, outputs: tuple[OutputFile, ...],
                  problems: tuple[str, ...]) -> Outcome: ...
