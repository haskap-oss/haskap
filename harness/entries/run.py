# harness/entries/run.py
# Purpose: Runs one entry point of a catalog entry under Haskap's controls, from inside a
#   run: checks the entry is supported on the connection, mints a grant on the run's
#   proxy that expires unless kept alive and is revoked at the end, opens the proxy relay
#   and the risk-check service in the run's private /tmp, asks the entry's adapter what
#   to start, has the supervisor's broker (harness.entries.broker) start it in its own
#   jail, keeps the grant alive while it runs, pauses, resumes or stops it on request,
#   holds it (as a pause does, its grants kept alive) while a question it asked the person
#   waits for their answer (harness.entries.ask_person: the person's own pause still holds it
#   after they answer; the question's own time limit, not the pause limit, applies to it; an
#   entry with a page of its own, a live preview or a terminal, is not held, for the page is
#   often what they need to see to answer: the agent alone waits, for its tool's answer),
#   then collects and checks its outputs and asks the adapter how it ended. Each grant's
#   revocation is emitted (adapter_grant_revoked: what it was for, how many requests it
#   carried, and why it ended) before adapter_finished.
#   An orchestrator whose agents may come from two model families (manifest
#   models.max_connections: 2) may hold a second connection: a grant of its own on the same
#   admitted call (so both connections spend on the run's one budget and are bounded by it),
#   checked against the support matrix like the first, revoked with it; its jail still has
#   one way out, which carries both (the Claude plan's allow-list route and the proxy, for
#   the ChatGPT plan's relay or a key).
#   Files from the person's Library (an entry point's "library" input, manifest.LIBRARY_INPUT)
#   are named in its task with what each is and bound read-only in its jail, outside every
#   place it writes, whatever its adapter binds.
# Used by: harness.entries.step (a host workflow's entry step), harness.host.{graph,cli,
#   extracted}, harness.entries.{senders,setup}, harness.extract.{wire,fidelity},
#   harness.machines.vm_guest, tests/entries.
#
# The same code runs every entry: an adapter only says what to start and how to read
# its exit (harness.entries.contract.Runner). What the entry may reach is decided by the
# broker, never by this side; what its model requests may do is decided by the proxy on
# the grant.

from __future__ import annotations

import collections
import contextlib
import contextvars
import dataclasses
import importlib.util
import json
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from adapters._shared import outputs as collect_outputs
from harness.entries import (
    broker,
    kept_later,
    key_files,
    pack_kept,
    project_homes,
    project_names,
    proxy_grant_ttl,
    registry,
    risk_service,
    run_links,
    support,
    terminal_words,
)
from harness.entries.contract import Connection, Outcome, RunContext, Runner
from harness.entries.manifest import agent_web, controls_of, on_host, workspace_of
from harness.entries.refusals import EntryRefused, refused_as
from harness.platform import native
from harness.runtime import (
    anchored,
    execve_guard,
    file_lock,
    person_places,
    proxy_socket,
    request_limit,
    served,
    socket_path,
    winsock_unix,
)
from harness.subscription import account_slots

# Which hosts a run may reach beside its own (native/src/entries/reach.rs).
_REACH = native.part("reach")

# How often the grant is kept alive while the entry runs.
HEARTBEAT = 30.0
# The public-web connections an entry run may make (manifest network.web: public) unless its
# manifest says its runs need more (network.web_connections) or the run sets its own limit
# (proxy_state.web_limit, `harness host run --max-web N`), and the most either may set. The one
# past the limit is refused and the run stopped.
WEB_LIMIT = 100
MAX_WEB_LIMIT = 2000
# The folder in a run's scratch where an entry's live preview bridge keeps its socket and the
# ports listening in its jail (manifest sandbox.preview; harness.ui.previews reads it).
PREVIEW_DIR = "haskap-preview"
# The longest an entry may stay paused inside its run (its whole jail held); then it is
# stopped. Each pause's length is recorded with its resume. HASKAP_ENTRY_PAUSE_MAX_S sets it.
PAUSE_MAX_S = 3600


# Returns: The longest an entry may stay paused, in seconds (at least 1).
def pause_max_s() -> int:
    try:
        return max(1, int(os.environ.get("HASKAP_ENTRY_PAUSE_MAX_S") or PAUSE_MAX_S))
    except ValueError:
        return PAUSE_MAX_S


# An installed entry whose pinned source is not where the run looks for it (installed before
# fetched sources moved to $HASKAP_UPSTREAM_ROOT, or the folder cleared): fetched again, the
# way an install fetches it, and kept only when its tree hash is the pinned one.
# Errors: EntryRefused naming the command that restores it, when it cannot be fetched.
def _restore_missing_source(entry) -> None:
    from harness.entries import upstream

    if entry.source_dir is None or not upstream.missing_source(entry.source_dir):
        return
    try:
        upstream.restore_from(entry.source_dir)
    except Exception as exc:
        raise EntryRefused(
            "{name}'s pinned source is missing and could not be fetched again ({error}); run "
            "`python -m harness.cli entries install {id}` while online to restore it",
            name=entry.manifest.name, error=str(exc), id=entry.id) from exc


# Returns: The (host, port) of the target URL from the run's inputs, or None when the
#   manifest does not scan a target app. The person confirms the target at R3 approval.
def _target_addr(m, inputs: dict[str, Path]) -> tuple[str, int] | None:
    given = inputs.get("target")
    if given is None or getattr(m.network, "target", "none") != "app":
        return None
    # (Its first non-empty line: a target file may carry the entry's own lines after it.)
    return _REACH.target(Path(given).read_text(encoding="utf-8"))


# Returns: The confirmed target app of a run of manifest ``m`` (with skill pack ``pack``, or
#   None) that its ``inputs`` name (_target_addr): its own, or, for a host agent running a pack
#   whose network is a target app (Claude-BugHunter's), the pack's, as the pack's other network
#   needs are its host's run's; None when neither has one.
def run_target(m, pack, inputs: dict[str, Path]) -> tuple[str, int] | None:
    own = _target_addr(m, inputs)
    if own is not None or pack is None:
        return own
    return _target_addr(pack.manifest, inputs)


# Returns: {host: ports} of the services a run of manifest ``m`` (with skill pack ``pack``, or
#   None) reaches beside its own hosts: the service hosts its accounts and its pack's name
#   (account_services), and the local servers of the person's on this computer its pack's
#   skills read (the pack's network.local_ports, at 127.0.0.1: Scientific Skills' autoskill
#   reads Screenpipe on 3030 and LM Studio on 1234).
def run_services(m, pack) -> dict[str, tuple[int, ...]]:
    own = account_services(m)
    if pack is None:
        return own
    local = getattr(pack.manifest.network, "local_ports", ()) or ()
    return _REACH.services(own, account_services(pack.manifest), list(local))


# This computer's loopback, as a service host's name.
_LOOPBACK = ("127.0.0.1", "localhost", "::1")


# Returns: The launch request's fields for ``services`` (run_services) and the run's confirmed
#   target app (``target_addr``, or None): the ports of the services off this computer, which
#   its jail's network sends to its way out ("service_ports"), and the loopback addresses of
#   those on it and of a target there, each listened for in its jail and carried to the way
#   out ("target_forward").
def service_request(services: dict[str, tuple[int, ...]],
                    target_addr: tuple[str, int] | None) -> dict:
    return _REACH.service_request(services, target_addr)


# Returns: [(host, port)] of the API servers a kubeconfig's ``text`` names (its clusters'
#   ``server:``, https unless it says http), localhost as 127.0.0.1; [] for a text that is none.
def kubeconfig_servers(text: str) -> list[tuple[str, int]]:
    import yaml

    try:
        doc = yaml.safe_load(text or "")
        clusters = [c.get("cluster") or {} for c in (doc or {}).get("clusters") or ()]
        named = [str(c.get("server") or "") for c in clusters]
    except (yaml.YAMLError, AttributeError, TypeError):
        return []
    return _REACH.kubeconfig_servers(named)


# Returns: {host: ports} of the person's own service hosts the connected accounts of manifest
#   ``m`` name (network.account_ports: the host in each named variable, on its ports, and on
#   the port the account's own <PREFIX>_PORT names beside a <PREFIX>_HOST or <PREFIX>_SERVER);
#   {} when none is connected. With ``sender``, those its sender reaches: these, and the ones only
#   it does (network.sender_account_ports).
def account_services(m, sender: bool = False) -> dict[str, tuple[int, ...]]:
    named = dict(getattr(m.network, "account_ports", None) or {})
    if sender:
        named.update(getattr(m.network, "sender_account_ports", None) or {})
    if not named:
        return {}
    from harness.entries import accounts

    # (A Kubernetes sign-in file: each API server it names, on its address's port.)
    clusters = {var: kubeconfig_servers(accounts.files_for(m).get(var, ""))
                for var in named if var.endswith("KUBECONFIG")}
    return _REACH.account_services(named, accounts.env_for(m), clusters)


