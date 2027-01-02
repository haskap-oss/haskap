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
    # The steps of the entry's own graph its host agent says it begins (its manifest's signal rules'
    # ``told``), with the tool starting_step over the same socket: () for every other run.
    steps: tuple[str, ...] = ()
    # Whether its host agent leads a team in this run (harness.host.lead): offered the tools that
    # start its members, wait for them and bring their work in, over the same socket.
    team: bool = False
    # The names of the custom entries' tools a saved agent was given (harness.host.given_tools),
    # offered to it over the same socket: () for every other run.
    entry_tools: tuple[str, ...] = ()
    # A person's saved agent's capabilities (harness.catalog.enforcement.CAPABILITIES_SELECTABLE
    # ids) when one does this turn of a host agent (harness.host.saved_agents): its runner gives
    # it only the tools they name (a runner that cannot is never given one: harness.entries.run
    # refuses it). None for every other run: its tools as its adapter sets them.
    capabilities: frozenset[str] | None = None
    # How many model requests the run may make (harness.runtime.request_limit): "recommended"
    # (its manifest's own number), "none", or the number the person chose. A runner whose client
    # takes a limit of its own gives it ``request_bound(ctx)``.
    request_limit: str | int = "recommended"
    # Where it runs: "local" (this computer) or "machine" (Settings, Machines), so a runner can
    # choose what may run there (Claude Code's own Claude-plan sign-in never leaves this
    # computer: an orchestrator there runs its agents on another of them).
    compute: str = "local"
    # Whether it runs as a check of a result or the run's working copy (a host workflow's entry
    # node with "check": harness.host.graph): a scanner then reads none of the scanned
    # project's own configuration, so what it checks cannot loosen its rules; in a person's
    # own run it reads it, as it would without Haskap.
    as_check: bool = False
    # The person's project the run works on, by the name Haskap made of their own folder of it
    # (harness.entries.project_names; "" when none was said), and the names earlier versions had
    # for it: what an adapter keeps between runs is kept, and looked for, under them.
    project: str = ""
    project_before: tuple[str, ...] = ()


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


