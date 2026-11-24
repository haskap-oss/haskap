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
    # A skill pack's skills its host offers, read-only (harness.entries.packs.skills): each
    # skill's name and its folder in the pack's pinned source. () for any other run.
    skills: tuple[tuple[str, Path], ...] = ()
    # That pack's id, which names its skills to the host ("" for any other run).
    pack: str = ""
    # The run's further connections (an orchestrator whose agents may come from two model
    # families, manifest models.max_connections), each on a grant of its own: () for most.
    more: tuple[Connection, ...] = ()
    # For an entry that needs web search (manifest network.search: haskap): the grant token
    # its searches carry to Haskap's search service, posted to
    # adapters/_shared/search_env.url(ctx) on its one way out; "" with search_refusal saying
    # why when no search connection can be used for the run.
    search_token: str = ""
    search_refusal: str = ""
    # Whether the run can ask the person a question and wait for the answer (Haskap's ask
    # socket, bound in at harness.entries.ask_person.SOCKET_INSIDE): offered to its host agent
    # as an MCP tool (adapters/_shared/ask_tool.py).
    asks: bool = False
    # A person's saved agent's capabilities (harness.catalog.enforcement.CAPABILITIES_SELECTABLE
    # ids) when one does this turn of a host agent (harness.host.saved_agents): its runner gives
    # it only the tools they name (a runner that cannot is never given one: harness.entries.run
    # refuses it). None for every other run: its tools as its adapter sets them.
    capabilities: frozenset[str] | None = None
    # How many model requests the run may make (harness.runtime.request_limit): "recommended"
    # (its manifest's own number), "none", or the number the person chose. A runner whose client
    # takes a limit of its own gives it ``request_bound(ctx)``.
    request_limit: str | int = "recommended"


# Returns: The model requests the run's own client is held to: the number the person chose, the
#   entry's recommended one, or None for no limit.
def request_bound(ctx: RunContext) -> int | None:
    if ctx.request_limit == "none":
        return None
    if isinstance(ctx.request_limit, int):
        return ctx.request_limit
    limits = ctx.entry.manifest.limits
    return limits.requests if limits is not None else None


# One more connection of a run, beside its own (RunContext.connection, model, proxy_token):
# its connection kind, the model it was given, and its own grant's token.
@dataclass(frozen=True)
class Connection:

    connection: str
    model: str
    proxy_token: str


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
    # On a run with more than one connection: the agent each connection kind is used by
    # ({"claude_sub": "claude-code"}), for the run's records; {} for most.
    agents: dict[str, str] = field(default_factory=dict)
    # Folders inside its ``rw`` (or ``ro``) places it must see empty and can never write
    # (where a host agent would find skills Haskap does not offer: a working copy's
    # .agents/skills): each covered with an empty read-only folder after every other bind,
    # and the jail's own root made read-only, so none can be made outside its binds either
    # (harness.entries.broker, _covers).
    hidden: tuple[Path, ...] = ()
    # Folders inside its ``rw`` places it may read but never change (a skill pack's folder
    # of links): each bound again read-only after every other bind.
    sealed: tuple[Path, ...] = ()
    # False: the computer's own compilers and build tools (cc, gcc, g++, clang, ld, as, ar,
    # cmake, make, ninja, ... in /usr/bin and /usr/local/bin, and the system's C headers and
    # compiler libraries) are hidden from its jail, so a build in it uses only the pinned
    # toolchain it is given (harness.entries.broker, _without_build_tools).
    system_build_tools: bool = True
    # macOS only: named extra Seatbelt grants its jail is given
    # (harness.runtime.macos_seatbelt.NAMED_GRANTS; an unknown name is refused). Linux
    # ignores them. () for most.
    mac_grants: tuple[str, ...] = ()
    # The orchestrator's agents that each run in a jail of their own, with only their own
    # connection's grant and way out (harness.entries.agent_jails): the orchestrator's jail
    # holds neither, only a relay wrapper that asks Haskap to start one. () for most.
    agent_jails: tuple[AgentJail, ...] = ()
    # Names its model client is given for the run's model ({name: the run's model, bare}),
    # read back as that model by Haskap's proxy on its grant (harness.runtime.proxy.Grant
    # .model_names): for a client that picks a provider's own address by the model's name.
    # Only the run's model can be named. {} for most.
    model_names: dict[str, str] = field(default_factory=dict)
    # For an entry whose browser runs in a jail of its own (manifest sandbox.needs
    # "browser"): the folders a page may be given files from (bound read-only in the
    # browser's jail at the same paths; each among the run's writable places). () for most.
    browser_uploads: tuple[Path, ...] = ()
    # For an orchestrator that renders skills for its own agents (host_agents
    # ``rendered_skills``): the folder, among its ``sealed`` ones, Haskap writes each call's
    # checked copy into (harness.entries.rendered_skills). None for most.
    offered_skills: Path | None = None
    # For an entry whose agents' requests Haskap counts itself through a meter its sessions
    # report to (harness.entries.meter_service): the most model requests it may make, past
    # which Haskap stops it. 0 for most.
    meter_bound: int = 0
    # Seconds the entry's own program has, past that bound, to end its agents itself and keep what
    # they made (adapters/_shared/injail/limit_watch.py) before Haskap stops it. 0 for most.
    meter_grace_s: int = 0
    # For an orchestrator whose Codex agents run interactively (host_agents ``interactive``:
    # Codex's terminal, whose "!command" escape has no hook): Haskap's checked shell
    # (Hosted.login_shell, in one of its ``sealed`` folders), which the broker names as this
    # user's login shell in the jail's /etc/passwd, so every command line Codex runs is checked
    # first (adapters/_shared/injail/checked_shell.py). Only that exact program is taken, and
    # only on this computer so far (a run on a machine is refused). None for most.
    login_shell: Path | None = None
    # For an entry whose manifest reaches hosts its run's inputs name (network.input_hosts:
    # the remote MCP servers given to GPT Researcher): those host names, each reached on port
    # 443 only through its one way out, and recorded with the run (harness.entries.run). ()
    # for most.
    hosts: tuple[str, ...] = ()


# One agent an orchestrator starts that runs in a jail of its own (a run with two
# connections, where each agent may hold only its own): the host entry it is (``host``,
# "claude-code" or "codex") and the command name the orchestrator runs it by; the
# connection kind it is on; its pinned binary with the control flags and environment its own
# adapter gives it on that connection (its grant token among them); what its jail binds
# (its own adapter's places and the orchestrator's folders it shares: read-only ``ro``,
# writable ``rw``, ``hidden`` and ``sealed`` covers); and ``workdirs``, the only folders it
# may be started in (each inside ``ro`` or ``rw``).
@dataclass(frozen=True)
class AgentJail:

    host: str
    command: str
    connection: str
    binary: Path
    flags: tuple[str, ...]
    env: dict[str, str]
    ro: tuple[Path, ...] = ()
    rw: tuple[Path, ...] = ()
    hidden: tuple[Path, ...] = ()
    sealed: tuple[Path, ...] = ()
    workdirs: tuple[Path, ...] = ()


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

    # Optional (a runner may leave it out): clean-up that must happen however the run ended
    #   (finished, stopped, refused, out of memory or failed), e.g. emptying a file of secrets
    #   it wrote for the run. harness.entries.run calls ended(ctx) once, after the run, on every
    #   path; interpret is called only when the program exited by itself.