# Returns: The Runner the entry's adapter defines (adapters/<id>_adapter/runner.py,
#   ``RUNNER``), loaded from its file.
# Errors: EntryRefused when the adapter has no runner.
def load_runner(entry: registry.Entry) -> Runner:
    if entry.custom:
        raise EntryRefused("{name} is a custom entry: none of its code runs outside its sandbox",
                           name=entry.manifest.name)
    path = entry.adapter_dir / "runner.py"
    spec = importlib.util.spec_from_file_location(
        f"haskap_entry_{entry.id.replace('-', '_')}", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise EntryRefused("{name}'s adapter has no runner.py", name=entry.manifest.name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    runner = getattr(module, "RUNNER", None)
    if runner is None:
        raise EntryRefused("{path} defines no RUNNER", path=str(path))
    return runner


# Returns: The installed folders entry ``entry``, the skill pack ``pack`` it runs and that pack's companions have,
#   each with the interpreters its environments were made from: what the broker gives their runs to read beside
#   the plan's own places.
def _installations(entry, pack) -> list[Path]:
    from harness.entries import install

    block = pack.manifest.pack if pack is not None else None
    out: list[Path] = []
    for one in (entry, pack, *(registry.get(c) for c in (block.companions if block else ()))):
        with contextlib.suppress(OSError, ValueError):
            root = install.installed(one) if one is not None else None
            if root is not None:
                out += [root, *install.interpreter_roots(root)]
    return out


# The controls a caller holds over a running entry: set ``stop`` to stop it; set and
# clear ``paused`` to pause and resume it.
class Controls:

    def __init__(self) -> None:
        self.stop = threading.Event()
        self.paused = threading.Event()


# Takes a place for a run of ``name`` on the account of each plan among ``connections``, waiting
#   while as many steps as the person allows work on it (harness.subscription.account_slots);
#   the wait, and its end, are emitted. An agent that ``leads`` a team, or has tools of its own,
#   offers its places to them.
# Returns: The places ({} when none is a plan); None when the person stopped it meanwhile.
def _plan_places(name: str, connections: list[str], controls: Controls, emit,
                 leads: bool = False) -> dict | None:
    from harness import providers
    from harness.entries import rehost

    plans = [rehost.PLANS[c][0] for c in connections if c in rehost.PLANS]
    if not plans:
        return {}
    team = account_slots.TEAM.get()
    waited = []

    def waiting(route: str) -> None:
        waited.append(route)
        emit({"event": "adapter_control", "control": "plan_place", "grant_id": "",
              "reason": providers.adapter(route).name})

    got = account_slots.wait_for(
        plans, {"entry": name}, loan=team.upper if team is not None and leads else team,
        stop=controls.stop.is_set, paused=controls.paused.is_set, waiting=waiting)
    if got is not None and waited:
        emit({"event": "adapter_control", "control": "plan_place_taken", "grant_id": "",
              "reason": ", ".join(providers.adapter(x).name for x in waited)})
    if got is not None and leads and team is not None:
        team.offer(got)
    return got


# Returns: The folder of files from the person's Library entry point ``point`` is given in
#   ``inputs`` (its input manifest.LIBRARY_INPUT, a folder Haskap staged), resolved; None when
#   it declares no such input or is given none.
# Errors: EntryRefused for one that is not a folder, or is a link.
def library_folder(point, inputs: dict) -> Path | None:
    from harness.entries.manifest import LIBRARY_INPUT

    given = inputs.get(LIBRARY_INPUT)
    if given is None or not any(p.name == LIBRARY_INPUT for p in point.inputs):
        return None
    path = Path(given)
    if path.is_symlink() or not path.is_dir():
        raise EntryRefused("its files from your Library are not a folder Haskap made")
    return path.resolve()


# Returns: What the task says of the files from the person's Library in ``folder``: where each
#   one is, read-only and outside the working copy, and what it is ("a spreadsheet").
def library_note(folder: Path) -> str:
    from harness.record import library_inputs

    files = sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink())
    lines = [f"- {p} ({library_inputs.words_of({'name': p.name})})" for p in files]
    return ("Files from the person's Library, read-only (outside your working copy: they are "
            "never part of your change; copy one into it only if the task asks):\n"
            + "\n".join(lines))


# Returns: (task ``text`` without what it says of the files from the person's Library in
#   ``folder``, that note; "" for no folder), for a page that takes no words of a task: what its
#   agent is told of them is then the adapter's to give as its instructions.
def without_library_note(text: str, folder: Path | None) -> tuple[str, str]:
    if folder is None:
        return text, ""
    note = library_note(Path(folder))
    return text.replace(note, ""), note


# The most of an agent's closing message that is recorded, in characters.
SAID_MAX = 12_000


# Runs ``entry_point_id`` of ``entry_id`` and waits for it.
# Inputs: proxy_state and provider: the run's ProxyState and the provider route its
#   grant goes to; proxy_port is the run's proxy port; workspace, outputs_dir, scratch
#   are folders the run may write (the broker refuses others); inputs map input names to
#   files; connection and model are what it runs on; checker is the run's RiskChecker;
#   broker_path is the broker's socket as the run sees it; tmp is the run's private /tmp
#   as it sees it, where the relay and risk sockets are made (on Windows, which has no /tmp,
#   socket_path.SHORT_DIR); call_id is the call admitted on the run's budget ledger that its
#   model requests are reserved and charged against;
#   machine names a machine (Settings, Machines) to run it on ("" for this computer: the
#   broker runs it there through harness.entries.remote, its way out and risk check
#   tunnelled back here); runner is the Runner to use instead of the adapter's own
#   (load_runner); second is a second connection's (provider route, model), for an entry
#   that takes two (manifest models.max_connections), given to its adapter as ctx.more;
#   workspace_skills are (name, folder) pairs of skills from the working copy that a host
#   agent is offered, read-only, as a pack's skills are (harness.host.workspace_skills
#   copied them into the run's folder, outside what the jail may write);
#   steering is the step's harness.entries.steering.Mailbox: its notes go into the entry's
#   requests through the proxy (or by its inside point that carries notes, on a connection
#   whose requests do not pass the proxy: harness.entries.injection.running_delivery), each
#   delivery emitted as adapter_steering; timeout_s, when given, is a shorter time limit than
#   its entry point's (a step's time_limit modifier); cap {"max_usd", "max_requests"} is its
#   step's spending cap (harness.host.modifiers): a request past it is refused unsent and the
#   entry stopped (its max_requests, a number or "none", wins over the person's choice for the
#   entry and for every entry: harness.runtime.request_limit; "at_most", a saved agent's own
#   limit, only lowers it); stops are steps of its own graph after which it is held (a checkpoint at an
#   injection point between its own steps), by holding its step (steering.hold); with
#   watch_files, each file it writes or changes in its outputs and its working copy is emitted
#   as an adapter_signal (as are the log lines its manifest's signal rules name); capabilities,
#   when given, are a person's saved agent's (harness.host.saved_agents): a host agent whose
#   runner narrows its tools to them (its narrows_to_capabilities) is given only those, and no
#   web grant without Web access; any other entry or runner is refused; team answers a host agent
#   that leads one (harness.host.lead.Team.handle), whose tools it is then offered; tools are the
#   custom entries a saved agent was given (harness.host.given_tools.Given), offered to it alike;
#   project is the name of the person's project the run works on (harness.entries.project_names;
#   "": none was said, and what it keeps between runs is its working copy's).
# Returns: The Outcome (a refused start is a "failed" Outcome with the reason).
# Errors: EntryRefused when the entry is not listed, not supported on the connection, or
#   its adapter cannot prepare the run, or a second connection is given to an entry that
#   takes one, is the same connection, or is not supported; nothing has started then.
def run_entry(entry_id: str, entry_point_id: str, *, proxy_state, proxy_port: int,
              provider: str, workspace: Path, outputs_dir: Path, scratch: Path,
              inputs: dict[str, Path], connection: str, model: str, checker,
              broker_path: str, tmp: Path = Path(socket_path.SHORT_DIR), base: Path | None = None,
              controls: Controls | None = None, goal: str = "", call_id: str = "",
              on_event: Callable[[dict], None] | None = None, machine: str = "",
              runner: Runner | None = None,
              second: tuple[str, str] | None = None,
              workspace_skills: tuple[tuple[str, Path], ...] = (),
              steering=None, timeout_s: int | None = None, cap: dict | None = None,
              stops: tuple[str, ...] = (), watch_files: bool = True,
              capabilities: frozenset[str] | None = None, as_check: bool = False,
              key_hosts: tuple[str, ...] = (), team=None, tools=None, project: str = "",
              approval: str = "", person_asked: str = "", _vm=None) -> Outcome:
    if team is not None and (machine or _vm is not None):
        # Its members' work is merged into its working copy while it works, which is here.
        raise EntryRefused("{name} leads a team, so it has to run on this computer itself",
                           name=entry_id)
    if sys.platform == "win32" and _vm is None and machine:
        # On Windows a saved Linux machine runs it the way this PC's Linux VM does
        # (harness.machines.machine_guest): Haskap on Windows installs entries for Windows,
        # so their installation is never what goes there.
        return _on_saved_machine(dict(locals()))
    if sys.platform in ("darwin", "win32") and _vm is None and not machine:
        # On a Mac, an entry macOS cannot hold natively runs in this Mac's Linux VM, and on
        # Windows one without a Windows build or that runs Linux containers in this PC's Linux
        # VM (harness.machines.vm_session), held for this run and released when it ends; and so
        # does one whose parts here are older than its pin, or that the native sandbox does not
        # hold now, where that VM is set up.
        asked = dict(locals())
        got = _in_linux_vm(asked)
        if got is not None:
            return got
    if tools is not None:
        # (It sees what they do to its working copy only once it is over: harness.host.given_tools.)
        tools.away = bool(machine) or _vm is not None
    controls = controls or Controls()
    emit = on_event or (lambda _e: None)
    entry = registry.get(entry_id, base)
    if entry is None:
        raise EntryRefused("no catalog entry “{id}”", id=entry_id)
    m = entry.manifest
    if entry.custom:
        # One of the person's custom entries: only as they approved it, checked again now.
        from harness.custom_entries import registry as custom_registry

        why = custom_registry.why_not(entry)
        if why is not None:
            raise refused_as(why)
    if capabilities is not None and m.kind != "host-agent":
        # A saved agent's capabilities narrow a host agent's own tools, and nothing else's.
        raise EntryRefused("{name} is not a host agent, so a saved agent cannot run on it",
                           name=m.name)
    why = support.refusal(m, connection, "machine" if machine else "local", entry_point_id)
    if why:
        raise refused_as(why)
    point = next((p for p in m.entry_points if p.id == entry_point_id), None)
    if point is None:
        raise EntryRefused("{name} has no entry point “{point}”", name=m.name,
                           point=entry_point_id)
    second_connection = _second_refusal(m, provider, connection, second,
                                        "machine" if machine else "local", entry_point_id)
    # (A step that was cut off, or goes on once its allowance is raised, runs in the folders it had: no link its
    # program left there leads what is written now out of them.)
    try:
        run_links.take(scratch, outputs_dir, [scratch, outputs_dir])
    except OSError as exc:
        raise refused_as(f"{m.name}: what an earlier run of it left cannot be looked at ({exc})") from exc
    pack, skills, workdir = None, (), None
    kept_said: list[str] = []
    kept_common = False
    kept_here: dict = {}
    if workspace_skills:
        # Skills an earlier host step wrote into the working copy, copied read-only by Haskap
        # (harness.host.workspace_skills): offered to a host agent as a pack's skills are.
        why = support.workspace_skills_refusal(m, "machine" if machine else "local")
        if why:
            raise refused_as(why)
        skills = tuple((str(n), Path(p)) for n, p in workspace_skills)
    if on_host(m, point):
        # A skill pack runs as a run of its host entry on this connection, the pack's skills
        # offered to it read-only (harness.entries.packs); its credit stays the pack's. So does
        # an own client's agent mode (an entry point of it that uses a host's).
        from harness.entries import packs

        try:
            pack, entry = packs.for_host(entry), packs.choose_host(entry, connection, model, base,
                                                   "machine" if machine else "local")
            if _vm is not None:
                # In the VM all of this is the guest's own: the pack installed there, the sets
                # of its optional data this run may use fetched there, then its working copy,
                # its checkout and its brief made there.
                skills = ()
                scratch.mkdir(parents=True, exist_ok=True)
                _keys_to(_vm, entry.manifest, pack, emit)
                _vm.pack_installed(pack, emit)
                _pack_first_use(pack, checker, emit, machine, _vm)
                # (What of it Haskap itself reads is here.)
                kept_said += pack_kept.before(pack, project, getattr(checker, "run_dir", None), ours=True)
                kept_here = pack_kept.there(pack, project, getattr(_vm, "where", ""))
                brief, workdir = _vm.pack(pack, point, outputs_dir=outputs_dir, scratch=scratch,
                                          checkout=not machine, said=emit, project=project,
                                          kept=kept_said, here=kept_here)
            else:
                skills = packs.skills(pack)
                # A pack that gives its host an engine's programs: installed as pinned (the
                # broker binds them), and its brief before the task.
                packs.tools(pack)
                # A pack whose host works in a writable copy of its source: made anew in the
                # scratch (never written back to catalog_upstream/).
                workdir = packs.prepare_workdir(pack, scratch)
                brief = packs.brief(pack, outputs_dir, workdir, point)
        except (ValueError, OSError) as exc:
            raise refused_as(exc) from exc
        if inputs.get("task") is not None:
            brief += _steps_brief(entry, pack, point)
        if brief and inputs.get("task") is not None:
            scratch.mkdir(parents=True, exist_ok=True)
            briefed = scratch / "pack-task.md"
            # (A task that starts one of its slash commands is what that command says.)
            asked = Path(inputs["task"]).read_text(encoding="utf-8")
            if pack_kept.in_common(pack, asked) and not pack_kept.in_common(pack, person_asked):
                # (Words of another step's, or of an agent's that leads this one, give it no more than its project's own.)
                kept_said.append(pack_kept.not_asked(pack))
            elif pack_kept.in_common(pack, asked):
                kept_common = not machine and _vm is None
                # (The other machine has the project's own alone.)
                kept_said.append(pack_kept.means(pack) if kept_common else pack_kept.not_in_common(pack))
            briefed.write_text(brief + "\n" + packs.command_task(
                pack, asked, "" if _vm is None else "the pack's source"), encoding="utf-8")
            inputs = {**inputs, "task": briefed}
        m = entry.manifest
        if _vm is None:
            # Its optional data its host's runs use (install.optional_data first_use), fetched
            # now the first time a run may use it, a large one once the person says yes.
            _pack_first_use(pack, checker, emit, machine)
            # And its environments for a set fetched now (install.environments with_data).
            _pack_later_environments(pack, emit, machine)
        if not machine and _vm is None:
            # Its checkout kept across its runs (pack.checkout), its Hub cache of the sets
            # fetched above made anew; on this computer only.
            try:
                packs.prepare_checkout(pack)
            except (ValueError, OSError) as exc:
                raise refused_as(exc) from exc
        if _vm is None:
            # What its scripts keep, apart for each project, as this run is given it, also on a machine.
            try:
                kept_said += pack_kept.before(pack, project, getattr(checker, "run_dir", None))
                if machine:
                    kept_said += pack_kept.left_here(pack, project)
            except (ValueError, OSError) as exc:
                raise refused_as(exc) from exc
    # Files from the person's Library (its input manifest.LIBRARY_INPUT: a folder of read-only
    # copies harness.host.graph staged outside the working copy): named in the task, each with
    # what it is, and bound read-only in its jail (below, after its runner's plan).
    library = library_folder(point, inputs)
    library_input = bool(library is not None and point.library_as
                         and inputs.get(point.library_as) is None)
    if library_input:
        # Its Library files are what it works on, as that input (its documents, its sources)
        # would be, when that input is not given; its task (which some read as settings or as
        # the text itself) is left as it is.
        inputs = {**inputs, point.library_as: library}
    if library is not None and inputs.get("task") is not None and not library_input:
        scratch.mkdir(parents=True, exist_ok=True)
        noted = scratch / "library-task.md"
        noted.write_text(Path(inputs["task"]).read_text(encoding="utf-8").rstrip() + "\n\n"
                         + library_note(library) + "\n", encoding="utf-8")
        inputs = {**inputs, "task": noted}
    from harness.entries import install

    if _vm is not None:
        # In this computer's Linux VM: its Linux build, installed there (the first run installs
        # it). On a saved machine alike (from Windows: harness.machines.machine_guest).
        if runner is not None and getattr(_vm, "backend", None) is not None:
            raise refused_as(f"{m.name} runs on {_vm.where}, where only its own adapter's "
                             "runner prepares it")
        if runner is not None and sys.platform == "win32":
            raise EntryRefused("{name} runs in this PC's Linux VM, where only its own "
                               "adapter's runner prepares it", name=m.name)
        if runner is not None:
            raise EntryRefused("{name} runs in this Mac's Linux VM, where only its own "
                               "adapter's runner prepares it", name=m.name)
        if pack is None:
            _keys_to(_vm, m, None, emit)
        try:
            installed = _vm.installed(entry, emit)
        except ValueError as exc:
            raise refused_as(exc) from exc
    else:
        m_install = m.install
        # A pinned program that is not there is refused as such, before any source is fetched.
        if not (m_install.method == "binary"
                and install.binary_found(m_install.toolchain) is None):
            _restore_missing_source(entry)
        installed = install.installed(entry)
    if installed is None:
        raise refused_as(install.not_installed(entry))
    if point.terminal and _vm is None:
        # The page its terminal is shown in, fetched by the first run that opens one.
        from adapters._shared import terminal

        try:
            terminal.ready(emit)
        except ValueError as exc:
            raise refused_as(exc) from exc
    if runner is None and entry.custom:
        # Its runner is called in a sandbox of its own (harness.custom_entries.confined). (One
        # whose entry point runs on a host agent has that host's runner.)
        from harness.custom_entries import confined

        runner = confined.ConfinedRunner(entry, broker_path)
        # What it sees as the home it keeps, made for this project.
        if _vm is None:
            try:
                kept_said += project_homes.before(entry, project)
            except (ValueError, OSError) as exc:
                raise refused_as(exc) from exc
    runner = runner or load_runner(entry)
    if capabilities is not None and not getattr(runner, "narrows_to_capabilities", False):
        # Its tools cannot be narrowed to the agent's capabilities: it never runs one.
        raise EntryRefused("{name} cannot give a saved agent only the tools its "
                           "capabilities name", name=m.name)
    for d in (outputs_dir, scratch):
        d.mkdir(parents=True, exist_ok=True)
    if _vm is None and hasattr(runner, "first"):
        _made_ready(runner, entry, point, inputs, emit, {
            "proxy_state": proxy_state, "proxy_port": proxy_port, "provider": provider,
            "connection": connection, "model": model, "checker": checker, "broker_path": broker_path,
            "tmp": tmp, "base": base, "controls": controls, "call_id": call_id}, scratch)
    # An entry that calls no model holds no grant and has no way to the proxy.
    from harness.entries.manifest import calls_model as _calls

    calls_model = _calls(m, point)
    # How many model requests it may make (its step's own cap, then the person's choice for its
    # pack, its own, and every entry: harness.runtime.request_limit), lowered by a saved
    # agent's own limit (cap["at_most"]); where the person changes it, for a run it stops.
    limit = request_limit.lowered(
        request_limit.resolve((pack.id if pack else "", entry.id),
                              (cap or {}).get("max_requests")),
        (cap or {}).get("at_most"), m.limits.requests if m.limits else None)
    where_limit = limit.where((pack or entry).manifest.name)
    # Whether it makes images (its own manifest's, or its skill pack's network.images).
    makes_images = bool(getattr(m.network, "images", False)
                        or (pack is not None and getattr(pack.manifest.network, "images", False)))
    # Whether its tools use Gemini themselves (network.gemini, its own or its pack's).
    uses_gemini = bool(getattr(m.network, "gemini", False)
                       or (pack is not None and getattr(pack.manifest.network, "gemini", False)))
    # Whether it makes speech with OpenAI's voices (network.speech, its own or its pack's).
    makes_speech = bool(getattr(m.network, "speech", False)
                        or (pack is not None and getattr(pack.manifest.network, "speech", False)))
    # Whether it makes embeddings (network.embeddings, its own or its pack's).
    makes_embeddings = bool(getattr(m.network, "embeddings", False) or (
        pack is not None and getattr(pack.manifest.network, "embeddings", False)))
    # A place on each plan it works on (harness.subscription.account_slots): held until it ends,
    # waited for while as many steps as the person allows work on that plan.
    places = _plan_places(m.name, [c for c in (connection, second_connection) if calls_model and c],
                          controls, emit, leads=team is not None or tools is not None)
    if places is None:
        return Outcome(status="stopped", detail="stopped by the person")
    token, grant_id = (_model_grant(m, proxy_state, entry.id, provider, connection, call_id,
                                    images=makes_images, gemini=uses_gemini,
                                    speech=makes_speech, embeddings=makes_embeddings)
                       if calls_model else ("", ""))
    # A second connection's grant: the same admitted call, so the same budget and bounds.
    more, second_grants = (), []
    if second_connection:
        token2, grant2 = _model_grant(m, proxy_state, entry.id, second[0], second_connection,
                                      call_id, images=makes_images,
                                      embeddings=makes_embeddings)
        more = (Connection(connection=second_connection, model=second[1],
                           proxy_token=token2),)
        second_grants = [grant2]
    # Its tools' own model calls (manifest tool_routes and intercept, its own or its pack's):
    # a grant of the run on each provider they reach, on the same admitted call (the run's
    # own grant where it is that provider's), so they are metered under the run's spending
    # cap and recorded like its client's (harness.entries.manifest's header).
    routes_of, hosts_of = _tool_routes(m, pack)
    tool_tokens, tool_grants = {}, []
    # The providers whose tool routes are answered by the run's own plan (ToolRoute.plan).
    plan_routes: set[str] = set()
    if calls_model:
        from harness.entries.manifest import INTERCEPT_HOSTS

        # A tool's own provider search (OpenRouter's web search and the like) where the run's
        # search is recorded: counted against the run's searches and recorded by the proxy.
        tool_search = any((x.controls or {}).get("search") == "recorded"
                          for x in (m, pack.manifest if pack else None) if x is not None)
        from harness.entries.manifest import PLAN_FAMILY

        for prov in sorted({r.provider for r in routes_of}
                           | {INTERCEPT_HOSTS[h][0] for h in hosts_of}):
            if prov == provider and token:
                tool_tokens[prov] = token
                if PLAN_FAMILY.get(connection) == prov:
                    plan_routes.add(prov)
                continue
            # A route of the run's own plan's family that asks for it (ToolRoute.plan): its
            # calls answered by the plan's own client, re-hosted, on a grant of the run.
            on_plan = (PLAN_FAMILY.get(connection) == prov
                       and any(r.provider == prov and r.plan for r in routes_of))
            if on_plan:
                plan_routes.add(prov)
            elif prov == "antigravity":
                # The person's own Antigravity CLI, while it is signed in and allowed: each call
                # answered by a turn of it, on a grant of the run (ToolRoute.plan).
                if not _antigravity_ready():
                    continue
                tool_tokens[prov], gid = _model_grant(
                    m, proxy_state, entry.id, prov, "antigravity_sub", call_id,
                    rehost_on="antigravity_sub")
                tool_grants.append(gid)
                continue
            tok, gid = (_model_grant(m, proxy_state, entry.id, _plan_route(connection),
                                     connection, call_id, images=makes_images,
                                     rehost_on=connection)
                        if on_plan else
                        _model_grant(m, proxy_state, entry.id, prov,
                                     # The person's local model is its own connection.
                                     "local" if prov == "local" else "api_key", call_id,
                                     images=makes_images, gemini=uses_gemini,
                                     search=tool_search, speech=makes_speech,
                                     embeddings=makes_embeddings))
            tool_tokens[prov] = tok
            tool_grants.append(gid)
    # A grant of its own for Haskap's search service, for an entry that needs web search
    # (harness.entries.search_service); none when no search connection can be used. A skill
    # pack's need is its host's run's (its host is given the service as a tool), and an
    # entry that only reads pages (network.fetch: haskap) gets a grant that may not search.
    nets = [m.network, *([pack.manifest.network] if pack else [])]
    # Public web pages, for an entry (or a pack's host) that reads them itself, within the
    # run's web limit.
    reads_web = any(getattr(n, "web", "none") == "public" for n in nets) \
        or (pack is not None and agent_web(pack.manifest))
    # An entry point of its own that reads the public web where its entry does not (ZAP's
    # intercepting proxy, which reaches whatever site the person's own browser asks it for):
    # within the most the run's limit may be unless the run sets its own (a person's browsing
    # makes many connections).
    point_web = getattr(point, "web", "") == "public" and not reads_web
    reads_web = reads_web or point_web
    # A skill pack's own hosts (its tools reach them, from its host's jail), beside its
    # host's.
    pack_hosts = tuple(h for h in (pack.manifest.network.hosts if pack else ())
                       if h not in m.network.hosts)
    # The hosts of its remote MCP servers whose accounts the person connected (manifest
    # pack.remote_mcp), on port 443 only, beside them.
    remote: list[str] = []
    if pack is not None and pack.manifest.pack is not None and pack.manifest.pack.remote_mcp:
        from harness.entries import packs as _packs

        remote = [r["host"] for r in _packs.remote_mcp_servers(pack).values()]
        pack_hosts = tuple(dict.fromkeys((*pack_hosts,
                                          *(h for h in remote if h not in m.network.hosts))))
    web_limit = (web_limit_for(getattr(proxy_state, "web_limit", 0), nets, point_web)
                 if reads_web else None)
    searches = any(getattr(n, "search", "none") == "haskap" for n in nets)
    fetches = not searches and any(getattr(n, "fetch", "none") == "haskap" for n in nets)
    search_token, search_grant, search_refusal = "", "", ""
    if (searches or fetches) and getattr(proxy_state, "search_off", False):
        # The run's settings turn Haskap's search and fetch off: no grant, no web tools.
        search_refusal = "web search is off for this run"
    elif (searches or fetches) and capabilities is not None and "web_access" not in capabilities:
        # A saved agent without Web access: no grant, no web tools.
        search_refusal = "this agent does not have Web access"
    elif searches or fetches:
        search_token, search_grant, search_refusal = _search_grant(
            m, proxy_state, entry.id, provider, call_id, fetch_only=fetches)
        if not search_token and (m.kind == "host-agent" or m.agents):
            # A host agent (or an orchestrator of them) with no search connection to use still
            # reads pages: a grant for pages alone, search_refusal saying why it cannot search.
            search_token, search_grant, _ = _search_grant(
                m, proxy_state, entry.id, provider, call_id, fetch_only=True)
    risky = controls_of(m, point)["risky_commands"] in (
        "environment-shim", "hooks", "execve-audit") \
        or "container-engine" in m.sandbox.needs
    # (An entry whose own containers run commands, ZAP's scans in its pinned image: Haskap's
    # container engine checks each exec there, so its run has the check even where its own
    # jail runs no command of the model's: risky_commands no-commands.)
    used = [connection, *(c.connection for c in more)] if calls_model else []
    ran = False
    signed: list[str] = []
    account_env = None
    account_files: dict = {}
    ctx = None
    counted = None
    kept_there: dict | None = None
    counting: tuple[str, ...] = ()
    meter = None
    kept_words, kept_late = "", False
    # The links of Haskap's own in its private folder as its program is started; None before that.
    links = None

    # Puts away what the run leaves for the next one, once no link its program left in ``of`` leads anywhere.
    def put_away(of) -> None:
        nonlocal kept_words, kept_late
        run_links.take(scratch, outputs_dir, of, links)
        if _vm is None:
            kept_words, kept_late = _kept_for_next(runner, ctx)

    # (What it leaves there opens nothing of the person's to the tests and installs that come after.)
    person_places.agents_write(workspace)
    try:
        ctx = RunContext(
            entry=entry, entry_point=point, install_dir=installed, workspace=workspace,
            outputs_dir=outputs_dir, scratch=scratch, inputs=dict(inputs),
            connection=connection, model=model, proxy_port=broker.PROXY_PORT,
            proxy_token=token, risk_socket=broker.RISK_INSIDE if risky else "",
            skills=skills, pack=pack.id if pack else "", more=more,
            search_token=search_token, search_refusal=search_refusal,
            # Every run can ask the person a question and wait for the answer
            # (harness.entries.ask_person, its socket bound in by the broker).
            asks=True, steps=_told_steps(entry, pack, point), team=team is not None,
            entry_tools=tuple(tools.names) if tools is not None else (), capabilities=capabilities, request_limit=limit.value,
            # (In this Mac's Linux VM it runs as on a machine: away from the plan's sign-in,
            # its places shipped there and back.)
            compute="machine" if machine or _vm is not None else "local", as_check=as_check,
            # (Read here, before anything of the entry starts: harness.entries.project_names.)
            project=project, project_before=project_names.before(project)
            if project and entry.manifest.sandbox.home else ())
        # (First: one that was cut off may have had the folders this one has, and its end clears them.)
        from_before = kept_later.before(entry, runner, _kept_for_next, _runner_ended) if _vm is None else []
        # (Before its adapter writes one of the person's keys anywhere.)
        with contextlib.suppress(OSError):
            key_files.begin(entry.id, runner, scratch)
        if point.terminal:
            # Only the person's own page may type in its terminal.
            from adapters._shared import terminal as _terminal

            terminal_words.begin(scratch, _terminal.PORT)
        if pack is None and _vm is None and not entry.custom:
            # What its own runs keep apart for each project (an entry that is a pack as well), as this one is given it.
            try:
                kept_said = pack_kept.before(entry, project, getattr(checker, "run_dir", None))
            except (ValueError, OSError) as exc:
                raise refused_as(exc) from exc
        if pack is None and machine and _vm is None:
            try:
                kept_said += pack_kept.left_here(entry, project)
            except (ValueError, OSError) as exc:
                raise refused_as(exc) from exc
        try:
            # In the VM its adapter prepares it there, on Linux, with its places shipped.
            plan = (runner.prepare(ctx) if _vm is None else _vm.prepare(
                ctx, extra=(*((library,) if library is not None else ()),
                            *(p for _n, p in workspace_skills)), kept=kept_said))
        except ValueError as exc:
            from adapters._shared import own_sessions

            if isinstance(exc, own_sessions.NoSession) and (was := project_names.was_at(project)):
                # (The person's folder of it may be one they moved: only they can say.)
                place, now, found = was
                refused = EntryRefused("{name} cannot run this: {error}. {found} If this folder is that project, this "
                                       "gives it that project's conversations: {command}", name=m.name, error=str(exc),
                                       found=found, command=project_names.command(place, now))
                refused.moved_from = place
                raise refused from exc
            raise EntryRefused("{name} cannot run this: {error}", name=m.name,
                                   error=getattr(exc, "say", None) or str(exc)) from exc
        if pack is not None and pack.manifest.pack is not None and pack.manifest.pack.keys_outside:
            from dataclasses import replace as _replace_keys

            plan = _replace_keys(plan, keys_outside=pack.manifest.pack.keys_outside)
        if library is not None and library not in plan.ro:
            # Its Library files: read-only at the path the task names, whatever its runner
            # binds (never one of its writable places: the copies are outside them).
            from dataclasses import replace as _replace_library

            if any(library == Path(w) or Path(w) in library.parents for w in plan.rw):
                raise EntryRefused("{name} would be able to change its files from your "
                                   "Library: they must be outside every place it writes",
                                   name=m.name)
            plan = _replace_library(plan, ro=(*plan.ro, library))
        if routes_of and tool_tokens:
            # Its tools' routes: the run's proxy as each one's address, the run's grant on that
            # provider as its key (the tool's own documented variables), unless set already.
            plan = with_routes(m.name, plan, routes_of, tool_tokens,
                               client_env=getattr(runner, "client_env", None)
                               or (() if entry.custom
                                   else getattr(load_runner(entry), "client_env", ())))
        if pack is not None and pack.manifest.pack is not None \
                and "codex" in pack.manifest.pack.clients:
            # Its scripts' nested Codex (pack.clients codex, harness.entries.broker): how the
            # run reaches OpenAI's models, for its placeholder sign-in, and Haskap's search
            # and fetch, given to it as MCP tools when the run holds a search grant.
            from dataclasses import replace as _replace_nested

            from adapters._shared import search_env

            web = search_env.for_run(ctx)
            if search_refusal:
                web.pop(search_env.URL_ENV, None)
            plan = _replace_nested(plan, env={
                **web, **dict(plan.env),
                "HASKAP_NESTED_CODEX_ACCOUNT": ("chatgpt" if "openai" in plan_routes
                                                else "apikey")})
        if pack is not None and pack.manifest.pack is not None \
                and pack.manifest.pack.accounts_env:
            # Its tools' own keys (the accounts it declares that the person connected): in a
            # .env file under its host's home, in the run's private scratch, removed when the
            # run ends (pack.accounts_env).
            account_env = _write_accounts_env(pack.manifest, plan, scratch)
        # Its accounts' files (a service account's JSON: accounts Field.file), each a private
        # file in the run's scratch, its variable naming it; removed when the run ends. On a
        # machine the copy sent there is one of the same shape, its keys placeholders
        # (harness.entries.intercept.KeyPlan, harness.entries.remote._without_keys).
        account_files = (_write_account_files((pack or entry).manifest, plan, scratch)
                         if plan.accounts and not plan.keys_outside else {})
        if account_files:
            from dataclasses import replace as _replace_files

            plan = _replace_files(plan, env={**dict(plan.env),
                                             **{k: str(v) for k, v in account_files.items()}})
        if pack is not None and getattr(pack.manifest.network, "images", False) and token:
            # A skill pack that makes images: its tools find OpenAI's Images API at the proxy,
            # on the run's grant (harness.runtime.images), unless its host set them itself. (Not
            # because its host makes images with a tool of its own: the grant then stays the
            # host's, out of every command.)
            from dataclasses import replace as _replace_env

            plan = _replace_env(plan, env={
                "OPENAI_BASE_URL": f"http://127.0.0.1:{broker.PROXY_PORT}",
                "OPENAI_API_KEY": token, **dict(plan.env)})
        if grant_id and hasattr(proxy_state, "set_model"):
            # The run's model on its grant, which a model listing on it names (GET /v1/models).
            proxy_state.set_model(grant_id, model)
        if plan.model_names and grant_id:
            # The names its client is given for the run's model, read back as it by the proxy.
            bare = model.split("/", 1)[1] if "/" in model else model
            try:
                proxy_state.name_models(grant_id, plan.model_names, bare)
            except ValueError as exc:
                raise EntryRefused("{name} cannot run this: {error}", name=m.name,
                                   error=getattr(exc, "say", None) or str(exc)) from exc
        if plan.role_models and grant_id and hasattr(proxy_state, "name_role_models"):
            # The other models an entry with several model roles uses, each on the run's own
            # connection: the proxy forwards a request naming one to that model, checked to be
            # one the connection serves (the run's spending limit still holds).
            try:
                proxy_state.name_role_models(grant_id, plan.role_models)
            except ValueError as exc:
                raise EntryRefused("{name} cannot run this: {error}", name=m.name,
                                   error=getattr(exc, "say", None) or str(exc)) from exc
        if plan.plan_rehosted and grant_id:
            # Its agent reaches the plan re-hosted (OpenCode on it, where the plan's own client
            # cannot go): its grant is re-hosted there, as the agent's own run's would be.
            proxy_state.set_rehost(grant_id, connection)
        # The plan's own client on a machine: its requests, in its own shape alone, relayed by
        # the proxy here with the plan's sign-in, which never leaves this computer
        # (harness.subscription.claude_relay).
        if (machine or _vm is not None) and grant_id \
                and support.relayed_on_machine(m, connection) \
                and not plan.plan_rehosted \
                and not getattr(proxy_state, "set_relay", lambda _g: False)(grant_id):
            raise EntryRefused("{name} cannot reach its plan from a machine: its grant "
                               "could not be relayed", name=m.name)
        if plan.gemini_client and grant_id:
            # Its agent's model client speaks Gemini's API (a hosted Gemini CLI): its Gemini
            # requests are the run's model's, on the run's provider.
            proxy_state.set_client(grant_id, "gemini")
        if plan.meter_bound and limit.value != request_limit.RECOMMENDED:
            # Its requests counted by Haskap's meter: held to the number the person chose
            # (counted still, with no bound that stops it, when they chose no limit).
            from dataclasses import replace as _replace

            plan = _replace(plan, meter_bound=limit.number or request_limit.NO_LIMIT)
        if plan.agent_jails and machine:
            raise EntryRefused("{name}'s agents each run in a jail of their own, which "
                               "Haskap gives only on this computer so far", name=m.name)
        # An agent that asks for it has a grant of its own, on the same admitted call, in the
        # place of the run's on its connection (AgentJail.own_grant).
        jail_grants: dict[str, str] = {}
        if any(a.own_grant for a in plan.agent_jails):
            plan, jail_grants = _own_grants(
                plan, proxy_state, entry.id, call_id, base,
                {connection: provider, **({second_connection: second[0]} if second else {})})
            second_grants += list(jail_grants.values())
        # The connections of agents in jails of their own leave through those jails alone;
        # the orchestrator's way out carries only the rest (none at all when it is left
        # with nothing to reach). (An orchestrator whose own agents are on the run's connection
        # beside one with a grant of its own keeps it.)
        apart = {a.connection for a in plan.agent_jails
                 if not (a.own_grant and a.connection == connection)}
        mine = [c for c in used if c not in apart]
        # The connection its own client reaches through the plan's allow-list route ("" for
        # none), and whether any other needs the proxy beside it.
        # Hosts it reaches only when its task asks for them (network.on_request: promptfoo
        # MCP's remote test data), given as hosts its inputs name.
        plan = _on_request(m, pack, plan, inputs)
        # Hosts its run's own inputs name (its remote MCP servers), for an entry whose manifest
        # reaches them (network.input_hosts): through its one way out beside its own, recorded.
        given_hosts = _input_hosts(m, pack, plan)
        if given_hosts:
            pack_hosts = tuple(dict.fromkeys((*pack_hosts, *given_hosts)))
            emit({"event": "adapter_control", "control": "hosts_allowed",
                  "hosts": list(given_hosts), "grant_id": grant_id,
                  "reason": "the run's inputs name " + ", ".join(given_hosts)})
        # The services of the keys for runs the person gave this run (harness.runtime.run_keys,
        # in its working folder's .env): their addresses, port 443, through the same way out,
        # recorded. Never on a machine (its working folder would carry the keys there).
        if key_hosts:
            if machine:
                raise EntryRefused("keys for runs are given only to steps on this computer, "
                                   "and {name} runs on a machine", name=m.name)
            keyed = tuple(h for h in key_hosts if h not in pack_hosts and h not in m.network.hosts)
            pack_hosts = tuple(dict.fromkeys((*pack_hosts, *keyed)))
            if keyed:
                emit({"event": "adapter_control", "control": "hosts_allowed",
                      "hosts": list(keyed), "grant_id": grant_id,
                      "reason": "the keys for runs the person gave this run are for "
                                + ", ".join(keyed)})
        # Hosts its account's service makes as it runs, named only then (LaunchPlan
        # .host_patterns: a Browser Use Cloud browser's), and those a pack's MCP server's
        # account-only tools reach (pack.mcp by_account), each declared for an account of its
        # manifest the person connected (way_out.ACCOUNT_PATTERNS), for this run alone.
        host_patterns, account_hosts, why_patterns = _account_patterns(
            m, pack, plan, _asked_on_request(m, pack, inputs)[1])
        if account_hosts:
            pack_hosts = tuple(dict.fromkeys((*pack_hosts, *account_hosts)))
        if host_patterns or account_hosts:
            emit({"event": "adapter_control", "control": "hosts_allowed",
                  "hosts": list(account_hosts), "patterns": list(host_patterns),
                  "grant_id": grant_id, "reason": why_patterns})
        if (host_patterns or account_hosts or remote) and pack is not None \
                and not pack.manifest.network.hosts:
            # (A pack with hosts of its own has these set by the broker.)
            from dataclasses import replace as _replace_proxy

            way = f"http://127.0.0.1:{broker.PROXY_PORT}"
            plan = _replace_proxy(plan, env={
                "HTTPS_PROXY": way, "https_proxy": way, "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost", **dict(plan.env)})
        # Of those, the ones its inputs name by an http:// URL (LaunchPlan.http_hosts): port
        # 80 too, plain HTTP, public addresses only, within the run's web limit.
        # So are the ones its manifest says its own programs ask that way (network.http_hosts).
        http_hosts = tuple(dict.fromkeys((
            *(h for h in (str(x).strip().lower() for x in (plan.http_hosts or ()))
              if h in given_hosts),
            *m.network.http_hosts, *(pack.manifest.network.http_hosts if pack else ()))))
        # (An orchestrator whose agent reaches the plan re-hosted goes through the proxy there.)
        # (The plan's own client on a machine is relayed through the proxy, its sign-in kept
        # here: support.relayed_on_machine; in this Mac's Linux VM alike.)
        gated_ok = (lambda c: _through_gate(m, c) and not (plan.plan_rehosted
                                                           and c == connection)
                    and not ((machine or _vm is not None)
                             and support.relayed_on_machine(m, c)))
        gate_conn = next((c for c in mine if gated_ok(c)), "")
        proxied = any(not gated_ok(c) for c in mine)
        gated = bool(gate_conn)
        target_addr = run_target(m, pack, inputs)
        services = run_services(m, pack) if plan.accounts else {}
        # Its servers the person's own services call into, where their accounts are
        # connected (manifest network.inbound): listened for on this computer, on Linux and
        # Windows (a Mac jail has no network of its own to carry them into); not on a machine.
        # On Windows its server listens at a port of its own in the jail (inbound.inside).
        from harness.entries import inbound

        inbound_at = (inbound.listeners(m, point.id)
                      if inbound.carried(sys.platform) and not machine else [])
        inbound_ports, inbound_env = inbound.inside(m, inbound_at)
        # (An account that names this computer at a port its own server has in the jail names that
        # server: DuckDB serving the database the person's other DuckDBs here read. A listener
        # carrying the port out would take it from the server.)
        services = {h: left for h, ps in services.items() if (left := tuple(
            p for p in ps if h not in _LOOPBACK or p not in inbound_ports.values()))}
        if inbound_env:
            from dataclasses import replace as _replace_inbound

            plan = _replace_inbound(plan, env={**dict(plan.env), **inbound_env})
        # Where it cannot be carried (a Mac, Windows, a machine), said, not left to receive
        # nothing without a word.
        for words in inbound.unavailable(m, sys.platform, machine, point.id):
            emit({"event": "adapter_control", "control": "inbound_unavailable",
                  "reason": words})
        # A loopback port of its jail its entry point exposes to this computer for this run
        # alone (LaunchPlan.exposed_port: ZAP's proxy, which the person points their own
        # browser at): listened for on this computer's loopback (at the same port, else a free
        # one), each connection carried in through its preview's bridge, its address given to
        # it (HASKAP_EXPOSED_ADDRESS) and recorded. On a machine, carried there through the
        # connections its bridge keeps open home through a tunnel (inbound.serve_machine_bridge,
        # as its live preview is).
        exposed = int(getattr(plan, "exposed_port", 0) or 0)
        exposed_at = None
        if exposed:
            if not getattr(point, "exposes", False) or not m.shows_preview(point):
                raise EntryRefused("{name}'s {point} exposes no port to this computer",
                                   name=m.name, point=point.id)
            # (Windows carries it in through its preview's bridge as Linux does; a Mac's jail
            # has no bridge it could carry it through.)
            if not machine and _vm is None and not sys.platform.startswith(("linux", "win32")):
                raise EntryRefused("{name}'s {point} serves this computer from a jail on "
                                   "Linux: on this computer, on a machine or in this Mac's "
                                   "Linux VM", name=m.name, point=point.id)
            if not 1024 <= exposed <= 65535 or exposed in tuple(plan.preview_exclude):
                raise EntryRefused("{name} cannot expose port {port}", name=m.name, port=exposed)
            exposed_at = inbound.exposed(exposed)
            from dataclasses import replace as _replace_exposed

            plan = _replace_exposed(plan, env={
                **dict(plan.env),
                "HASKAP_EXPOSED_ADDRESS": "{}:{}".format(*exposed_at.getsockname()[:2])})
        own = tuple(getattr(pack.manifest.network, "local_ports", ()) or ()) if pack else ()
        if own:
            emit({"event": "adapter_control", "control": "local_server",
                  "ports": list(own), "grant_id": grant_id,
                  "reason": f"{pack.manifest.name}'s skills read the person's own local "
                            "servers on this computer's ports "
                            + ", ".join(str(p) for p in own)})
        if target_addr is None and getattr(plan, "local_port", 0):
            # One of its project's own local servers on this computer, which its task picked
            # (manifest network.local_ports).
            if plan.local_port not in getattr(m.network, "local_ports", ()):
                raise EntryRefused("{name} may reach only the local servers its manifest "
                                   "names, not port {port}", name=m.name, port=plan.local_port)
            target_addr = ("127.0.0.1", int(plan.local_port))
            emit({"event": "adapter_control", "control": "local_server",
                  "port": int(plan.local_port), "grant_id": grant_id,
                  "reason": f"its task uses its local server on this computer's port "
                            f"{plan.local_port}"})
        cut_off = plan.offline or (
            bool(apart) and not mine and not search_token
            and not m.network.hosts and not pack_hosts and not reads_web
            and target_addr is None and not host_patterns)
        gates: list = []
        way_out = (contextlib.nullcontext(None) if cut_off else
                   _way_out(m, gate_conn or connection, gated, tmp, emit, grant_id,
                            proxy_port if calls_model or search_token else None,
                            # The search service is on the model proxy: through a
                            # plan's gate, relayed there too.
                            relay_too=gated and (proxied or bool(search_token)),
                            gates=gates,
                            record=(Path(checker.run_dir) / way_out_record()
                                    if getattr(checker, "run_dir", None) else None),
                            web_limit=web_limit, extra_hosts=pack_hosts,
                            target=target_addr, services=services, http_hosts=http_hosts,
                            host_patterns=host_patterns))
        grant_of = {connection: grant_id,
                    **{x.connection: g for x, g in zip(more, second_grants)}}
        exec_record = (str(Path(checker.run_dir) / execve_guard.RECORD_NAME)
                       if getattr(checker, "run_dir", None) else "")
        browser = _browser_of(m, pack, checker, scratch, plan, proxy_state, emit,
                              (pack or entry).id, workspace=workspace)
        if browser is not None and not machine and _vm is None:
            # What its browser downloads, read by it as each file ends: at the very path the
            # run's safety check knows as downloaded this run, never changed or started unasked.
            from dataclasses import replace as _replace_downloads

            from harness.runtime import browser_relay

            got_at = Path(browser.request["downloads"])
            plan = _replace_downloads(plan, ro=(*plan.ro, got_at), env={
                **dict(plan.env), browser_relay.DOWNLOADS_ENV: str(got_at)})
        # Its step's notes and spending cap on its grants, at the proxy; on a connection whose
        # requests do not pass the proxy, its notes are given by its inside point's hook.
        from harness.entries import injection

        model_grants = [g for g in (grant_id, *second_grants, *tool_grants) if g]
        delivery = injection.running_delivery(m, connection)[0] if calls_model else ""
        steers = hasattr(proxy_state, "steer") and hasattr(proxy_state, "cap")
        if steering is not None and delivery == "proxy" and steers:
            proxy_state.steer(model_grants, steering)
        max_usd = (cap or {}).get("max_usd")
        if model_grants and steers and (max_usd is not None or limit.number is not None):
            proxy_state.cap(model_grants, max_usd=max_usd, max_requests=limit.number,
                            where=where_limit,
                            **({} if limit.source == "step" else {"what": "this run's limit"}))
        hook_notes = (steering, delivery.split(":", 1)[1], delivery.split(":", 1)[0]) \
            if steering is not None and delivery.startswith(("hook:", "session:")) else None
        live = _Live((pack or entry).manifest, point, steering, emit, grant_id, proxy_state, model_grants, checker,
                     workspace if workspace_of(m, point) == "rw" else None, outputs_dir,
                     stops if steering is not None else (), watch_files, exec_record)
        request_lines = list(live.patterns)
        if live.asks and hasattr(proxy_state, "follow"):
            proxy_state.follow(model_grants, live.asks)
        # A search of its that is billed to a key counts toward its step's cap too.
        if model_grants and steers and _search_bills(proxy_state, search_grant):
            proxy_state.cap_join(model_grants[0], search_grant)
        with contextlib.ExitStack() as stack:
            if not machine and _vm is None and (gated or any(
                    (host := registry.get(a.host, base)) is not None and _through_gate(host.manifest, a.connection)
                    for a in plan.agent_jails)):
                # (The sign-ins a person made in Claude Code to their tool servers are each project's own.)
                from harness.subscription import tool_signins

                signed = stack.enter_context(tool_signins.during(
                    project or project_names.of(workspace), getattr(checker, "run_dir", None)))
            if steers:
                stack.callback(proxy_state.steer, model_grants, None)
                stack.callback(proxy_state.cap, model_grants)
            if live.asks and hasattr(proxy_state, "follow"):
                stack.callback(proxy_state.follow, model_grants, [])
            relay = stack.enter_context(way_out)
            risk = stack.enter_context(
                risk_service.serve(checker, agent=entry.id, goal=goal, parent=tmp,
                                   notes=hook_notes))
            # The skills an orchestrator renders for its agents, checked and recorded by Haskap
            # before each call (harness.entries.rendered_skills); on a machine the jail's
            # client writes the checked bytes itself, into a folder of the calls' own.
            skills_svc = None
            if plan.offered_skills is not None:
                from harness.entries import rendered_skills

                skills_svc = stack.enter_context(rendered_skills.serve(
                    roots=tuple(plan.rw), offered=None if machine else plan.offered_skills,
                    record=(Path(checker.run_dir) / rendered_skills.RECORD
                            if getattr(checker, "run_dir", None) else scratch / rendered_skills.RECORD),
                    entry_id=(pack or entry).id, parent=tmp))
            # The count of its agents' requests Haskap keeps outside the jail, and its bound
            # (harness.entries.meter_service).
            if plan.meter_bound:
                from harness.entries import meter_service

                meter = stack.enter_context(meter_service.serve(
                    bound=int(plan.meter_bound),
                    record=(Path(checker.run_dir) / meter_service.RECORD
                            if getattr(checker, "run_dir", None) else None), parent=tmp,
                    # Its agents in jails of their own: those on a plan's own client report to
                    # it, the others are counted at the proxy, and both are the run's. (Of an
                    # orchestrator with agents of its own on the run's connection, which report
                    # to it, only those with a grant of their own are counted there too.)
                    also=((lambda: proxy_state.requests_on(
                        list(jail_grants.values()) or model_grants))
                          if plan.agent_jails and steers else None)))
            # The person asked a question by its tool, the run held until they answer
            # (harness.entries.ask_person): kept in the run's folder, where its page reads it.
            from harness.entries import ask_person, senders
            from harness.runtime import approval_settings

            # Its tools' senders on this computer (harness.entries.senders: browser-use's
            # browser_feedback), asked through the same socket.
            sending = senders.for_run(
                (pack, entry), broker_path=broker_path, tmp=tmp, folder=scratch / "senders",
                emit=lambda e: emit({**e, "grant_id": grant_id}),
                record=(Path(checker.run_dir) / way_out_record()
                        if getattr(checker, "run_dir", None) else None),
                # (And the folders it was given to read, its documents or Library files.)
                places=tuple(p for p in (
                    workspace, workdir if pack else None, outputs_dir,
                    *(i for i in inputs.values() if Path(i).is_dir())) if p),
                task=inputs.get("task"),
                approval=lambda: approval or approval_settings.current()["mode"],
                pages=_page_limit(proxy_state), project=project)
            # What they write there is written on this computer, outside its jail: its jail may
            # read that folder and not change it, so no link of its own leads them elsewhere.
            kept = senders.sealed(scratch / "senders", plan.rw) \
                if sending and (not machine or _vm is not None) else ()
            asking = stack.enter_context(ask_person.serve(
                Path(getattr(checker, "run_dir", None) or scratch),
                entry_id=(pack or entry).id,
                step=str(getattr(steering, "step", "") or ""), parent=tmp,
                senders=sending, team=team,
                tools=tools.handle if tools is not None else None,
                steps=ctx.steps, on_step=live.told))
            # On a machine, its live preview (manifest sandbox.preview, its own or its pack's, or
            # this entry point's terminal):
            # the connections its jail's bridge there keeps open home through a tunnel (the
            # broker's preview_socket), joined here to each one the person's browser opens, and
            # the ports listening there, kept in its preview folder here as its bridge keeps
            # them on this computer (harness.ui.previews reads it alike).
            preview_dial = None
            # (In this Mac's Linux VM alike, its bridge there dialling home through the VM's
            # SSH session: harness.machines.vm_session.)
            if (machine or _vm is not None) and (
                    m.shows_preview(point) or (
                        pack is not None and pack.manifest.sandbox.preview)):
                import secrets as _secrets_dial

                try:
                    preview_dial = inbound.dial_socket(
                        Path(tmp) / f"preview-{_secrets_dial.token_hex(4)}.sock")
                    stack.enter_context(inbound.serve_machine_bridge(preview_dial,
                                                                     scratch / PREVIEW_DIR))
                except OSError as exc:
                    # (Its exposed port has no other way there; a preview alone is said.)
                    if exposed_at is not None:
                        exposed_at.close()
                        raise EntryRefused("{name}'s {point} cannot reach its jail on the "
                                           "machine from this computer: {error}", name=m.name,
                                           point=point.id, error=str(exc)) from exc
                    preview_dial = None
                    emit({"event": "adapter_control", "control": "preview_unavailable",
                          "reason": f"{m.name}'s live preview cannot be served on this "
                                    f"computer from the machine: {exc}"})
            agents = (_agent_jails(stack, plan.agent_jails, grant_of, tmp, emit, proxy_port,
                                   broker_path, risk if risky else None, exec_record, base,
                                   gates, meter, checked=entry.custom, leads=entry.id,
                                   own=jail_grants,
                                   step=str(getattr(steering, "step", "") or ""))
                      if plan.agent_jails else None)
            # Where it works, as its jail names it: a plan's own client that answers its requests
            # (harness.entries.rehost) tells the model this directory, not its own private one.
            # An orchestrator's agents each work in a folder of their own: theirs is the one their
            # requests say, when it is one of the run's places.
            there = _vm.there if _vm is not None else str
            for g, (at, folders) in _workdirs(plan, grant_of, (*second_grants, *tool_grants)):
                getattr(proxy_state, "set_workdir", lambda *_a: False)(
                    g, there(at) if at else "", tuple(there(p) for p in folders))
            request = {
                "op": "launch", "entry": entry.id,
                # (The person's own files in it are sent to a machine as they are, but for a key as it is.)
                "working_copy": str(workspace), "results": str(outputs_dir),
                "plan": {"argv": list(plan.argv), "env": dict(plan.env),
                         "chdir": str(plan.chdir), "ro": [str(p) for p in plan.ro],
                         "rw": [str(p) for p in plan.rw],
                         "hidden": [str(p) for p in plan.hidden],
                         "sealed": [str(p) for p in (*plan.sealed, *kept)],
                         **({"swapped": [[str(c), str(d)] for c, d in plan.swapped]}
                            if plan.swapped else {}),
                         **({"own_folders": [[str(o), str(d)] for o, d in plan.own_folders]}
                            if plan.own_folders else {}),
                         **({"kept_databases": [{**dataclasses.asdict(s), "db": str(s.db)}
                                               for s in plan.kept_databases]}
                            if plan.kept_databases else {}),
                         **({"login_shell": str(plan.login_shell)} if plan.login_shell else {}),
                         **({"exec_check_marked": True} if plan.exec_check_marked else {}),
                         # (The host agents an orchestrator runs in its own jail.)
                         **({"hosted": list(plan.hosted)} if plan.hosted else {}),
                         **({"preview_exclude": [int(p) for p in plan.preview_exclude]}
                            if plan.preview_exclude else {}),
                         **({"keys_outside": str(plan.keys_outside)} if plan.keys_outside else {}),
                         **({} if plan.system_build_tools
                            else {"no_system_build_tools": True}),
                         **({} if plan.container_daemon
                            else {"no_container_daemon": True}),
                         **({"direct": True} if plan.direct else {}),
                         **({"mac_grants": list(plan.mac_grants)} if plan.mac_grants else {})},
                # Its one way out ("" for no network at all: the broker decides which from
                # the manifest), or none even so when its agents each have their own.
                "proxy_socket": _as_tmp(relay, tmp) if relay else "",
                **({"no_way_out": True} if cut_off else {}),
                # The ports of the person's own service hosts; those on this computer's
                # loopback and its confirmed target app there (a server the person runs
                # here), each a listener on its port in the jail, carried to the way out.
                # (Port 80, which its http_hosts are reached on, already goes to the way out
                # from a transparent jail: harness.platform.linux.netjail.)
                **service_request(services, target_addr),
                # The socket its agents in jails of their own are started through.
                **({"agents_socket": _as_tmp(agents.path, tmp)} if agents else {}),
                # Its own plan sign-in in its sandbox: only on a plan reached through a gate.
                "signin": gated,
                "risk_socket": _as_tmp(risk, tmp) if risky else "",
                # A skill pack's skills the broker binds read-only.
                "pack": pack.id if pack else "",
                # The project it works on, whose own part of what the pack keeps it is given.
                "project": project,
                # Whether it has, of some of that, the one that every project's runs have (pack_kept.in_common).
                **({"kept_common": True} if kept_common else {}),
                # Its working copy (pack.workdir), where the broker binds its installed
                # packages read-only.
                **({"workdir": str(workdir)} if pack and workdir else {}),
                # Its outputs folder (one of plan.rw), where a skill pack's server stack
                # exports what its host made before the stack is torn down.
                **({"outputs": str(outputs_dir)}
                   if pack and pack.manifest.sandbox.stack is not None else {}),
                # The kernel-level exec check's record (harness.runtime.execve_guard), in
                # the run's folder when its checker has one.
                "exec_record": exec_record,
                # The plan's step it works for, which that record names.
                "step": str(getattr(steering, "step", "") or ""),
                # A machine to run it on ("" for this computer; and for the broker on a
                # session's guest, which runs it there itself).
                "machine": machine if _vm is None else "",
                # Its browser's record, downloads folder, upload folders and pages left, for
                # an entry whose browser runs in a jail of its own (the broker starts it).
                **({"browser": browser.request} if browser is not None else {}),
                **({"meter_socket": _as_tmp(meter.path, tmp)} if meter is not None else {}),
                # The socket its tool asks the person through (harness.entries.ask_person).
                "ask_socket": _as_tmp(asking.path, tmp),
                # Its tools' hard-coded model hosts, stood in for in its jail (manifest
                # intercept): the run's own authority and routes (harness.entries.intercept).
                **({"intercept_dir": _as_tmp(_intercept_dir(tmp, hosts_of, tool_tokens), tmp)}
                   if hosts_of and tool_tokens else {}),
                # Its live preview's folder (manifest sandbox.preview, its own or its pack's):
                # the bridge's socket and the ports listening in its jail (harness.ui.previews).
                # (Not for an entry point that drives Apple devices, which runs on a Mac,
                # where a preview's page could not be kept to its jail.)
                **({"preview_dir": str(scratch / PREVIEW_DIR)}
                   if (m.shows_preview(point)
                       or (pack is not None and pack.manifest.sandbox.preview))
                   and not point.apple_devices else {}),
                # The entry point it starts: the broker gives one that drives Apple devices
                # its grants from the manifest (EntryPoint.apple_devices).
                **({"entry_point": point.id} if point.apple_devices else {}),
                # A skill pack's own entry point, whose controls the broker reads
                # (EntryPoint.controls).
                **({"own_point": point.id} if point.controls else {}),
                # On a machine, the socket its preview's bridge there opens home through its
                # tunnel (inbound.serve_machine_bridge's).
                **({"preview_socket": _as_tmp(Path(preview_dial.getsockname()), tmp)}
                   if preview_dial is not None else {}),
                # The project's own log lines its signal rules name, sent as they come.
                **({"lines": request_lines} if request_lines else {}),
                **({"skills_socket": _as_tmp(skills_svc.path, tmp),
                    "skills_dir": str(Path(plan.offered_skills).parent / "calls")}
                   if skills_svc is not None else {}),
                # Its servers the person's own services call into (manifest network.inbound):
                # the bridge's folder in its jail and their ports there.
                **({"inbound_dir": str(scratch / inbound.DIR),
                    "inbound_ports": [inbound_ports[p] for _h, p, _a in inbound_at]}
                   if inbound_at else {}),
            }
            if inbound_at:
                # Listened for on this computer while it runs, each connection carried in.
                try:
                    stack.enter_context(inbound.serve(inbound_at, scratch / inbound.DIR, emit,
                                                      inbound_ports))
                except OSError as exc:
                    raise EntryRefused("{name}: {error}", name=m.name, error=str(exc)) from exc
            if exposed_at is not None:
                # Its exposed port, served while it runs through its preview's bridge (on a
                # machine, the one here that joins the bridge's connections home).
                stack.enter_context(inbound.serve_exposed(
                    exposed_at, exposed, scratch / PREVIEW_DIR, emit,
                    f"{m.name}'s {point.id}", machine=bool(machine) or _vm is not None))
            kept_later.begins(ctx, runner)
            emit({"event": "adapter_started", "entry_id": (pack or entry).id,
                  "entry_point": point.id, "commit": (pack or entry).manifest.pin,
                  "connection": connection, "model": model, "grant_id": grant_id,
                  **({"machine": machine} if machine else {}),
                  # With a second connection: each connection, its model, its grant and
                  # the agent that used it (the adapter's LaunchPlan.agents).
                  **({"connections": [
                      {"connection": c, "model": mdl, "grant_id": g,
                       "agent": str(plan.agents.get(c, ""))}
                      for c, mdl, g in ((connection, model, grant_id),
                                        *((x.connection, x.model, gid)
                                          for x, gid in zip(more, second_grants)))]}
                     if more else {}),
                  # The other models on its connection that it was set to work with too.
                  "other_models": sorted({*plan.role_models.values(), *plan.other_models}
                                         - {model.split("/", 1)[-1]}),
                  **({"host": entry.id, "host_commit": m.pin} if pack else {})})
            if (machine or _vm is not None) and workspace_of(m, point) != "none":
                # (Before it starts: what it works without may be what it was started for.)
                from harness.entries import remote

                if left := remote.not_sent(Path(workspace), [
                        scratch, outputs_dir, *plan.ro, *plan.rw, *_installations(entry, pack)]):
                    emit({"event": "adapter_control", "control": "links_not_sent", "reason": left})
            if machine:
                # Its model cache stays on this computer (harness.entries.entry_cache): on a
                # machine its run downloads its own copy, which the record says.
                from harness.entries import entry_cache

                holder = entry_cache.keeper(entry, pack)
                if holder is not None:
                    _cache_said({"phase": "machine", "what": holder.manifest.cache.what},
                                emit, grant_id)
            searching = [search_grant] if search_grant else []
            if _vm is not None:
                # Haskap's broker in the VM, its service sockets forwarded home.
                try:
                    broker_path = _vm.broker(request, tmp)
                    if pack is not None:
                        counting = pack_kept.starts(pack, getattr(_vm, "where", ""))
                except ValueError as exc:
                    raise EntryRefused("{name}: {error}", name=m.name,
                                       error=getattr(exc, "say", None) or str(exc)) from exc
            # (Of a run that opened a terminal: also one whose entry point is not marked for it,
            # as it opens another on Windows.)
            terminal_words.pin(scratch, scratch / PREVIEW_DIR, bool(machine) or _vm is not None)
            links = run_links.now(scratch)
            if not machine and _vm is None:
                # The links its program had made before it was cut off, as all of Haskap's own is written now.
                # (Not where its folders are sent away: they come back only without a link out of them.)
                run_links.give_back(scratch, outputs_dir, [
                    scratch, outputs_dir, workspace, *plan.ro, *plan.rw, *_installations(entry, pack)])
            exited = _launch_and_wait(request, broker_path,
                                      _KeepAlive(proxy_state,
                                                 [*second_grants, *tool_grants, *searching]),
                                      grant_id or next(iter(searching), ""),
                                      controls, min(point.timeout_s, int(timeout_s))
                                      if timeout_s else point.timeout_s, emit, also=agents,
                                      hold=_holder(proxy_state,
                                                   [grant_id, *second_grants, *tool_grants,
                                                    *searching],
                                                   gates),
                                      browser=browser, asking=asking,
                                      # Its public-web limit, reached, stops it; so does the
                                      # request bound Haskap counts itself.
                                      stop_when=lambda: next(
                                          (g.stopped_why for g in gates
                                           if getattr(g, "stopped_why", "")), "")
                                      or _meter_over(meter, where_limit,
                                                      plan.meter_grace_s) or live.over(),
                                      tick=live.tick)
            if _vm is not None:
                # What it wrote there, back in the run's places here before they are read.
                lost = _vm.finish()
                # Each request the run's KeyGate here put an account's key in, and each
                # presigned URL signed again in what it wrote (a saved machine's run from
                # Windows), as a machine's run records them.
                keyed = list(getattr(_vm, "key_events", list)())
                for ev in keyed:
                    emit({**ev, "grant_id": grant_id})
                # (And what was left out of what came back.)
                if left := [*(str(r["problem"]) for r in keyed if r.get("problem")), *(getattr(_vm, "told", None) or ())]:
                    exited = {**exited, "problems": [*(exited.get("problems") or ()), *left]}
                if lost and exited.get("event") != "refused":
                    exited = {**exited, "returncode": -1,
                              "output": (str(exited.get("output") or "") + "\n" + lost).strip()}
            # What its program left in its private folder is read below, and after, by name: no link of its own
            # making leads that to what it could not read itself.
            try:
                run_links.take(scratch, outputs_dir, [scratch], links)
            except OSError as exc:
                exited = {**exited, "event": "refused", "reason": f"what it left cannot be looked at: {exc}"}
            live.tick(final=True)
            if meter is not None:
                counted = meter.total()
                emit({"event": "adapter_control", "control": "requests_counted",
                      "requests": counted["requests"], "bound": counted["bound"],
                      "reason": f"{counted['requests']} of " + (
                          "any number" if counted["bound"] >= request_limit.NO_LIMIT
                          else f"at most {counted['bound']}"),
                      "grant_id": grant_id})
        # A question still waiting when it ended was withdrawn as its service closed.
        for ev in asking.drain():
            emit({**ev, "grant_id": grant_id})
        ran = True
    finally:
        # Every grant is revoked whatever happened, and each is recorded with what it
        # carried: here, as failed, when the run did not get as far as an ending.
        revoked = [(r, use) for gid, use in ((grant_id, "model"),
                                             *((g, "second_connection") for g in second_grants),
                                             *((g, "tool_route") for g in tool_grants),
                                             (search_grant, "search"))
                   if gid and (r := proxy_state.revoke_grant(gid)) is not None]
        # Its tools' keys are not left behind (pack.accounts_env, its accounts' files).
        for f in (account_env, *(account_files or {}).values()):
            if f is not None:
                _remove_keys(scratch, f)
        with contextlib.suppress(OSError):
            terminal_words.end(scratch)
        if not ran:
            if links is not None:
                # (Its program may have begun: what it left is kept, though Haskap failed.)
                try:
                    put_away([scratch, outputs_dir])
                except OSError as exc:
                    kept_words = f"{NOT_KEPT[0].upper()}{NOT_KEPT[1:]}: {exc}"
            account_slots.release(places)
            with contextlib.suppress(Exception):
                _grants_ended(revoked, (pack or entry).id, "failed", emit)
            # Prepared but never launched: its clean-up still happens.
            if ctx is not None:
                _runner_ended(runner, ctx, wait=not kept_late)
                _told_all_the_same(runner, ctx, (pack or entry).id, point.id, grant_id, emit, kept_words)
    try:
        memory = exited.get("memory") or {}
        if memory:
            emit({"event": "adapter_control", "control": "memory_used",
                  "limit_mb": int(memory.get("limit_mb") or 0),
                  "peak_mb": int(memory.get("peak_mb") or 0),
                  "exceeded": bool(memory.get("oom")), "grant_id": grant_id})
        if browser is not None:
            # What its browser downloaded, handed on into its outputs folder (checked by kind
            # when it is collected), however it ended; an approval it waited for is withdrawn.
            browser.hand_on(outputs_dir)
        began = exited.get("event") != "refused" and not exited.get("never_began")
        if began and (memory.get("oom") or exited.get("stopped")):
            # (One that ended by itself is looked at first, below.)
            try:
                put_away([outputs_dir])
            except OSError as exc:
                kept_words = f"{NOT_KEPT}: {exc}"
        if exited.get("event") == "refused":
            outcome = Outcome(status="failed", detail=str(exited.get("reason") or ""), cause="not_started")
        elif memory.get("oom") and not exited.get("stopped"):
            from harness.runtime import memory_limit

            outcome = Outcome(status="failed", detail=memory_limit.exceeded_text(
                (pack or entry).manifest.name, int(memory.get("limit_mb") or 0)), cause="memory")
        elif exited.get("stopped"):
            outcome = Outcome(status="stopped", detail=str(exited.get("why") or "stopped"), cause="stopped")
        else:
            found, problems = collect_outputs.collect(ctx)
            # (A link among its outputs is told as a problem first; its adapter then reads there by name.)
            try:
                put_away([outputs_dir])
            except OSError as exc:
                outcome = Outcome(status="failed", detail=f"what it left cannot be looked at: {exc}", cause="not_started")
            else:
                outcome = _interpreted(runner, ctx, int(exited.get("returncode", -1)), found, problems)
                if _vm is not None:
                    # What it keeps for its next run is kept there, where it ran: its adapter there says so.
                    kept_there = _vm.over(int(exited.get("returncode", -1)))
                    outcome = _as_there(outcome, kept_there)
            # What its adapter put in the run's outputs as it read them shows its last steps too.
            live.files_kept()
            tail = str(exited.get("output") or "").strip()
            if outcome.status == "failed" and tail:
                # What it last printed, so a failure says why without opening its records.
                from dataclasses import replace

                from harness.record import redaction

                outcome = replace(outcome,
                                  detail=(outcome.detail + "\n" + redaction.hiding(ends=True)(tail)[-1500:]).strip())
        if _vm is not None and kept_there is None:
            # (Stopped, or never started.)
            kept_there = _vm.over(None, began)
            outcome = _as_there(outcome, kept_there)
        if outcome.status == "failed" and _meter_over(meter, where_limit):
            # Its own program stopped its agents at the limit, with what they made kept.
            from dataclasses import replace as _replace_stopped

            outcome = _replace_stopped(outcome, status="stopped", cause="limit", detail=(
                f"{_meter_over(meter, where_limit)}\n{outcome.detail}").strip())
        # (Asked as the run had them: its grants are revoked, their calls are kept.)
        made = max(int((counted or {}).get("requests") or 0),
                   proxy_state.requests_on(model_grants)
                   if model_grants and hasattr(proxy_state, "requests_on") else 0)
        outcome = _at_limit(outcome, limit, m, made, where_limit)
        if said := [str(p) for p in exited.get("problems") or () if p]:
            # What Haskap could not do for it (on a machine: a presigned URL it wrote that
            # could not be signed again with the key here).
            from dataclasses import replace as _replace_said

            outcome = _replace_said(outcome, problems=(*outcome.problems, *said))
        if pack is not None:
            try:
                if _vm is not None:
                    kept_said += [str(s) for s in (kept_there or {}).get("kept") or ()]
                    there = kept_there or {}
                    kept_said += pack_kept.brought(
                        pack, project, kept_here, there.get("here", None if there.get("problem") else {}),
                        getattr(_vm, "where", ""), counting)
                kept_said += pack_kept.after(pack, project, getattr(checker, "run_dir", None), ours=_vm is not None)
            except (ValueError, OSError) as exc:
                kept_said.append(f"what {pack.manifest.name} keeps cannot be looked at: {exc}")
        if kept_said or outcome.told:
            # What was done with what its scripts keep, before it started, and what is still asked of it.
            from dataclasses import replace as _replace_kept

            from harness.ui import words

            told = (*outcome.told, *(words.known_saying(s) for s in dict.fromkeys(kept_said)))
            outcome = _replace_kept(outcome, told=told, detail="\n".join(
                [*([outcome.detail] if outcome.detail else []), *(words.saying_text(s, english=True) for s in told)]))
        if asking.reported:
            from dataclasses import replace as _replace_cannot

            outcome = _replace_cannot(outcome, cannot=dict(asking.reported))
    except BaseException:
        account_slots.release(places)
        with contextlib.suppress(Exception):
            _grants_ended(revoked, (pack or entry).id, "failed", emit)
        _runner_ended(runner, ctx, wait=not kept_late)
        _told_all_the_same(runner, ctx, (pack or entry).id, point.id, grant_id, emit, kept_words)
        raise
    account_slots.release(places)
    outcome = _as_there(outcome, {"problem": _runner_ended(runner, ctx, wait=not kept_late)})
    # (``signed``: what became of sign-ins to tool servers that runs of several projects had at once: tool_signins.during.)
    outcome = _also_said(outcome, *from_before, kept_words or str((kept_there or {}).get("keeps") or ""), *signed, _passed_on(runner, ctx) if _vm is None else str((kept_there or {}).get("passed_on") or ""))
    _grants_ended(revoked, (pack or entry).id, ENDED.get(outcome.status, "failed"), emit)
    # (Its words go to the steps after it, to whoever leads it, to Haskap and to reviewers: none is told a key.)
    from dataclasses import replace as _replace_words

    from harness.record import redaction

    # (An adapter may have cut them in the middle of one.)
    hide = redaction.hiding(ends=True)
    outcome = _replace_words(outcome, **{k: redaction.hidden_in(getattr(outcome, k), hide)
                                         for k in ("detail", "said", "problems", "cannot", "told")})
    emit({"event": "adapter_finished", "entry_id": (pack or entry).id, "entry_point": point.id,
          "status": outcome.status, "detail": outcome.detail,
          "outputs": [{"name": o.name, "kind": o.kind, "path": str(o.path),
                       "sha256": o.sha256} for o in outcome.outputs],
          "problems": list(outcome.problems), "grant_id": grant_id, "cause": outcome.cause,
          **({"said": outcome.said[:SAID_MAX]} if outcome.said else {})})
    return outcome


# Runs the run_entry call ``asked`` (its arguments by name) in this computer's Linux VM when
# its entry, or the skill pack's host it would run on, cannot run natively here for a reason
# the VM takes away (on a Mac harness.machines.local_vm.reason, on Windows
# harness.machines.windows_vm.reason: no Windows build, or Linux containers), or when that VM is
# set up and better than this computer (vm_session.prefers: _where_better).
# Returns: The Outcome, or None when it runs natively (or is not listed: run_entry says so).
# Errors: EntryRefused when the VM is not set up or cannot be started.
def _in_linux_vm(asked: dict) -> Outcome | None:
    from harness.machines import vm_session

    entry = registry.get(asked["entry_id"], asked.get("base"))
    if entry is None:
        return None
    if sys.platform == "darwin" and support.apple_point(entry.manifest,
                                                        asked.get("entry_point_id") or ""):
        # An entry point that drives the person's iPhone or iPad with this Mac's Xcode
        # (EntryPoint.apple_devices) runs here: the VM has neither.
        return None
    why, host = vm_session.wanted(entry.manifest), None
    if not why and on_host(entry.manifest, asked.get("entry_point_id")):
        from harness.entries import packs

        with contextlib.suppress(ValueError):
            host = packs.choose_host(entry, asked["connection"], asked["model"],
                                     asked.get("base"), "local")
            why = vm_session.wanted(host.manifest)
    if not why:
        return _where_better(asked, entry, host)
    emit = asked.get("on_event") or (lambda _e: None)
    try:
        with vm_session.open_session() as vm:
            emit({"event": "adapter_control", "control": "linux_vm",
                  "reason": f"{entry.manifest.name} {why}: it runs in {vm_session.name()}"})
            return run_entry(**{**asked, "_vm": vm})
    except vm_session.VmRefused as exc:
        raise refused_as(exc) from exc


# Runs the run_entry call ``asked`` of ``entry`` (on ``host``, a skill pack's, or None), which
# this Mac or Windows PC has a build for, in its Linux VM when that is set up and either has the
# better parts: the pin of one of them moved on since its parts for this system were made, or
# this computer's own sandbox does not hold it now (vm_session.prefers). An old part alone never
# refuses a run: one the VM cannot take (what only this computer gives: a team, a second
# connection, a runner of the caller's own), or that could not be started or installed there,
# runs here, and says that its version has not been checked on this system.
# Returns: The Outcome, or None when it runs natively.
# Errors: EntryRefused when only the VM could hold it and could not be started.
def _where_better(asked: dict, entry, host) -> Outcome | None:
    from harness.machines import local_vm, vm_session

    emit = asked.get("on_event") or (lambda _e: None)
    parts = [e for e in (entry, host) if e is not None]
    conn = asked["connection"]
    why = next((w for e in parts for w in (vm_session.prefers(e.manifest, conn),) if w), "")
    unheld = any(support.sandbox_problem(e.manifest) for e in parts)
    if why and all(local_vm.holds(e.manifest) for e in parts) and vm_session.takes(
            parts[-1].manifest, conn) and (unheld or not (
                asked.get("team") or asked.get("second") or asked.get("runner"))):
        started = False
        try:
            with vm_session.open_session() as vm:
                emit({"event": "adapter_control", "control": "linux_vm",
                      "reason": f"{why}: it runs in {vm_session.name()}"})
                if not unheld:
                    # Installed there before anything of the run is, so that it can still run here.
                    if host is not None:
                        vm.pack_installed(entry, emit)
                    vm.installed(parts[-1], emit)
                started = True
                return run_entry(**{**asked, "_vm": vm})
        except vm_session.VmRefused as exc:
            if unheld or started:
                raise refused_as(exc) from exc
            emit({"event": "adapter_control", "control": "linux_vm",
                  "reason": f"it runs on this computer after all: {exc}"})
    for e in parts:
        said = vm_session.unchecked(e.manifest)
        if said:
            emit({"event": "adapter_control", "control": "unchecked_version",
                  "reason": f"{e.manifest.name}: {said}"})
    return None


# Runs the run_entry call ``asked`` (its arguments by name) on Windows on the saved machine it
# names: a machine reached by SSH alone (harness.machines.ssh_machine) runs it the way this PC's
# Linux VM does, as the guest of a session (harness.machines.machine_guest as
# harness.machines.vm_session's backend: the entry installed there as pinned, its adapter and
# Haskap's broker there, the run itself here). Refused before anything is sent there: what
# support.refusal refuses on a machine, a machine whose steps run in Incus, and a step that
# does not fit the machine (placement.misfit, as for any step placed on one).
# Returns: The Outcome.
# Errors: EntryRefused.
def _on_saved_machine(asked: dict) -> Outcome:
    from types import SimpleNamespace

    from harness.entries import needs as entry_needs
    from harness.machines import machine_guest, placement, vm_session
    from harness.machines.registry import MachineError

    entry = registry.get(asked["entry_id"], asked.get("base"))
    if entry is None:
        raise EntryRefused("no catalog entry “{id}”", id=asked["entry_id"])
    m = entry.manifest
    why = support.refusal(m, asked["connection"], "machine", asked["entry_point_id"])
    if why:
        raise refused_as(why)
    try:
        t = placement.target(asked["machine"])
    except MachineError as exc:
        raise refused_as(exc) from exc
    if not t.ssh_only:
        raise EntryRefused("{machine} runs steps in Incus, which Haskap on Windows does not "
                           "reach: add it as a machine without Incus (reached by SSH alone) to "
                           "run entries there from this PC",
                           machine=str((t.machine or {}).get("label") or asked["machine"]))
    gpu = entry_needs.gpu_mode(m)
    if gpu == "required" and not t.gpu:
        raise refused_as(f"{m.name} needs a GPU, and that machine has none")
    misfit = placement.misfit(t, SimpleNamespace(entry_name=m.name, memory_mb=0,
                                                 need_mb=int(m.compute.memory_mb), gpu=gpu))
    if misfit:
        raise refused_as(misfit)
    emit = asked.get("on_event") or (lambda _e: None)
    guest = machine_guest.MachineGuest(t.machine)
    try:
        with vm_session.open_session(backend=guest) as session:
            emit({"event": "adapter_control", "control": "linux_vm",
                  "reason": f"{m.name} runs by Haskap's Linux side on {guest.name()}"})
            return run_entry(**{**asked, "_vm": session})
    except vm_session.VmRefused as exc:
        raise refused_as(exc) from exc


# Has session ``vm`` give the run of manifest ``m`` (with skill pack ``pack``, or None) its
# connected accounts, before anything of the run is sent there. Their keys never go: as on any
# machine (harness.entries.remote), its jail there holds a placeholder for each key whose service
# Haskap stands in for, the run's KeyGate here puts the key in each request to it, and every key
# is taken out of what is sent there (vm_session.Session.use_keys).
# Errors: EntryRefused when a key would still be sent.
def _keys_to(vm, m, pack, emit) -> None:
    if not _connected_accounts(m, pack):
        return
    from harness.entries import intercept

    owners = (pack.manifest if pack is not None else None, m)
    keys = intercept.plan(*owners, apart=pack.manifest.pack.accounts_apart if pack is not None
                          else ())
    try:
        vm.use_keys(keys, owners)
    except ValueError as exc:
        raise refused_as(exc) from exc
    for said in keys.said:
        emit(said)


# Returns: The accounts the person connected (harness.entries.accounts.connected) of manifest
#   ``m`` and of skill pack ``pack`` (or None).
def _connected_accounts(m, pack) -> list[str]:
    from harness.entries import accounts

    owners = [m, *((pack.manifest,) if pack is not None else ())]
    return [a for o in owners for a in (getattr(o, "accounts", ()) or ())
            if a in accounts.ACCOUNTS and accounts.connected(a)]


# A skill pack's optional data set larger than this is fetched only once the person says yes.
FIRST_USE_ASK_BYTES = 1 << 30


# Fetches the optional data sets skill pack ``pack`` offers its host on first use
# (install.optional_data with first_use) before its run starts, each that is not here yet and
# that this run may use: none on a machine (its sets are this computer's); none for another
# platform alone (its ``platforms``); a set for an NVIDIA
# GPU (gpu "nvidia") only when the pack takes the GPU and this computer has one. Each is
# fetched by its pinned sha256s and sizes into Haskap's data store (harness.entries.install
# .fetch_optional) and kept for later runs; the broker binds it read-only and names it to the
# host (pack.env "{optional:<name>}"). One larger than FIRST_USE_ASK_BYTES, or under terms of
# its own (``terms``), is fetched only once the person has turned it on, an answer kept once
# (harness.entries.optional_terms): in the pack's Setup, or on a run's page, where it is asked
# about at most once and never waited for (_ask_once: the run goes on without it at once, and
# a yes there is fetched by the next run). Turned off, or asked and not answered, it is never
# asked about on a run again, only offered in the Setup. A pack whose checkout is an optional set of
# its own (pack.checkout optional: godogen_assets, accepted before it is fetched) is asked for
# that set first, and the sets laid out in the checkout (its hub's and data's) are fetched only
# once it is here. Each fetched or left is an ``adapter_control`` event. With ``vm`` (a run in this
# computer's Linux VM: harness.machines.vm_session.Session), the sets are the VM's platform's and
# are fetched in it, but for one for a GPU (the VM has none) or downloaded with the person's own
# account (its key stays on this computer).
def _pack_first_use(pack, checker, emit, machine: str = "", vm=None) -> None:
    sets = getattr(getattr(pack.manifest, "install", None), "optional_data", None) or {}
    from harness.entries import install, needs, optional_terms

    if vm is not None:
        from harness.machines import local_vm

    wanted = [n for n, d in sorted(sets.items()) if d.first_use and install.for_here(
        d, local_vm.guest_platform() if vm is not None else "")]
    if not wanted or machine:
        return

    # Returns: Whether set ``name`` is where the run is.
    def ready(name: str) -> bool:
        if vm is not None:
            return name in vm.optional(pack)[0]
        return install.optional_ready(pack, name) is not None

    # Fetches set ``name`` where the run is.
    def fetch(name: str) -> None:
        if vm is None:
            install.fetch_optional(pack, name)
            return
        why = vm.optional(pack, name)[1]
        if why:
            raise install.InstallError(why)

    c = getattr(getattr(pack.manifest, "pack", None), "checkout", None)
    first = c.optional if c is not None else ""
    in_checkout = ({n for n, d in sets.items() if d.hub} | set(c.data.values())) if first \
        else set()
    gpu_given = (vm is None and needs.gpu_mode(pack.manifest) != "none"
                 and install.nvidia_here())
    run_dir = getattr(checker, "run_dir", None)
    for name in sorted(wanted, key=lambda n: n != first):
        d = sets[name]
        if (d.gpu and not gpu_given) or ready(name):
            continue
        if name in in_checkout and not ready(first):
            emit({"event": "adapter_control", "control": "optional_data", "set": name,
                  "fetched": False, "bytes": sum(f.size or 0 for f in d.files),
                  "reason": f"not fetched: it is for {first}, which is not here"})
            continue
        size = sum(f.size or 0 for f in d.files)
        if d.account and vm is not None:
            emit({"event": "adapter_control", "control": "optional_data", "set": name,
                  "fetched": False, "bytes": size,
                  "reason": f"not fetched: it is downloaded with your {d.account} account, whose "
                            "key stays on this computer and never goes to its Linux VM"})
            continue
        if d.account and not install._account_token(d.account):
            # A gated set fetched with the person's own account (its token), which is not
            # connected: left, said so, never asked about until it is.
            emit({"event": "adapter_control", "control": "optional_data", "set": name,
                  "fetched": False, "bytes": size,
                  "reason": f"not fetched: it is downloaded with your {d.account} account, "
                            f"which can be connected in {pack.manifest.name}'s Setup"})
            continue
        if optional_terms.needs_yes(d, FIRST_USE_ASK_BYTES):
            said = _earlier_answer(pack, name)
            if said != "on":
                setup = f"it can be turned on in {pack.manifest.name}'s Setup"
                if not said and run_dir:
                    _ask_once(Path(run_dir), pack, name, d, size)
                    why = ("asked about on this run's page; this run goes on without it (a yes "
                           f"there is downloaded by the next run), and {setup}")
                elif said == "off":
                    why = f"turned off; {setup}"
                else:
                    why = f"not turned on (asked about once, not answered); {setup}"
                emit({"event": "adapter_control", "control": "optional_data", "set": name,
                      "fetched": False, "bytes": size, "reason": f"not fetched: {why}"})
                continue
        try:
            fetch(name)
        except install.InstallError as exc:
            emit({"event": "adapter_control", "control": "optional_data", "set": name,
                  "fetched": False, "bytes": size, "reason": f"it could not be fetched: {exc}"})
            continue
        emit({"event": "adapter_control", "control": "optional_data", "set": name,
              "fetched": True, "bytes": size,
              "reason": f"fetched on first use, checked against its pinned sha256s: {d.why}"})


# Runs what ``entry`` needs written in its home before a run of ``point`` starts, in a run of its own of
# the entry point that alone may write there (FIRST_POINT), so that no run whose agent works ever can:
# the request its ``runner`` answers for ``inputs`` (first: "" for nothing). It works on no project and
# in folders of its own beside ``scratch``, taken away after it; ``asked`` is the rest of the run's own
# call. The run goes on when that fails: its adapter says so, or does without.
FIRST_POINT = "extras"


def _made_ready(runner, entry, point, inputs, emit, asked: dict, scratch: Path) -> None:
    import tempfile

    said = {"event": "adapter_control", "control": "environment", "environment": FIRST_POINT}
    try:
        request = runner.first(entry, point, inputs)
    except (ValueError, OSError):
        return  # (Its prepare refuses the run for the same, saying why.)
    except Exception as exc:  # noqa: BLE001 - an adapter's own fault: the run may well do without
        emit({**said, "installed": False, "reason": "what it needs before this run could not be told, so the run "
              f"starts without it: {type(exc).__name__}: {str(exc)[:1500]}"})
        return
    if not request:
        return
    what = ", ".join(request.splitlines())
    emit({**said, "reason": f"installing first, for this run and later ones: {what}"})
    folder = Path(tempfile.mkdtemp(prefix=".first-", dir=scratch.parent))
    try:
        (folder / "workspace").mkdir()
        (folder / "task.md").write_text(request + "\n", encoding="utf-8")
        got = run_entry(entry.id, FIRST_POINT, workspace=folder / "workspace",
                        outputs_dir=folder / "outputs", scratch=folder / "scratch",
                        inputs={"task": folder / "task.md"}, runner=runner,
                        # (All it was refused and did is in this run's record; that it started and ended is not:
                        # each is the step's own, once.)
                        on_event=lambda e: None if e.get("event") in ("adapter_started", "adapter_finished") else emit(e),
                        **asked)
        ok, why = got.status == "completed", got.detail
    except Exception as exc:  # noqa: BLE001 - (as above)
        ok, why = False, str(exc) or type(exc).__name__
    finally:
        file_lock.rmtree(folder, ignore_errors=True)
    emit({**said, "installed": ok, "reason": f"installed for this run and later ones: {what}" if ok
          else f"it could not be installed now ({what}): {why[-1500:]}"})


# Installs the environments of skill pack ``pack`` that wait for one of its optional data sets
# (install.environments with_data, on any computer: harness.entries.install.later_environments)
# once that set is here, on the first run after it is fetched, before its host starts; none on
# a machine. Each installed, or failed (the run goes on without it), is an ``adapter_control``
# event.
def _pack_later_environments(pack, emit, machine: str = "") -> None:
    from harness.entries import install

    names = install.later_environments(pack) if not machine else []
    root = install.installed(pack) if names else None
    for name in names if root is not None else ():
        if install.gpu_environment_ready(pack, root, name) is not None:
            continue
        try:
            got = install.later_environment(pack, root, name)
        except install.InstallError as exc:
            emit({"event": "adapter_control", "control": "environment", "environment": name,
                  "installed": False, "reason": f"it could not be installed: {exc}"})
            continue
        if got is not None:
            emit({"event": "adapter_control", "control": "environment", "environment": name,
                  "installed": True, "reason": "installed on the first run after its "
                  f"{pack.manifest.install.environments[name].with_data} was fetched"})


# Returns: The person's answer kept about ``pack``'s set ``name`` (harness.entries.optional_terms:
#   "on", "off", "asked", or "" for none): one asked about on an earlier run's page whose
#   question has an answer now takes that answer (recorded, where "run").
def _earlier_answer(pack, name: str) -> str:
    from harness.entries import ask_person, optional_terms

    said = optional_terms.answer(pack, name)
    got = optional_terms.record(pack, name) or {}
    if said == "asked" and got.get("run_dir") and got.get("question"):
        try:
            took = ask_person.take(Path(got["run_dir"]), str(got["question"]))
        except (OSError, ValueError):
            took = None
        if took is not None:
            said = "on" if took.get("choice") == 0 else "off"
            optional_terms.decide(pack, name, said, where="run", who=str(took.get("by") or ""))
    return said


# Asks the person once, on the run's page, whether to turn on ``pack``'s optional data set
# ``name`` (``d``, ``size`` bytes: what it adds, its size, its terms), and goes on at once: the
# question is recorded as asked (harness.entries.optional_terms), so no later run asks it
# again, and its answer is taken while the question is open (a thread that waits for it, up to
# an entry question's time limit) or by a later run (_earlier_answer). A yes is fetched by the
# next run that can use it; either way the Setup can change it.
def _ask_once(run_dir: Path, pack, name: str, d, size: int) -> None:
    from harness.entries import ask_person, optional_terms

    terms = f" It is under {d.terms}, which you accept by saying yes." if d.terms else ""
    q = ask_person.ask(
        run_dir, f"{pack.manifest.name} can use {d.why} Turn it on ({size / 1e9:.1f} GB, "
                 f"downloaded by its next run and kept)?{terms} This run goes on without it; "
                 f"you can change this in {pack.manifest.name}'s Setup.",
        [{"label": "Turn it on", "detail": "downloaded by the next run, checked against its "
                                           "pinned sha256"},
         {"label": "Not now", "detail": "asked again only from its Setup"}],
        other=False, entry_id=pack.id, step="setup")
    optional_terms.decide(pack, name, "asked", where="run",
                          more={"run_dir": str(run_dir), "question": q["id"]})

    def wait() -> None:
        deadline = time.monotonic() + ask_person.question_max_s()
        got = None
        while time.monotonic() < deadline:
            got = ask_person.take(run_dir, q["id"])
            if got is not None:
                break
            time.sleep(1)
        if got is not None and optional_terms.answer(pack, name) == "asked":
            optional_terms.decide(pack, name, "on" if got.get("choice") == 0 else "off",
                                  where="run", who=str(got.get("by") or ""))
        ask_person.finish(run_dir, q["id"], "answered" if got else "unanswered", got=got,
                          why="" if got else "no answer came in time")

    threading.Thread(target=wait, name=f"haskap-ask-{name}", daemon=True).start()


# Returns: The name of the run's record of connections to an entry's own hosts.
def way_out_record() -> str:
    from harness.entries import way_out

    return way_out.RECORD


# Why an entry's grants ended, by how its run ended (an expired grant says so instead).
ENDED = {"completed": "finished", "stopped": "stopped", "failed": "failed"}


# Emits an ``adapter_grant_revoked`` event for each of ``revoked`` ((what
#   ProxyState.revoke_grant said, its use) pairs) of entry ``entry_id``'s run, ended for
#   ``why`` ("finished", "stopped" or "failed"), or "expired" for a grant whose keep-alive had
#   lapsed before it was revoked.
# Runs ``runner``'s optional clean-up (Runner.ended, harness.entries.contract) for ``ctx``, once
#   the run is over however it ended. A clean-up that fails never changes how the run ended.
# Returns: What is said of one that failed, as what the run left may then not be kept; "" otherwise.
# ``wait``: for as long as it takes; else a few seconds (its ``keep`` is still at work, and may hold what it needs).
def _runner_ended(runner, ctx, wait: bool = True) -> str:
    ended, said = getattr(runner, "ended", None), ""
    if callable(ended):
        try:
            if wait:
                ended(ctx)
            else:
                _within(5, lambda: ended(ctx))
        except Exception as exc:  # noqa: BLE001 - whatever it is, the run is over and its outcome stands
            said = f"{NOT_KEPT}: {exc}"
    with contextlib.suppress(Exception):
        key_files.over(runner, ctx.scratch)
    kept_later.over(ctx.scratch)
    return said


NOT_KEPT = "what this run left for the next one may not be kept"
# How long an adapter may take to put away what its run leaves for the next one (s).
KEEP_MAX_S = 60


# Returns: [what ``do`` returned], or [] when it is not done in ``seconds``: it goes on by itself. Errors: what it raised.
def _within(seconds: float, do) -> list:
    got, wrong = [], []

    def work() -> None:
        try:
            got.append(do())
        except BaseException as exc:  # noqa: BLE001 - raised again below
            wrong.append(exc)

    at_work = threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True)
    at_work.start()
    at_work.join(seconds)
    if wrong:
        raise wrong[0]
    return got