# A SQLite database an entry keeps in its home, and what its rows are: what a run on another machine changed is put in the
# one here by this, where other runs may have it open and write in it meanwhile (harness.entries.brought_home). One that no
# plan names is only replaced whole, when nothing else changed it.
@dataclass(frozen=True)
class KeptDatabase:

    db: Path
    # {table: the column that names the session (or another thing of a run's own) a row is of}, "*" for every other table.
    # {} for one without: every row has a key that is its alone, whatever run made it.
    columns: dict[str, str] = field(default_factory=dict)
    # The tables whose rows have a number of this database alone as their "id".
    counted: tuple[str, ...] = ()
    # {table: every column with a session's id}, "*" for every other: a session that went on here too is then kept as one
    # more, with an id of its own. {} for an agent whose sessions' ids cannot be changed.
    links: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Whether its sessions are files too, which the agent reads, and the database only lists them.
    files: bool = False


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
    # Files of its places it sees as Haskap's own copy: (the copy, the file), the copy (a
    # regular file inside one of its ``sealed`` paths) bound read-only over the file (a regular
    # file), after every other bind, the folders on the way bound again so neither can be moved
    # aside (harness.entries.broker, _covers): a project's file Haskap gives rewritten, read
    # where the agent reads it (Copilot CLI's .github/lsp.json, each server through Haskap's
    # checked server). () for most.
    swapped: tuple[tuple[Path, Path], ...] = ()
    # Folders of its ``rw`` places, kept between runs that may be at work at once, that it has to itself:
    # (its own, in another ``rw`` place, the folder), the first bound over the second in its jail, so
    # neither run reads or changes the other's there (Claude Code's session-env and shell-snapshots, which
    # its shell runs). Linux, on this computer: elsewhere no run is given a folder another has. () for most.
    own_folders: tuple[tuple[Path, Path], ...] = ()
    # The databases in the home it keeps between runs. () for most.
    kept_databases: tuple[KeptDatabase, ...] = ()
    # False: the computer's own compilers and build tools (cc, gcc, g++, clang, ld, as, ar,
    # cmake, make, ninja, ... in /usr/bin and /usr/local/bin, and the system's C headers and
    # compiler libraries) are hidden from its jail, so a build in it uses only the pinned
    # toolchain it is given (harness.entries.broker, _without_build_tools).
    system_build_tools: bool = True
    # False: Haskap's container daemon is not started for a run that uses no container, though the
    # manifest names it as an optional need (sandbox.optional_needs), so the run costs no memory
    # for it and has no way to start one.
    container_daemon: bool = True
    # macOS only: named extra Seatbelt grants its jail is given
    # (harness.platform.macos.macos_seatbelt.NAMED_GRANTS; an unknown name is refused). Linux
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
    # The other models an entry with several model roles uses, each on the run's own
    # connection ({the name its client asks for: the model it stands for, bare}): for an
    # entry that would run several models (a fast one for summaries, a strong one for
    # planning), so the person can give each role its own model instead of the run's one
    # model everywhere. Haskap's proxy forwards a request naming one of these to that model
    # on the run's connection (harness.runtime.proxy.Grant.role_models), validated against
    # the models the connection serves; the run's spending limit and request bound still
    # hold. The adapter builds it from the task's choices. {} for most.
    role_models: dict[str, str] = field(default_factory=dict)
    # More models that the run may work with besides its own and those: of a plan's own client,
    # whose requests do not go through the proxy (Claude Code's --fallback-model). () for most.
    other_models: tuple[str, ...] = ()
    # For an entry whose browser runs in a jail of its own (manifest sandbox.needs
    # "browser"): the folders a page may be given files from (bound read-only in the
    # browser's jail at the same paths; each among the run's writable places). () for most.
    browser_uploads: tuple[Path, ...] = ()
    # For such an entry: a profile its browser keeps across runs (its user_data_dir), a
    # folder of the home Haskap keeps for the entry (manifest sandbox.home), bound
    # read-write in the browser's jail only, never the entry's. None for most: a fresh
    # profile each launch.
    browser_profile: Path | None = None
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
    # first (adapters/_shared/injail/checked_shell.py), here and on a machine. Only that exact
    # program is taken. None for most.
    login_shell: Path | None = None
    # For an entry that starts programs it marks for the exec check (a Roo Code project's own
    # MCP servers, each started through adapters/_shared/injail/checked_server.py): the
    # broker's exec check (harness.runtime.execve_guard, its ``marked``) checks every program
    # a marked process runs before it runs, refusing what Haskap's check refuses, while the
    # jail's other execs are only recorded. False for most.
    exec_check_marked: bool = False
    # For an entry with a live preview (manifest sandbox.preview): loopback ports in its jail
    # that are its own plumbing, not a page for the person (a voice server, a pass-through to
    # the proxy), neither listed nor served by its preview bridge. () for most.
    preview_exclude: tuple[int, ...] = ()
    # For an entry whose task picks one of its project's own local servers on this computer
    # (manifest network.local_ports: VideoLingo's GPT-SoVITS on 9880): that port, reached on
    # this computer's loopback through the run's way out (a listener on it in the jail,
    # adapters/_shared/injail/target_forward.py), each connection recorded. 0 for most.
    local_port: int = 0
    # For an entry point that reaches the web only for what some tasks name (EntryPoint.web:
    # auto-editor's url: lines): this run names nothing, so it is started with no network at
    # all. False for most, whose manifest says it.
    offline: bool = False
    # For an entry point that exposes one loopback port of its jail to this computer for its run
    # (manifest entry point ``exposes``, with sandbox.preview or a terminal of its own: ZAP's
    # intercepting proxy, which the person points their own browser at; goose's server, for
    # their editor): that port, listened for on this computer's
    # loopback at the same port (else a free one, named to the jail as HASKAP_EXPOSED_ADDRESS)
    # and carried in through its preview's bridge while it runs, each connection recorded
    # (harness.entries.inbound). On Linux on this computer only. 0 for most.
    exposed_port: int = 0
    # For an orchestrator whose agent's model client speaks Google's Gemini API (a hosted Gemini
    # CLI: host_agents.Hosted.gemini_client): its grant answers that agent's Gemini requests as
    # the run's model's (translated where the provider is not Gemini), not as a tool's Gemini
    # calls on the Gemini API key's own route. False for most.
    gemini_client: bool = False
    # For an orchestrator whose agent reaches the run's plan re-hosted although its own route
    # there is the plan's own client (host_agents.Hosted.rehosted: OpenCode on the Claude plan on
    # a machine, where Claude Code's sign-in never goes): the run's grant is re-hosted on the
    # plan and its requests go through the proxy, not the plan's gate. False for most.
    plan_rehosted: bool = False
    # For an orchestrator: the host agents (their entry ids, of its manifest's ``agents``) that
    # run in its own jail, as its runner made them ready (host_agents.in_jail): on Windows its
    # jail is given what each one's manifest asks of a Windows jail (sandbox.windows_pipes,
    # windows_lists_above), as their own runs are (harness.entries.broker). () for most.
    hosted: tuple[str, ...] = ()
    # For an entry whose manifest reaches hosts its run's inputs name (network.input_hosts:
    # the remote MCP servers given to GPT Researcher): those host names, each reached on port
    # 443 only through its one way out, and recorded with the run (harness.entries.run). ()
    # for most.
    hosts: tuple[str, ...] = ()
    # Of those hosts, the ones also reached on port 80 by plain HTTP (an http:// URL its
    # run's inputs name: GuardDog's archive), public addresses only, within the run's web
    # limit, each connection recorded (harness.entries.way_out); from a jail whose network
    # sends port 80 to its way out (a transparent one: public web, WHOIS, mail or service
    # ports, harness.platform.linux.netjail). () for most.
    http_hosts: tuple[str, ...] = ()
    # Hosts named only when the run makes them, given as patterns for this run alone (a
    # Browser Use Cloud browser's <id>.cdpN.browser-use.com: "*.cdp*.browser-use.com"), each
    # one a connected account of its manifest declares for its own service
    # (harness.entries.way_out.ACCOUNT_PATTERNS); a host matching one is reached on port 443
    # only, at public addresses, through its one way out, each connection recorded with its
    # pattern (harness.entries.run). () for most.
    host_patterns: tuple[str, ...] = ()
    # For an entry whose own program reaches one of those ``hosts`` without taking a proxy setting
    # (jcode's voice): its jail's network sends its connections to ports 80 and 443 to its one way
    # out (a transparent one, harness.platform.linux.netjail), which passes each on, as it is, to the
    # host its TLS greeting names, and to those hosts only. Linux. False for most.
    direct: bool = False
    # False: a launch that has nothing of the accounts its manifest names (a Trivy plugin, code
    # of someone else's the person named): none of their files is written for it and none of
    # their own servers is reached (harness.entries.run). True for most.
    accounts: bool = True
    # "read" or "full": the keys of its own connected accounts stay outside its jail on this
    # computer too, as they do on a machine (harness.entries.intercept: a placeholder in the jail,
    # the key put in each request to that account's own service on the way out): for a launch
    # that runs a project's own code (OSV-Scanner's Rust call analysis builds it), which could
    # read them. "read": only in requests that read (GET, HEAD and git's fetch), on a machine too,
    # so that code can publish and push nothing on them. "" for most.
    keys_outside: str = ""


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
    # Its launch's programs marked for the exec check checked at exec (LaunchPlan's
    # exec_check_marked: Roo Code CLI's project MCP servers).
    exec_check_marked: bool = False
    # What its binary is started behind (on Windows, the program serving Codex's MCP servers
    # over HTTP in its jail: Codex starts no stdio MCP server in an AppContainer); () for none.
    prefix: tuple[str, ...] = ()
    # The login shell its commands run in (LaunchPlan's login_shell: for Codex, Haskap's
    # confined shell, so none of them can read the agent's grant); None for its jail's own.
    login_shell: Path | None = None
    # An agent that works in a terminal (Gas City's, each in a tmux pane): its ``binary`` is its
    # whole controlled command, given a terminal in its jail that is the pane's
    # (injail/agent_terminal.py). Of ``workdirs`` each session may write its own alone, of
    # ``hidden`` it has what is in that one or in what else its jail holds, and ``passes`` are the
    # orchestrator's variables it is given (NAME, or NAME* for all that start so).
    terminal: bool = False
    passes: tuple[str, ...] = ()
    # The variables of ``env`` that hold the run's grant on ``connection``: a grant of this
    # agent's own is put in its place, so it never holds the one another agent of the run has.
    own_grant: tuple[str, ...] = ()
    # The hosts its project's MCP servers are reached at, through its own way out (LaunchPlan's
    # hosts and http_hosts).
    hosts: tuple[str, ...] = ()
    http_hosts: tuple[str, ...] = ()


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
    # What its agent said as it ended, in its own words ("" for a tool, or one that said nothing).
    said: str = ""
    # What its agent said, with Haskap's tool cannot_do_this, of not doing the work ({"reason",
    # "why", "done", "left"}: harness.entries.ask_person), or None. Its own words: untrusted data.
    cannot: dict | None = None
    # What the person is told of how it went beside ``detail``, a saying each (harness.ui.words.saying): in its detail
    # too, and in the result of a check, whose own detail says what was found.
    told: tuple[dict, ...] = ()
    # Why it did not complete, where Haskap itself knows (events.AdapterFinished.cause), set by harness.entries.run;
    # an adapter leaves it.
    cause: str = ""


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

    # Optional: first(entry, point, inputs) returns what Haskap must write in the entry's home before a
    #   run of ``point``, as the task of the entry's "extras" entry point, which harness.entries.run
    #   (_made_ready) then runs first; "" for nothing. No agent works in that one, so its programs may
    #   be written there and by nothing else.

    # Optional: keep(ctx) puts away what the run, whose program is over, leaves for the entry's next one (its chat, what it
    #   remembers), and returns what the outcome says of it, a plain sentence or two; "" for nothing. harness.entries.run
    #   calls it once, before interpret, however the program ended: by itself, stopped, at a limit or out of memory; not when
    #   it never started. It starts nothing, and takes KEEP_MAX_S at the most (harness.entries.run): then the run goes on
    #   without it. What it raises is said as why something may not be kept. After Haskap was killed the entry's next run
    #   calls it (harness.entries.kept_later), with every link out of the run's folders taken away: it needs none there.

    # Optional: key_files, the files of the run's own folder (ctx.scratch) in which its adapter or its program keeps one
    #   of the person's keys or sign-ins: paths there, "*" for any one name. Haskap removes them once the run is over,
    #   however it ended, and those of a run that could not end when the next one begins (harness.entries.key_files).

    # Optional (a runner may leave it out): clean-up that must happen however the run ended
    #   (finished, stopped, refused, out of memory or failed), e.g. emptying a file of secrets
    #   it wrote for the run. harness.entries.run calls ended(ctx) once, after the run, on every
    #   path; interpret is called only when the program exited by itself.

    # Optional: passed_on(ctx) returns what the run, which is over (after ``ended``), left in the places its
    #   agent keeps for all the person's projects, a few plain sentences for its outcome; "" for nothing
    #   (adapters/_shared/passed_on.py).