# Returns: (what ``runner``'s optional keep says it kept of the run that is over for the next one, or why that may not be;
#   whether it is still at it).
def _kept_for_next(runner, ctx) -> tuple[str, bool]:
    keep = getattr(runner, "keep", None)
    if not callable(keep):
        return "", False
    try:
        got = _within(KEEP_MAX_S, lambda: keep(ctx))
    except Exception as exc:  # noqa: BLE001 - whatever it is, the run is over and its outcome stands
        return f"{NOT_KEPT[0].upper()}{NOT_KEPT[1:]}: {exc}", False
    if got:
        return str(got[0] or ""), False
    late = (f"Putting away what this run left for the next one took more than {KEEP_MAX_S} seconds, so Haskap does not wait "
            "for it: some of it may be missing in the next run.")
    return late, True


# Returns: What ``runner``'s optional passed_on says of the run that is over, however it ended: what it left in the places
#   its agent keeps for all the person's projects (adapters/_shared/passed_on.py); "" for nothing.
def _passed_on(runner, ctx) -> str:
    said = getattr(runner, "passed_on", None)
    try:
        return said(ctx) if said is not None else ""
    except Exception:  # noqa: BLE001 - whatever it is, the run is over and its outcome stands
        return "Haskap could not tell what this run left for your other projects."


# Returns: ``outcome`` with what the adapter in the Linux VM, or on the machine, ``there`` says more (Session.over): that what
#   its agent did is kept there, and how it is gone on with; or why it may not be kept.
def _as_there(outcome, there: dict):
    from dataclasses import replace

    if there.get("status") == outcome.status and (said := str(there.get("detail") or "")).startswith(outcome.detail):
        outcome = replace(outcome, detail=said)
    return replace(outcome, problems=(*outcome.problems, str(there["problem"]))) if there.get("problem") else outcome


# Returns: What ``runner`` makes of the run that is over (Runner.interpret). What a run wrote may have any shape: one whose
#   adapter cannot read it failed, and keeps its outputs.
def _interpreted(runner, ctx, returncode: int, outputs: tuple, problems: tuple):
    from harness.entries.contract import Outcome

    try:
        return runner.interpret(ctx, returncode, outputs, problems)
    except Exception as exc:  # noqa: BLE001 - whatever a run left, it has an outcome
        import traceback

        where = traceback.extract_tb(exc.__traceback__)[-1]
        return Outcome(status="failed", outputs=outputs, problems=problems, cause="entry", detail=(
            f"Haskap could not read what this run left of itself ({type(exc).__name__}, {Path(where.filename).name}, line "
            f"{where.lineno}). It exited with status {returncode}."))


# Records, of a run that ends with an error of Haskap's own and so has no outcome, what it left for the entry's next run
#   (``kept``) and for the person's other projects (_passed_on), when it left anything.
def _told_all_the_same(runner, ctx, entry_id: str, entry_point: str, grant_id, emit, kept: str = "") -> None:
    from harness.record import redaction

    if words := "\n".join(w for w in (kept, _passed_on(runner, ctx)) if w):
        with contextlib.suppress(Exception):
            emit({"event": "adapter_finished", "entry_id": entry_id, "entry_point": entry_point, "status": "failed",
                  "detail": redaction.hiding(ends=True)(words)[:DETAIL_MAX], "outputs": [], "problems": [], "grant_id": grant_id})


# What is kept of an outcome's detail in a run's record (harness.host.graph), and the least of it that is the run's own.
DETAIL_MAX, DETAIL_RUNS = 4000, 400


# Returns: ``outcome`` with Haskap's own ``words`` after what the run said. That is cut where both together would be more
#   than is kept: a run that says much would have them left out.
def _also_said(outcome, *words: str):
    from dataclasses import replace

    mine = "\n".join(w for w in words if w)
    if not mine:
        return outcome
    if len(mine) > DETAIL_MAX - DETAIL_RUNS:
        last = "\u2026 There is more than is told here."
        mine = mine[:DETAIL_MAX - DETAIL_RUNS - len(last)] + last
    from harness.record import redaction

    # (A key is looked for before it is cut: half of one would not be known for it.)
    room, said = DETAIL_MAX - len(mine) - 1, redaction.hiding(ends=True)(outcome.detail)
    if len(said) > room:
        said = said[:room - 1].rstrip() + "\u2026"
    return replace(outcome, detail=f"{said}\n{mine}".strip())


# Returns: For each model grant of a run (``grant_of``: each connection's; ``others``: more of
#   them), (the grant, (the folder its client works in, "" when it has no one folder; the folders
#   it or an agent ``plan`` starts may work in)). An agent in a jail of its own (plan.agent_jails)
#   works on its own connection's grant, in the one folder it may be started in, if there is one.
def _workdirs(plan, grant_of: dict, others=()) -> list[tuple[str, tuple]]:
    places = tuple(dict.fromkeys((plan.chdir, *plan.rw)))
    out = []
    for conn, g in (*grant_of.items(), *((None, g) for g in others)):
        if not g or any(g == seen for seen, _ in out):
            continue
        jails = [j for j in plan.agent_jails if j.connection == conn]
        starts = {str(d) for j in jails for d in j.workdirs}
        at = plan.chdir if not jails else (next(iter(starts)) if len(starts) == 1 else "")
        out.append((g, (at, tuple(dict.fromkeys(
            (*places, *(p for j in jails for p in (*j.workdirs, *j.rw))))))))
    return out


def _grants_ended(revoked: list[tuple[dict, str]], entry_id: str, why: str, emit) -> None:
    for r, use in revoked:
        emit({"event": "adapter_grant_revoked", "entry_id": entry_id,
              "grant_id": r["grant_id"], "grant_role": r["role"], "use": use,
              "requests": int(r["requests"]), "reason": "expired" if r["expired"] else why})


# Mints a grant for each agent of ``plan`` in a jail of its own that asks for one
#   (AgentJail.own_grant), as a run of that host entry would have it, on admitted call
#   ``call_id`` (the run's, so its budget and its limits are the run's); ``providers``: each
#   connection's provider. Returns: (the plan, each such agent's grant in the place of the run's in
#   its environment; {its command: the grant}).
# Errors: EntryRefused when an agent is not a catalog entry.
def _own_grants(plan, proxy_state, entry_id: str, call_id: str, base,
                providers: dict[str, str]) -> tuple[object, dict[str, str]]:
    from dataclasses import replace

    jails, grants = [], {}
    for spec in plan.agent_jails:
        if spec.own_grant:
            host = registry.get(spec.host, base)
            if host is None:
                raise EntryRefused("its agent {host} is not a catalog entry here", host=spec.host)
            token, grants[spec.command] = _model_grant(
                host.manifest, proxy_state, entry_id, providers[spec.connection], spec.connection,
                call_id)
            spec = replace(spec, env={**spec.env, **{k: token for k in spec.own_grant}})
        jails.append(spec)
    return replace(plan, agent_jails=tuple(jails)), grants


# Starts the launcher of an orchestrator's agents that each run in a jail of their own
# (harness.entries.agent_jails) on ``stack``: each agent's own way out, chosen by its own
# manifest for its connection as an entry of its own (the plan's allow-list route for the
# plan's own client on its sign-in, else the proxy relay its grant is admitted on), the run's
# risk socket ``risk`` and exec record bound in every jail; ``leads`` is the orchestrator, whose
# installation each may read; ``own``: the grants of those that have one of their own, by command.
# Returns: The Launcher.
# Errors: EntryRefused when an agent is not a catalog entry.
def _agent_jails(stack, specs, grant_of: dict, tmp: Path, emit, proxy_port: int,
                 broker_path: str, risk, exec_record: str, base: Path | None = None,
                 gates: list | None = None, meter=None, checked: bool = False, step: str = "",
                 leads: str = "", own: dict | None = None):
    from harness.entries import agent_jails

    launches: dict[str, dict] = {}
    for spec in specs:
        host = registry.get(spec.host, base)
        if host is None:
            raise EntryRefused("its agent {host} is not a catalog entry here", host=spec.host)
        hm = host.manifest
        gated = _through_gate(hm, spec.connection)
        relay = stack.enter_context(_way_out(
            hm, spec.connection, gated, tmp, emit,
            (own or {}).get(spec.command) or grant_of.get(spec.connection, ""), proxy_port,
            gates=gates, extra_hosts=spec.hosts, http_hosts=spec.http_hosts))
        launches[spec.command] = {"proxy_socket": _as_tmp(relay, tmp) if relay else "",
                                  "signin": gated,
                                  "risk_socket": _as_tmp(risk, tmp) if risk else "",
                                  "exec_record": exec_record, "step": step, "leads": leads,
                                  **({"exec_check": True} if checked else {}),
                                  # A plan's own client's requests are counted by its sessions;
                                  # any other's at the proxy, and not twice.
                                  **({"meter_socket": _as_tmp(meter.path, tmp)}
                                     if gated and meter is not None else {})}
    return stack.enter_context(agent_jails.serve(
        {s.command: s for s in specs}, launches, broker_path, parent=tmp, emit=emit))


# Returns: The function that holds (True) or releases (False) an entry's way out while it is
#   paused: its grants at the proxy and every gate of its jails, so no new model request
#   leaves while it is held, even one sent as its processes are being stopped.
def _holder(proxy_state, grant_ids: list[str], gates: list):
    def hold(on: bool) -> None:
        with contextlib.suppress(Exception):
            proxy_state.hold(grant_ids, on)
        for g in gates:
            (g.held.set if on else g.held.clear)()

    return hold


# Returns: Whether ``m``'s own client reaches plan ``connection`` through the plan's
#   allow-list route (the Claude plan's own client, on its own sign-in).
def _through_gate(m, connection: str) -> bool:
    return (m.models.connections.get(connection) == "native"
            and support.NATIVE_WAY.get(connection) == "gate")


# Returns: The public-web connections a run may make: the person's own number (``chosen``, 0 for
#   none), else what the manifests' networks ``nets`` say its runs need, else the usual limit
#   (the most there is for ``point_web``, an entry point through which a person browses).
def web_limit_for(chosen: int, nets, point_web: bool = False) -> int:
    needed = max((getattr(n, "web_connections", None) or 0 for n in nets), default=0)
    n = int(chosen or 0) or needed or (MAX_WEB_LIMIT if point_web else WEB_LIMIT)
    return max(0, min(n, MAX_WEB_LIMIT))


# Returns: (its tools' routes, the model hosts its tools hard-code) from manifest ``m`` (its
#   models block) and its skill pack's (its pack block).
def _tool_routes(m, pack) -> tuple[tuple, tuple]:
    models = getattr(m, "models", None)
    routes = tuple(getattr(models, "tool_routes", ()) or ())
    hosts = tuple(getattr(models, "intercept", ()) or ())
    if pack is not None and pack.manifest.pack is not None:
        routes += tuple(pack.manifest.pack.tool_routes)
        hosts += tuple(pack.manifest.pack.intercept)
    return routes, tuple(dict.fromkeys(hosts))


# Writes the keys of the accounts pack manifest ``m`` declares that the person connected
#   (harness.entries.accounts.env_for) into its tools' .env file (m.pack.accounts_env, under
#   ``plan``'s HOME, which is in the run's private ``scratch``), mode 0600 in a 0700 folder.
#   Nothing is logged.
# Returns: {variable: the private file written} for ``m``'s connected accounts whose field is a
#   file (accounts.files_for), each in the run's scratch, mode 0600, holding the field's text
#   exactly (its line ends never made Windows' own: a PEM reader such as promptfoo's matches
#   "-----BEGIN CERTIFICATE-----\n"); {} for none.
def _write_account_files(m, plan, scratch: Path) -> dict[str, Path]:
    from harness.entries import accounts

    files = accounts.files_for(m)
    if not files:
        return {}
    folder = Path(scratch).resolve() / "account-files"
    file_lock.mkdir_private(folder, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        key_files.also(scratch, "account-files/*")
    out: dict[str, Path] = {}
    for name, content in files.items():
        # (A certificate and its key, PEM, as .pem; a service account's JSON as .json.)
        pem = content.lstrip().startswith("-----BEGIN")
        target = folder / f"{name.lower()}{'.pem' if pem else '.json'}"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | file_lock.NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
        out[name] = target
    return out


# Returns: The file written, or None when no account of it is connected.
# Errors: EntryRefused when its home is not in the run's scratch, or a value is not one line.
def _write_accounts_env(m, plan, scratch: Path) -> Path | None:
    from harness.entries import accounts

    keys = accounts.env_for(m)
    if not keys:
        return None
    home = Path(dict(plan.env).get("HOME") or scratch).resolve()
    target = (home / m.pack.accounts_env).resolve()
    if Path(scratch).resolve() not in target.parents:
        raise EntryRefused("{name}'s keys would be written outside the run's own folder",
                           name=m.name)
    if any("\n" in v or "\r" in v for v in keys.values()):
        raise EntryRefused("a saved key of {name}'s accounts is not one line; connect it "
                           "again on its page", name=m.name)
    with contextlib.suppress(OSError):
        key_files.also(scratch, target.relative_to(Path(scratch).resolve()).as_posix())
    file_lock.mkdir_private(target.parent, parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | file_lock.NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("".join(f"{k}={v}\n" for k, v in sorted(keys.items())))
    return target


# Removes ``file``, the keys Haskap wrote in the run's ``scratch`` (_write_accounts_env,
#   _write_account_files), once the run has ended: that file alone, never one of the person's by the
#   same name in a folder the run put a link to in the place of the file's own.
def _remove_keys(scratch: Path, file: Path) -> None:
    root = Path(scratch).resolve()
    with contextlib.suppress(OSError):
        anchored.unlink(root, Path(file).relative_to(root).as_posix())


# Returns: ``plan`` with its tools' routes (route_env) in its environment. A route's variable
#   that the host's runner sets to something else (its own grant or address) would hide the
#   route's, so its tools would reach their provider on the host's grant, not their own: that
#   is refused, never run so (host runners keep their own grant under a name of their own:
#   adapters/codex_adapter/runner.KEY_ENV, Claude Code's ANTHROPIC_AUTH_TOKEN).
#   A route's variable the host's own client reads too (``client_env``, the host runner's
#   ``client_env``: Claude Code's ANTHROPIC_API_KEY and ANTHROPIC_BASE_URL) is given as
#   TOOL_PREFIX + its name instead, so the host never takes it for its own, and the host's
#   shell gives it to each command under its own name (adapters/_shared/injail/tool_shell.py).
# Errors: EntryRefused naming each such variable (``name`` is the entry's).
def with_routes(name: str, plan, routes, tokens: dict, client_env=()):
    from dataclasses import replace

    routed = route_env(routes, tokens)
    tools_only = {TOOL_PREFIX + k: v for k, v in routed.items() if k in client_env}
    routed = {k: v for k, v in routed.items() if k not in client_env}
    clash = sorted(k for k, v in routed.items() if k in plan.env and plan.env[k] != v)
    if clash:
        raise EntryRefused("{name} cannot run this: its host sets {names} itself, which its "
                           "tools read as their own route to their provider", name=name,
                           names=", ".join(clash))
    return replace(plan, env={**routed, **dict(plan.env), **tools_only})


# The prefix a tool route's variable has in a host's environment when the host's own client
# reads that variable too (with_routes; adapters/_shared/injail/tool_shell.py takes it off).
TOOL_PREFIX = "HASKAP_TOOL__"


# Returns: The variables each tool route is given: its base-URL variable the run's proxy in
#   the jail, its key variable the run's grant token on its provider (``tokens``); a route
#   whose provider has no grant is given nothing.
def route_env(routes, tokens: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for r in routes:
        if tokens.get(r.provider):
            out[r.base_url_env] = f"http://127.0.0.1:{broker.PROXY_PORT}"
            out[r.key_env] = tokens[r.provider]
    return out


# Returns: The run's interception folder in its private ``tmp`` for ``hosts`` (a fresh one:
#   harness.entries.intercept.prepare, its authority's key dropped once signed).
def _intercept_dir(tmp: Path, hosts, tokens: dict) -> Path:
    import secrets as _secrets

    from harness.entries import intercept

    return intercept.prepare(Path(tmp) / f"haskap-intercept-{_secrets.token_hex(6)}", hosts,
                             tokens)


# Mints the model grant of entry ``entry_id`` (manifest ``m``) for connection ``connection``
# on provider route ``provider``, on the admitted call ``call_id``: it expires unless kept
# alive, and on a plan the entry is re-hosted on, it is re-hosted.
# Returns: (token, grant id).
def _model_grant(m, proxy_state, entry_id: str, provider: str, connection: str,
                 call_id: str, images: bool = False, gemini: bool = False,
                 search: bool = False, speech: bool = False, embeddings: bool = False,
                 rehost_on: str = "") -> tuple[str, str]:
    # (``rehost_on``: a tool route's calls answered by plan ``connection``'s own client,
    # ToolRoute.plan, whatever the entry's own route on that plan is.)
    rehosted = bool(rehost_on) or m.models.connections.get(connection) == "rehost"
    # The provider's own web search only where its manifest allows it, or for its tools'
    # own grants (``search``) where its search is recorded (counted and recorded by the
    # proxy), and its own image tool only for an entry that makes images (charged by the
    # proxy, harness.runtime.images); every other provider-hosted tool is refused.
    hosted = frozenset({"web_search"}) if getattr(m.network, "hosted_search", False) \
        or search else frozenset()
    if images:
        hosted |= {"image_generation"}
    return proxy_state.mint(role=f"entry:{entry_id}", entry_id=entry_id, adapter=provider,
                            call_id=call_id, ttl=proxy_grant_ttl(), hosted_tools=hosted,
                            rehost=connection if rehosted else "", images=images,
                            gemini=gemini, speech=speech, embeddings=embeddings,
                            # Speech recognised through OpenRouter (network.transcription).
                            **({"transcription": True}
                               if getattr(m.network, "transcription", False) else {}),
                            # An entry whose own client speaks Gemini's API (Gemini CLI):
                            # its Gemini requests are its model's, on the run's provider.
                            client=("gemini" if getattr(m.models, "protocol", "") == "gemini"
                                    and not rehost_on else ""))


# A task's line asking for the hosts a manifest reaches only on request (network.on_request):
# "remote tests: on".
REMOTE_ASKED = r"^\s*remote[ _-]tests?:\s*(on|yes|true)\s*$"


# Returns: ``plan`` with the hosts manifest ``m`` and its pack's reach only on request
#   (network.on_request) among the hosts its inputs name (LaunchPlan.hosts, with their patterns,
#   way_out.INPUT_PATTERNS), and the host patterns they name (way_out.REQUEST_PATTERNS) among
#   its LaunchPlan.host_patterns, when the task in ``inputs`` asks for them (REMOTE_ASKED):
#   each manifest's "" hosts, and those of each account of it the person connected; ``plan``
#   as it is otherwise.
def _on_request(m, pack, plan, inputs):
    from dataclasses import replace as _replace_asked

    from harness.entries import way_out

    asked, named = _asked_on_request(m, pack, inputs)
    hosts = [h for h in asked if h not in (plan.hosts or ())]
    patterns = [p for h in hosts for p in way_out.INPUT_PATTERNS.get(h, ())]
    patterns = [p for p in dict.fromkeys((*patterns, *named))
                if p not in (plan.host_patterns or ())]
    if not hosts and not patterns:
        return plan
    return _replace_asked(plan, hosts=(*(plan.hosts or ()), *hosts),
                          host_patterns=(*(plan.host_patterns or ()), *patterns))


# Returns: (the hosts, the host patterns) manifest ``m`` and its pack's network.on_request give
#   the run whose task in ``inputs`` asks for them (REMOTE_ASKED): each manifest's "" ones, and
#   those of each account of it the person connected ("{VARIABLE}": the host its setting names,
#   _account_host); ((), ()) when the task does not ask.
def _asked_on_request(m, pack, inputs) -> tuple[tuple[str, ...], tuple[str, ...]]:
    owners = [o for o in (m, pack.manifest if pack is not None else None)
              if o is not None and getattr(o.network, "on_request", None)]
    task = (inputs or {}).get("task")
    if not owners or task is None:
        return (), ()
    try:
        text = Path(task).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return (), ()
    if not re.search(REMOTE_ASKED, text, re.MULTILINE | re.IGNORECASE):
        return (), ()
    from harness.entries import accounts, way_out

    hosts: list[str] = []
    patterns: list[str] = []
    for o in owners:
        env = None
        for key, given in o.network.on_request.items():
            if not key or (key in (o.accounts or ()) and accounts.connected(key)):
                for h in given:
                    if h in way_out.REQUEST_PATTERNS:
                        patterns.append(h)
                        continue
                    if h.startswith("{"):
                        # The host the account's own setting names.
                        env = accounts.env_for(o) if env is None else env
                        h = _account_host(h.strip("{}"), str(env.get(h.strip("{}")) or ""))
                    if h:
                        hosts.append(h)
    return tuple(dict.fromkeys(hosts)), tuple(dict.fromkeys(patterns))


# Returns: The https host (on 443) account setting ``var`` with value ``value`` names, for
#   network.on_request's "{VARIABLE}": for a connection string (…_CONNECTION_STRING: Azure
#   Storage's), its Blob service's (its BlobEndpoint's, else <AccountName>.blob.<EndpointSuffix>,
#   none for the local emulator's), as Azure's SDKs reach it; else the address's host (a site's
#   URL, or a bare host). "" for none.
def _account_host(var: str, value: str) -> str:
    return _REACH.account_host(var, value)


# Returns: The hosts ``plan`` (LaunchPlan.hosts) asks its way out to reach, each a plain host
#   name that is not a model provider's, at most MAX_HOSTS with its manifest's own; () for a
#   plan that names none.
# Errors: EntryRefused when it names hosts and neither manifest ``m`` nor its pack's reaches
#   hosts its run's inputs name (network.input_hosts), or one is not such a host.
def _input_hosts(m, pack, plan) -> tuple[str, ...]:
    from harness.entries.manifest import _HOST, MAX_HOSTS, MODEL_HOSTS

    hosts = tuple(dict.fromkeys(str(h).strip().lower() for h in (plan.hosts or ())))
    if not hosts:
        return ()
    nets = [m.network, *([pack.manifest.network] if pack is not None else [])]
    if not any(getattr(n, "input_hosts", False) for n in nets):
        raise EntryRefused("{name} may reach only its own hosts, not ones its run names",
                           name=m.name)
    bad = [h for h in hosts if not _HOST.match(h) or h in MODEL_HOSTS]
    if bad:
        raise EntryRefused("{name} cannot reach {hosts}: only plain host names, never a "
                           "model provider's (its model requests go through Haskap)",
                           name=m.name, hosts=", ".join(bad))
    if len(hosts) + len(m.network.hosts) > MAX_HOSTS:
        raise EntryRefused("{name} may reach at most {n} hosts", name=m.name, n=MAX_HOSTS)
    return hosts


# Returns: (the host patterns, the fixed hosts, why) its account's service reaches for the run
#   of manifest ``m`` (with skill pack ``pack``, or None) with ``plan``: the patterns its plan
#   asks for (LaunchPlan.host_patterns), and, for a pack whose MCP server has tools only an
#   account of its gives (pack.mcp by_account), that account's patterns and hosts
#   (way_out.ACCOUNT_PATTERNS, ACCOUNT_HOSTS); each only while that account is connected for
#   its manifest; and a pattern a service its run's inputs name (LaunchPlan.hosts) answers
#   from (way_out.INPUT_PATTERNS: a Google Sheet's export), given beside that host. ((), (),
#   "") for most.
# Errors: EntryRefused for a pattern its plan asks for that no account of its manifest the
#   person connected declares, nor a host its plan names answers from, nor its task asked for
#   (``requested``: the patterns network.on_request gives the run, _asked_on_request).
def _account_patterns(m, pack, plan, requested: tuple[str, ...] = ()
                      ) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    from harness.entries import way_out

    asked = tuple(dict.fromkeys(str(p).strip().lower()
                                for p in (getattr(plan, "host_patterns", ()) or ())))
    by_account = {a for s in ((pack.manifest.pack.mcp if pack is not None
                               and pack.manifest.pack is not None else {}) or {}).values()
                  for a in s.by_account if a in way_out.ACCOUNT_PATTERNS}
    if not asked and not by_account:
        return (), (), ""
    from harness.entries import accounts

    def connected(manifest) -> set[str]:
        saved = accounts.env_for(manifest)
        return {a for a in (getattr(manifest, "accounts", ()) or ())
                if (acc := accounts.ACCOUNTS.get(a)) is not None
                and all(saved.get(f.env) for f in acc.fields if f.required)}

    mine = connected(m) | (connected(pack.manifest) if pack is not None else set())
    given = {str(h).strip().lower() for h in (getattr(plan, "hosts", ()) or ())}
    tables = {"patterns": way_out.ACCOUNT_PATTERNS, "hosts": way_out.ACCOUNT_HOSTS,
              "inputs": way_out.INPUT_PATTERNS}
    patterns, hosts, why = _REACH.account_patterns(
        asked, given, requested, by_account, {a: accounts.ACCOUNTS[a].name for a in mine}, tables)
    if patterns is None:
        raise EntryRefused("{name} may reach hosts named as {pattern} only on the account "
                           "whose service makes them, which is not connected",
                           name=m.name, pattern=why)
    return tuple(patterns), tuple(hosts), why


# Returns: The provider route a plan connection's re-hosted requests are answered on
#   (harness.entries.rehost.PLANS: "claude-code" for the Claude plan).
def _plan_route(connection: str) -> str:
    from harness.entries import rehost

    return rehost.PLANS[connection][0]


# Returns: Whether the person's Antigravity sign-in can answer a tool's calls now: signed in, allowed
#   and with its pinned CLI here (harness.providers.accounts).
def _antigravity_ready() -> bool:
    from harness.providers import accounts

    route = accounts.routes().get("antigravity")
    return route is not None and route.usable


# Mints the search grant of entry ``entry_id`` (manifest ``m``) for its run on provider route
# ``provider`` (harness.entries.search_service.mint: the search connection chosen now; with
# ``fetch_only``, a grant for pages alone, which needs none).
# Returns: (token, grant id, "") or ("", "", why no search connection can be used).
def _search_grant(m, proxy_state, entry_id: str, provider: str, call_id: str,
                  fetch_only: bool = False) -> tuple[str, str, str]:
    from harness.entries import search_service

    return search_service.mint(proxy_state, entry_id, provider, call_id, proxy_grant_ttl(),
                               fetch_only=fetch_only)


# Returns: Whether search grant ``gid``'s searches are billed to one of the person's API keys.
def _search_bills(proxy_state, gid: str) -> bool:
    b = (getattr(proxy_state, "search_backends", None) or {}).get(gid)
    return getattr(getattr(b, "route", None), "billing", "") == "api"


# Returns: The connection kind of ``second`` ((provider route, model), or None for none),
#   when entry ``m`` may hold it beside ``provider`` (connection kind ``connection``) on
#   ``compute``; "" for none.
# Errors: EntryRefused when ``m`` (or its entry point ``entry_point``, or on ``compute``)
#   takes one connection (harness.entries.support.second_refusal, as its manifest declares),
#   when it is the same provider route as the run's own, or when the support matrix refuses
#   it.
def _second_refusal(m, provider: str, connection: str, second, compute: str,
                    entry_point: str = "") -> str:
    if not second:
        return ""
    route, model = second
    if not route or not model:
        raise EntryRefused("a second connection names its route and model")
    why = support.second_refusal(m, entry_point, compute)
    if why:
        raise refused_as(why)
    if route == provider:
        raise EntryRefused("its second connection ({route}) is the run's own connection",
                           route=route)
    kind = support.connection_of(route)
    if _through_gate(m, kind) and _through_gate(m, connection):
        raise EntryRefused("both connections would use one plan's own sign-in")
    try:
        why = support.refusal(m, kind, compute)
    except ValueError as exc:
        raise refused_as(exc) from exc
    if why:
        raise EntryRefused("its second connection: {why}",
                           why=getattr(why, "say", None) or str(why))
    return kind


# The grant keep-alive the wait loop calls: extends the grant it names and every other
# grant of the same run (its second connection's and its search grant).
class _KeepAlive:

    def __init__(self, state, grants: list[str]) -> None:
        self.state, self.grants = state, grants

    # Extends ``grant_id`` and each other grant by ``ttl`` seconds.
    def extend(self, grant_id: str, ttl: float) -> bool:
        ok = self.state.extend(grant_id, ttl)
        for gid in self.grants:
            if gid != grant_id:
                self.state.extend(gid, ttl)
        return ok


# The one way out of an entry's jail (its socket made under ``tmp``, bound in by the
# broker behind the in-jail forwarder), chosen by the same rule for every entry:
# * on a plan its own client reaches through a gate (``gated``): an allow-list gate to the
#   plan's hosts, admitting a connection only while the plan's connection is on, plus the
#   entry's own network.hosts (harness.entries.way_out), and with ``relay_too`` (a second
#   connection through the proxy) Haskap's model proxy on the same socket;
# * with network.hosts: Haskap's model proxy and an allow-list of exactly those hosts on
#   port 443, through one socket (harness.entries.way_out.HostsGate);
# * with network.target: app (``target``): the same gate, plus exactly the person's
#   confirmed target address on its port (private/local addresses allowed);
# * otherwise: the model proxy relay alone (harness.runtime.proxy_socket).
# An entry that calls no model (``proxy_port`` None) has no proxy: with network.hosts or a
# target its way out is the allow-list alone; without, it has none (it yields None, and the
# broker starts its jail with no network).
# Every target a gate refused is emitted as an ``adapter_control`` event ("gate_refused")
# at the end. Each gate made is added to ``gates`` (held while its entry is paused).
# Returns: A context manager yielding the socket's path.
def _way_out(m, connection: str, gated: bool, tmp: Path, emit, grant_id: str,
             proxy_port: int | None, relay_too: bool = False, gates: list | None = None,
             record: Path | None = None, web_limit: int | None = None,
             extra_hosts: tuple[str, ...] = (), target: tuple[str, int] | None = None,
             services: dict[str, tuple[int, ...]] | None = None,
             http_hosts: tuple[str, ...] = (), host_patterns: tuple[str, ...] = ()):
    hosts = (*m.network.hosts, *extra_hosts)
    # Public web pages too (network.web: public), within ``web_limit`` connections.
    web = ({"web": True, "web_limit": WEB_LIMIT if web_limit is None else web_limit}
           if web_limit is not None or getattr(m.network, "web", "none") == "public" else {})
    # Its WHOIS look-ups (network.whois): port 43 to WHOIS servers' addresses.
    if getattr(m.network, "whois", False):
        web = {**web, "whois": True}
    # Its mail checks (network.mail): MX look-ups, and port 25 to the mail servers they name.
    if getattr(m.network, "mail", False):
        web = {**web, "mail": True}
    # The person's own service hosts its accounts name (network.account_ports).
    if services:
        web = {**web, "services": services}
    # Hosts its run's inputs name by an http:// URL (LaunchPlan.http_hosts): port 80 too.
    if http_hosts:
        web = {**web, "http_hosts": tuple(http_hosts)}
    # Hosts its account's service makes as it runs, by pattern (LaunchPlan.host_patterns).
    if host_patterns:
        web = {**web, "host_patterns": tuple(host_patterns)}
    if proxy_port is None and not hosts and not web and target is None:
        return contextlib.nullcontext(None)
    if not gated and not hosts and not web and target is None:
        return proxy_socket.serve(proxy_port, parent=tmp)
    from harness.entries import way_out
    from harness.subscription import zai_gate

    if getattr(m, "custom", False):
        # A custom entry's hosts, wherever they are but this computer itself, whose servers its
        # manifest names by their ports (network.local_ports).
        from harness.custom_entries import confined

        web = {**web, "resolve": confined.address_of}
    if not gated:
        hg = way_out.HostsGate(hosts, relay_port=proxy_port, parent=tmp, record=record,
                               entry_id=m.id, target=target, **web)
        if gates is not None:
            gates.append(hg)
        return _watched(hg, emit, grant_id)
    admit = _plan_switch(connection)
    plan_hosts = tuple(support.NATIVE_HOSTS[connection])
    # A second connection that goes through the proxy (``relay_too``): the same socket
    # relays its requests to the model proxy as well, on its own grant.
    relay = proxy_port if relay_too else None
    gate = (way_out.HostsGate(hosts, plan_hosts=plan_hosts, admit=admit, parent=tmp,
                              record=record, entry_id=m.id, target=target, **web,
                              **({"relay_port": relay} if relay else {}))
            if hosts or relay or web or target
            else zai_gate.Gate(plan_hosts, admit=admit, parent=tmp))
    if gates is not None:
        gates.append(gate)
    return _watched(gate, emit, grant_id)


# Returns: Whether plan ``connection``'s provider route is on now (its switch), as a
#   function a gate calls per connection; a switch that cannot be read admits nothing.
def _plan_switch(connection: str):
    from harness.runtime import dispatch_gate

    route = support.NATIVE_ROUTE[connection]

    def admit() -> bool:
        try:
            return dispatch_gate.decide(route, purpose=dispatch_gate.MODEL, mode="runtime").ok
        except Exception:  # noqa: BLE001 - a switch that cannot be read admits nothing
            return False

    return admit


# Yields: The socket path of ``gate`` (a zai_gate.Gate), closed at the end, when every
#   target it refused is emitted as an ``adapter_control`` "gate_refused" event.
@contextlib.contextmanager
def _watched(gate, emit, grant_id: str):
    try:
        yield gate.path
    finally:
        gate.close()
        for seen in gate.seen:
            if not seen.get("allowed"):
                emit({"event": "adapter_control", "control": "gate_refused",
                      "reason": f"{seen.get('target')}: {seen.get('why')}",
                      "grant_id": grant_id})
        # Its connections to the hosts of its own, counted per host (hosts.jsonl has each).
        reached, reached_words = _REACH.reached(gate.seen, getattr(gate, "entry_hosts", frozenset()))
        # Its public-web connections (network.web: public), counted per host, and the run's
        # web limit when it stopped the run.
        pages, pages_words = _REACH.reached(list(getattr(gate, "web_seen", ())))
        if pages:
            emit({"event": "adapter_control", "control": "web_reached", "hosts": pages,
                  "connections": sum(pages.values()),
                  "reason": pages_words,
                  "grant_id": grant_id})
        if getattr(gate, "stopped_why", ""):
            emit({"event": "adapter_control", "control": "web_limit",
                  "reason": gate.stopped_why, "limit": gate.web_limit, "grant_id": grant_id})
        if reached:
            emit({"event": "adapter_control", "control": "hosts_reached",
                  "hosts": reached, "reason": reached_words,
                  "grant_id": grant_id})


# Returns: ``path`` (made under ``tmp``) as the run names it, /tmp/<relative>, for the
#   broker to find in the run's private /tmp.
def _as_tmp(path: Path, tmp: Path) -> str:
    return "/tmp/" + Path(path).relative_to(tmp).as_posix()


# What a run does for an entry's browser (manifest sandbox.needs "browser",
# harness.runtime.browser_relay, started by the broker): the launch's ``request`` part (its
# record in the run's folder, a downloads folder of its own outside the entry's binds, the
# folders a page may be given files from, the pages the run may still visit); each approval
# it asks for, put to the person (harness.entries.browser_approval) while the entry is
# stopped; and its downloads handed on as outputs when it ends.
class _BrowserRun:

    def __init__(self, request: dict, folder: Path, emit, entry_id: str) -> None:
        self.request, self.folder, self.emit, self.entry_id = request, folder, emit, entry_id
        self.queue: list[dict] = []
        self.waiting: dict | None = None

    # Takes one event of the broker's: an approval asked (queued, asked one at a time) or the
    # page-visit limit reached (recorded; the broker stops the entry).
    def event(self, ev: dict, grant_id: str) -> None:
        if ev.get("event") == "browser_approval":
            self.queue.append(ev)
        elif ev.get("event") == "browser_limit":
            self.emit({"event": "adapter_control", "control": "browser_limit",
                       "reason": str(ev.get("why") or ""), "grant_id": grant_id})

    # Returns: The answer to send the broker once the person gave one ({"op":
    #   "browser_answer", ...}), else None; asks the next approval queued when none waits.
    def tick(self, grant_id: str) -> dict | None:
        from harness.entries import browser_approval

        if self.waiting is None and self.queue:
            self.waiting = browser_approval.ask(self.folder, self.queue.pop(0), self.entry_id)
            self.emit({"event": "adapter_control", "control": "browser_approval",
                       "id": self.waiting["id"], "action": self.waiting["action"],
                       "url": self.waiting["url"], "what": self.waiting["what"],
                       "reason": browser_approval.question(self.waiting),
                       "grant_id": grant_id})
        if self.waiting is None:
            return None
        got = browser_approval.take(self.folder, self.waiting["id"])
        if got is None:
            return None
        approved = got["decision"] == "approve"
        self.emit({"event": "adapter_control", "control": "browser_answer",
                   "id": self.waiting["id"], "action": self.waiting["action"],
                   "url": self.waiting["url"], "decision": got["decision"],
                   "by": got.get("by", "owner"), "grant_id": grant_id})
        self.waiting = None
        return {"op": "browser_answer", "id": got["id"], "approved": approved,
                "by": str(got.get("by") or "owner")}

    # Whether the entry must be held: an approval waits for the person.
    def holding(self) -> bool:
        return self.waiting is not None or bool(self.queue)

    # Moves what its browser downloaded (each finished file, by the name the site gave it,
    # never over another) into ``outputs_dir``/downloads, and forgets what is left.
    def hand_on(self, outputs_dir: Path) -> None:
        from harness.entries import browser_approval
        from harness.runtime import anchored, browser_relay

        browser_approval.clear(self.folder)
        src = Path(self.request["downloads"])
        names = {str(r.get("guid")): str(r.get("name") or "")
                 for r in browser_relay.rows(Path(self.request["record"]))
                 if r.get("kind") == "download" and r.get("status") == "completed"}
        for guid, name in names.items():
            f = src / guid
            if not f.is_file() or f.is_symlink():
                continue
            base = Path(name).name.strip()
            base = base if base.strip(".") else guid
            base = "".join(c if c.isalnum() or c in "._- ()" else "_" for c in base)[:150]
            # (The entry could write its outputs folder: a link it left there is not followed.)
            target = anchored.move_in(f, outputs_dir, f"downloads/{base}")
            # Where it is now, so the run's safety check still knows it was downloaded.
            browser_relay.Record(Path(self.request["record"]), entry_id=self.entry_id).add(
                {"kind": "download", "status": "handed_on", "guid": guid, "path": str(target)})
        file_lock.rmtree(src, ignore_errors=True)


# Returns: The run's page-visit limit (``proxy_state.page_limit``, set by the run, else
#   browser_relay.PAGE_LIMIT).
def _page_limit(proxy_state) -> int:
    from harness.runtime import browser_relay

    limit = getattr(proxy_state, "page_limit", None)
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        limit = browser_relay.PAGE_LIMIT
    return min(limit, browser_relay.MAX_PAGE_LIMIT)


# Returns: The _BrowserRun of an entry run whose manifest (or its pack's) needs a browser, or
#   None: its record is the run's browser.jsonl (beside its other records, else in the
#   scratch), its downloads go to a folder of its own beside it, and it may visit the pages
#   the run's page-visit limit has left (``proxy_state.page_limit``, set by the run, else
#   browser_relay.PAGE_LIMIT, less the pages this run's record already counts).
def _browser_of(m, pack, checker, scratch: Path, plan, proxy_state, emit, entry_id: str,
                workspace: Path | None = None):
    import uuid

    from harness.runtime import browser_relay

    needs = tuple(m.sandbox.needs) + (tuple(pack.manifest.sandbox.needs) if pack else ())
    if "browser" not in needs:
        return None
    import dataclasses

    if pack is not None and "browser" not in m.sandbox.needs and dataclasses.is_dataclass(plan):
        # A skill pack's browser, given to its host's run (whose plan names neither): the
        # working copy is the folder a page may be given files from, and a pack that keeps a
        # home keeps its browser's profile there (its sign-ins: browser-profiles/sign-in),
        # given to the browser's own jail only (broker.browser_for checks it is the pack's).
        if not getattr(plan, "browser_uploads", ()) and workspace is not None:
            plan = dataclasses.replace(plan, browser_uploads=(Path(workspace),))
        if getattr(pack.manifest.sandbox, "home", False) and \
                not getattr(plan, "browser_profile", None):
            from harness.entries import homes

            plan = dataclasses.replace(
                plan, browser_profile=homes.home(pack.id) / "browser-profiles" / "sign-in")
    folder = Path(getattr(checker, "run_dir", None) or scratch)
    left = max(0, _page_limit(proxy_state) - browser_relay.pages_visited(folder))
    downloads = folder / "browser-downloads" / uuid.uuid4().hex[:12]
    downloads.mkdir(parents=True, exist_ok=True)
    request = {"record": str(folder / browser_relay.RECORD), "downloads": str(downloads),
               "uploads": [str(p) for p in getattr(plan, "browser_uploads", ()) or ()],
               "max_pages": left,
               **({"profile": str(plan.browser_profile)}
                  if getattr(plan, "browser_profile", None) else {})}
    return _BrowserRun(request, folder, emit, entry_id)


# Returns: Why the entry must stop because its agents passed the request bound Haskap counts
#   itself (harness.entries.meter_service), or "".
#   ``where`` is where the person changes it, in words.
#   ``grace_s`` is how long its own program has to end its agents itself first.
def _meter_over(meter, where: str = "", grace_s: float = 0) -> str:
    if meter is None:
        return ""
    if meter.also is not None:
        meter.total()
    if not meter.over.is_set() or time.monotonic() - meter.over_at < grace_s:
        return ""
    return (f"stopped: its agents made more than the {meter.bound} model requests this run "
            "allows (counted by Haskap)" + (f". {where}" if where else ""))


# Returns: ``outcome`` of a run that did not complete after making as many model requests as
#   it may, saying so and where the person changes it (an entry's own client ends at its limit
#   in words of its own, or none): ``limit`` its request_limit.Limit, ``manifest`` the entry's,
#   ``made`` the requests Haskap counted.
def _at_limit(outcome: Outcome, limit, manifest, made: int, where: str) -> Outcome:
    from dataclasses import replace

    n = limit.number
    if limit.value == request_limit.RECOMMENDED and manifest.limits is not None \
            and manifest.limits.per == "run":
        n = manifest.limits.requests
    if n is None or made < n or outcome.status == "completed" or where in outcome.detail:
        return outcome
    words = "recommended limit" if limit.value == request_limit.RECOMMENDED else "limit"
    return replace(outcome, detail=(f"It made {made} model requests, its {words}. {where}\n"
                                    f"{outcome.detail}").strip())


# Returns: The steps ``entry``'s run (or its ``pack``'s) has its host agent say it begins, as its
#   manifest's signal rules have them (``told``); () when its host is not offered the tool for it.
def _told_steps(entry, pack, point) -> tuple[str, ...]:
    from adapters._shared import ask_tool
    from harness.entries import signals

    return tuple(signals.told((pack or entry).manifest, point.id)) if entry.id in ask_tool.HOSTS else ()


# Returns: What the host agent is told of saying so (adapters/_shared/ask_tool.py steps_text), or "".
def _steps_brief(entry, pack, point) -> str:
    from adapters._shared import ask_tool
    from harness.entries import signals

    if not _told_steps(entry, pack, point):
        return ""
    return "\n" + ask_tool.steps_text(signals.told((pack or entry).manifest, point.id))


# What a running entry's run sees of it as it works, for its live signals and its step's
# modifiers (harness.entries.signals, harness.host.modifiers): each tick, the notes its step's
# mailbox gave (adapter_steering), the files it wrote or changed (adapter_signal file, every
# FILES_EVERY seconds), the log lines of its project its signal rules name (adapter_signal
# log); with ``stops``, its own steps followed as the live graph follows them, and when it has
# finished one of them its step is held (steering.hold, which the host's watch turns into a
# pause) and an adapter_control step_boundary emitted; and whether its spending cap is reached
# (``over``: why it must stop).
class _Live:

    FILES_EVERY = 2.0

    def __init__(self, m, point, mailbox, emit, grant_id: str, proxy_state, grants: list,
                 checker, workspace, outputs_dir: Path, stops: tuple[str, ...],
                 watch_files: bool, exec_record: str = "") -> None:
        from harness.entries import signals

        self.m, self.mailbox, self.emit, self.grant_id = m, mailbox, emit, grant_id
        self.state, self.grants, self.checker = proxy_state, set(grants), checker
        self.second = set(grants[1:])
        sig = getattr(m, "signals", None)
        rules = sig.for_point(point.id) if sig is not None else ()
        self.patterns = [r.log for r in rules if r.log]
        self._log = [__import__("re").compile(p) for p in self.patterns]
        # Whose each model request is, by its instructions, for the proxy to note on it.
        self.asks = [(r.step, re.compile(r.asks)) for r in rules if r.asks]
        # The steps its host agent said it begins, until the next tick records them.
        self._said: collections.deque[str] = collections.deque()
        self.stops = set(stops)
        self.map = (signals.StepMap(m.graph.flow(point.id), rules)
                    if self.stops and m.graph is not None else None)
        self.watch = None
        if watch_files:
            roots = {"outputs": outputs_dir, **({"workspace": workspace} if workspace else {})}
            try:
                self.watch = signals.FileWatch(roots)
            except OSError:
                self.watch = None
        self._next_files = time.monotonic() + self.FILES_EVERY
        self._calls = 0
        self._risks = 0
        # The programs it starts from now on, as its jail's guard records them.
        self._programs = (signals.ProgramWatch(exec_record, getattr(mailbox, "step", "") or "")
                          if exec_record and self.map is not None else None)
        self._capped = ""

    def _signal(self, **e) -> None:
        self.emit({"event": "adapter_signal", "grant_id": self.grant_id, **e})

    # Its host agent says it begins its own step ``step`` (called on the ask service's thread).
    def told(self, step: str) -> None:
        self._said.append(step)

    def _step(self, ev: dict) -> None:
        if self.map is None:
            return
        self.map.take(ev)
        for before in [s for s in self.map.order if s in self.stops
                       and self.map.states[s] == "completed"]:
            from harness.entries import steering

            self.stops.discard(before)
            why = f"it finished its own step {before}; it waits for you to let it go on"
            with contextlib.suppress(OSError, ValueError):
                steering.hold(self.mailbox.run_dir, self.mailbox.step, True, by="haskap",
                              why=why)
            self.emit({"event": "adapter_control", "control": "step_boundary",
                       "reason": f"{before}: {why}", "grant_id": self.grant_id})

    def tick(self, lines=(), final: bool = False) -> None:
        from harness.entries import signals

        if self.mailbox is not None:
            for d in self.mailbox.drain():
                self.emit({"event": "adapter_steering", "note_id": d["id"], "text": d["text"],
                           "by": d["by"], "posted": d.get("posted", ""), "via": d["via"],
                           "request_id": d.get("request_id", ""),
                           "grant": d.get("grant_id", ""), "point": d.get("point", ""),
                           "grant_id": self.grant_id})
        while self._said:
            step = self._said.popleft()
            self._signal(signal="step", step=step)
            self._step({"kind": "told", "step": step})
        for a in lines:
            text = str(a.get("text") or "")[:300]
            if any(p.search(text) for p in self._log):
                self._signal(signal="log", text=text)
                self._step({"kind": "tool", "log": True, "text": text})
        if self.map is not None:
            calls = list(getattr(self.state, "calls", ()))
            for c in calls[self._calls:]:
                if c.grant_id in self.grants:
                    self._step({"kind": "model", "second": c.grant_id in self.second,
                                "asked": list(getattr(c, "own_steps", ()))})
            self._calls = len(calls)
            rows = list(getattr(self.checker, "records", ()) or ())
            did = []
            for r in rows[self._risks:]:
                cmd = str((r.get("action") or {}).get("command") or "")
                did.append((r.get("ts"), {"kind": "command", "command": cmd,
                                          "tool": (cmd.split() or [""])[0].rsplit("/", 1)[-1]}))
            self._risks = len(rows)
            if self._programs is not None:
                did += self._programs.scan()
            # The commands checked and the programs started, in the order they happened.
            for _, ev in sorted(did, key=lambda x: signals.moment(x[0])):
                self._step(ev)
        now = time.monotonic()
        if self.watch is not None and (final or now >= self._next_files):
            self._next_files = now + self.FILES_EVERY
            for ch in self.watch.scan():
                self._signal(signal="file", **ch)
                self._step({"kind": "file", **ch})

    # Records the files made or changed since the last look, once it has ended (nothing is held then).
    def files_kept(self) -> None:
        for ch in self.watch.scan() if self.watch is not None else ():
            self._signal(signal="file", **ch)

    # Returns: Why it must stop now (its step's spending cap reached), or "".
    def over(self) -> str:
        if self._capped:
            return self._capped
        for g in self.grants:
            why = self.state.cap_refusal(g) if hasattr(self.state, "cap_refusal") else ""
            if why:
                self._capped = "stopped: " + why.replace("; not sent", "")
                self.emit({"event": "adapter_control", "control": "spending_cap",
                           "reason": self._capped, "grant_id": self.grant_id})
                return self._capped
        return ""


# Emits what the broker said of an entry's model cache (``report``: harness.entries.entry_cache
# Session.begin or finish, or why it is not used), in words, as an ``adapter_control``
# "model_cache" event; nothing for none.
def _cache_said(report, emit, grant_id: str) -> None:
    if not isinstance(report, dict) or not report.get("phase"):
        return
    from harness.entries import entry_cache

    emit({"event": "adapter_control", "control": "model_cache",
          "reason": entry_cache.words(report), "grant_id": grant_id})


# Waits while the broker does (its event ``first``), connected by ``s`` and ``f``: the run's grant stays good, and the person
#   may stop it. Returns: What the broker says next.
def _while_it_waits(first: dict, s, f, proxy_state, grant_id: str, controls: Controls, emit) -> dict:
    over = threading.Event()

    def look() -> None:
        beat = 0.0
        while not over.wait(0.2):
            if grant_id and time.monotonic() - beat >= HEARTBEAT:
                proxy_state.extend(grant_id, proxy_grant_ttl())
                beat = time.monotonic()
            if controls.stop.is_set():
                with contextlib.suppress(OSError):
                    s.sendall(json.dumps({"op": "stop"}).encode() + b"\n")
                return

    looking = threading.Thread(target=look, daemon=True)
    looking.start()
    try:
        while first.get("event") == "waits":
            _cache_said(first.get("cache"), emit, grant_id)
            first = json.loads(f.readline() or b"{}")
    finally:
        over.set()
        looking.join()
    return first


# While a run is launched and waited for over ``s``: should Haskap itself fail meanwhile, the program is stopped and its end
#   waited for, as what it leaves is put away next and it would still be writing it.
# Yields: (what the broker says there, a list for the event that is set once another thread has read all of that).
@contextlib.contextmanager
def _to_its_end(s):
    f, read = s.makefile("rb"), []
    try:
        yield f, read
    except BaseException:
        with contextlib.suppress(OSError, ValueError):
            s.sendall(json.dumps({"op": "stop"}).encode() + b"\n")
            if read:
                read[0].wait()
            else:
                for line in served.lines(f):
                    if json.loads(line).get("event") in ("exited", "refused"):
                        break
        raise


def _launch_and_wait(request: dict, broker_path: str, proxy_state, grant_id: str,
                     controls: Controls, timeout_s: int, emit, also=None,
                     hold=None, browser: _BrowserRun | None = None,
                     stop_when=None, tick=None, asking=None) -> dict:
    with winsock_unix.unix_connect(broker_path) as s, _to_its_end(s) as (f, being_read):
        s.sendall(json.dumps(request).encode() + b"\n")
        first = json.loads(f.readline() or b"{}")
        if first.get("event") == "waits":
            first = _while_it_waits(first, s, f, proxy_state, grant_id, controls, emit)
        if first.get("stopped"):
            emit({"event": "adapter_control", "control": "stop", "reason": first["reason"], "grant_id": grant_id})
            return {"event": "exited", "returncode": -1, "stopped": True, "why": first["reason"], "never_began": True}
        if first.get("event") != "started":
            return first if first.get("event") == "refused" else {
                "event": "refused", "reason": "the entry broker did not start it"}
        prot = first.get("protections")
        if isinstance(prot, dict):
            # Which protections kept the grant token from its commands, recorded with the run
            # (on a machine, its own: harness.entries.remote_agent).
            abi = int(prot.get("landlock") or 0)
            where = "the machine's" if first.get("machine") else "this computer's"
            start = ("start environment by descriptor"
                     if prot.get("start_env") == "descriptor"
                     else "start environment inherited: the agent's environment is in its "
                          "jail's start environment")
            if prot.get("jail") == "seatbelt":
                # Its jail is one macOS Seatbelt policy (macOS applies no second policy inside
                # one), so each command it starts is confined by that policy rather than by a
                # Landlock domain of its own; nothing records its execs there.
                how = ("every command inside its own macOS Seatbelt policy, which no command "
                       "can widen; macOS has no per-command Landlock domain and no record of "
                       "its execs")
            elif abi:
                how = f"each command in a Landlock domain of its own (ABI {abi})"
            else:
                how = (f"{where} kernel cannot confine commands with Landlock: a command "
                       "could read the agent's start environment")
            emit({"event": "adapter_control", "control": "grant_isolation",
                  "reason": (start + "; " + how
                             + ("; on the machine" if first.get("machine") else "")),
                  **({"machine": True} if first.get("machine") else {}),
                  "grant_id": grant_id})
        for ev in [*(first.get("stack_events") or []), *(first.get("key_events") or [])]:
            # Its skill pack's server stack: each step up, and the stack's memory limit. On a
            # machine, what its jail there holds of each account (harness.entries.intercept).
            if isinstance(ev, dict):
                emit({**ev, "grant_id": grant_id})
        if first.get("memory"):
            # A container entry's memory limit, recorded with the run.
            emit({"event": "adapter_control", "control": "memory_limit",
                  "limit_mb": int(first["memory"].get("limit_mb") or 0),
                  **({"tasks_max": int(first["memory"]["tasks_max"])}
                     if first["memory"].get("tasks_max") else {}),
                  "unit": str(first["memory"].get("unit") or ""), "grant_id": grant_id})
        # Its model cache, checked before it started (harness.entries.entry_cache).
        _cache_said(first.get("cache"), emit, grant_id)
        answers: list[dict] = []
        done = threading.Event()

        def read() -> None:
            for line in served.lines(f):
                try:
                    answers.append(json.loads(line))
                except ValueError:
                    continue
                if answers[-1].get("event") == "exited":
                    break
            done.set()

        threading.Thread(target=read, daemon=True).start()
        being_read.append(done)
        taken = 0
        deadline = time.monotonic() + timeout_s
        beat = time.monotonic()
        pause_max = pause_max_s()
        paused = False
        paused_at = 0.0
        # Since when it has been held by the person's pause or its browser's approval (the
        # holds pause_max limits); a question it asked has its own limit (ask_person).
        limited_since: float | None = None
        # Whether it shows the person a page of its own, which works on while a question waits.
        shows = bool(request.get("preview_dir"))
        looked = time.monotonic()
        why = ""
        stop_sent = False
        lines_seen = 0
        while not done.wait(0.2):
            now = time.monotonic()
            if tick is not None:
                # What it did meanwhile (its notes given, its files, its log lines), and a hold
                # at one of its own steps' boundaries.
                upto = len(answers)
                got = [a for a in answers[lines_seen:upto] if a.get("event") == "line"]
                lines_seen = upto
                tick(lines=got)
            if grant_id and now - beat >= HEARTBEAT:
                proxy_state.extend(grant_id, proxy_grant_ttl())
                beat = now
            if browser is not None:
                # What its browser asked for: the person's approval, with the entry stopped
                # meanwhile (a pause of its own), whatever the approval mode.
                while taken < len(answers):
                    browser.event(answers[taken], grant_id)
                    taken += 1
                said = browser.tick(grant_id)
                if said is not None:
                    s.sendall(json.dumps(said).encode() + b"\n")
            if asking is not None:
                # Its questions to the person: asked, answered, unanswered (each recorded).
                for ev in asking.drain():
                    emit({**ev, "grant_id": grant_id})
                if not paused:
                    # (Time it waits for its answers does not count against its limit either.)
                    waited = asking.waited()
                    deadline += max(waited, now - looked if shows and asking.waiting() else 0.0)
            looked = now
            limited = controls.paused.is_set() or (browser is not None and browser.holding())
            limited_since = (limited_since or now) if limited else None
            # A question waiting for the person holds it as a pause does, but where that would
            # freeze the page it shows them.
            asks = asking is not None and not shows and asking.waiting()
            want = limited or asks
            if want != paused and not stop_sent:
                paused = want
                if paused and hold is not None:
                    # Its way out first, so nothing new leaves as its processes stop.
                    hold(True)
                s.sendall(json.dumps({"op": "pause" if paused else "resume"}).encode() + b"\n")
                if also is not None:
                    # Its agents in jails of their own are held and go on with it.
                    also.control("pause" if paused else "resume")
                if not paused and hold is not None:
                    hold(False)
                emit({"event": "adapter_control", "control": "pause" if paused else "resume",
                      "grant_id": grant_id,
                      **({"reason": "it waits for your answer to its question"}
                         if paused and asks and not limited else {}),
                      **({"max_s": pause_max} if paused
                         else {"paused_s": round(now - paused_at, 1)})})
                if paused:
                    # Time paused does not count against the entry point's limit.
                    paused_at = now
                else:
                    deadline += now - paused_at
            if not why and limited_since is not None and now - limited_since >= pause_max:
                why = (f"stopped: it stayed paused for {pause_max} s, the longest an entry "
                       "may be held")
            if not why and controls.stop.is_set():
                why = "stopped by the person"
            if not why and stop_when is not None:
                # A limit of its way out (the run's public-web limit) reached.
                why = stop_when() or ""
            if not why and not paused and now >= deadline:
                why = f"stopped at its time limit ({timeout_s} s)"
            if why and not stop_sent:
                stop_sent = True
                s.sendall(json.dumps({"op": "stop"}).encode() + b"\n")
                if also is not None:
                    also.control("stop")
                emit({"event": "adapter_control", "control": "stop", "reason": why,
                      "grant_id": grant_id})
        if tick is not None:
            # The log lines it wrote since the last look, up to its very end.
            tick(lines=[a for a in answers[lines_seen:] if a.get("event") == "line"])
        if not why and stop_when is not None and (late := stop_when()):
            # Its way out's limit was reached as it ended: the run stops there all the same.
            why = late
            emit({"event": "adapter_control", "control": "stop", "reason": why,
                  "grant_id": grant_id})
        if browser is not None:
            # What its browser said as it ended (its page-visit limit, which ended it).
            for ev in answers[taken:]:
                browser.event(ev, grant_id)
        exited = next((a for a in answers if a.get("event") == "exited"),
                      {"event": "exited", "returncode": -1, "stopped": True})
        for ev in [*(exited.get("stack_events") or []), *(exited.get("key_events") or [])]:
            # Its server stack's gate refusals, its end jobs, its peak memory. On a machine,
            # each request its accounts' keys were put in here (harness.entries.intercept).
            if isinstance(ev, dict):
                emit({**ev, "grant_id": grant_id})
        # What its model cache kept of this run, each new file's sha256 recorded.
        _cache_said(exited.get("cache"), emit, grant_id)
        if why:
            exited = {**exited, "stopped": True, "why": why}
        return exited
