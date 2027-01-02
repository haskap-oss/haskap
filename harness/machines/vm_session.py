# harness/machines/vm_session.py
# Purpose: Which catalog entries run in this computer's Linux VM (wanted, prefers), and one run
#   there: in this Mac's Linux VM (harness.machines.local_vm), for
#   an entry macOS cannot hold natively (local_vm.reason), or in this PC's Linux VM on Windows
#   (harness.machines.windows_vm, for an entry with no Windows build or that runs Linux
#   containers: windows_vm.reason), the same way: on Windows each path of the run is the guest's form of it
#   (windows_vm.guest_path: C:\Users\x at /hx/c/Users/x), the context, plan and launch
#   crossing with their paths given in it, and the SSH session is Haskap's own link
#   (harness.machines.vm_link) over wsl.exe or the QEMU guest's SSH. The run itself stays on the Mac
#   (harness.entries.run: its grants on the model proxy, the command check, the person's
#   answers, its records, its outputs' checks); only what must be Linux happens in the guest,
#   by Haskap's own Linux code there (harness.machines.vm_guest):
#   * the entry is installed there as pinned (its Linux build), the first time it runs, and so
#     are a skill pack with its host (its tools, its working copy, its checkout and its brief made
#     there, the optional data the person turned on fetched there) and an orchestrator's agent; a
#     licence the person accepted here holds there;
#   * its adapter says what to start there (``prepare``), and keeps there what the run leaves for the
#     entry's next one, once it is over (``over``);
#   * Haskap's entry broker there checks the launch and starts it in its bubblewrap jail, with
#     every Linux control (the exec check, a network namespace, a display, containers).
#   No folder of the Mac is shared with the guest. The run's own places (its working copy, its
#   outputs and scratch folders, its input files) are shipped to the same paths there, each
#   archive and tree checked by digest (harness.entries.remote's shipping), and brought back
#   and mirrored here when the adapter has prepared and when the entry has ended; its outputs
#   are then checked here as always. Each service socket of the run on the Mac is a Unix
#   socket at the same path there, forwarded home over the one SSH session, so every model
#   request is admitted and charged on the Mac and the guest holds only the run's grant.
#   The Claude plan's own client (the pinned Claude Code) is relayed, as on a machine: it holds
#   only the run's grant, and Haskap's proxy on the Mac sends its requests with the plan's
#   sign-in, which never leaves the Mac (harness.entries.support.relayed_on_machine). A live
#   preview (and a port its entry point exposes) is served on the Mac through its bridge there,
#   which dials home over the same SSH session (harness.entries.inbound.serve_machine_bridge).
#   Not given in the VM yet, each refused before anything starts: any other plan's own sign-in
#   in the sandbox, agents in jails of their own, a caller's own runner.
#   On Windows a saved Linux machine reached by SSH is run the same way, as the guest of a
#   session (``backend``: harness.machines.machine_guest, in place of this PC's VM): Haskap's
#   Linux side in a folder of the machine's own user there, the entry installed there as
#   pinned, its places under that folder at their guest paths, the session Haskap's link over
#   the machine's SSH with its pinned host keys. In every guest the run's connected accounts go
#   as to any machine (use_keys): a placeholder for each key whose service Haskap stands in for, the key put in
#   each request to it by the run's KeyGate here, every key taken out of what is sent and put
#   back (only where it was) in what comes back.
# Used by: harness.entries.run (run_entry on a Mac or Windows), tests/machines/test_local_vm.py,
#   tests/machines/test_windows_vm.py, scripts/macos_vm_smoke.py.

from __future__ import annotations

import contextlib
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import uuid
from collections import deque
from pathlib import Path, PurePosixPath

from harness.entries import pack_kept, remote
from harness.entries.remote import tree_digest
from harness.machines import local_vm, vm_guest
from harness.machines.registry import MachineError
from harness.runtime import file_lock
from harness.runtime.language import kept
from harness.ui.words import saying

READY_WAIT = 60.0
# For how many seconds an entry's adapter there may keep what a run left.
KEEP_TIMEOUT = 600.0
INSTALL_TIMEOUT = 3600.0


class VmRefused(ValueError):
    pass


# Returns: This computer's Linux VM module: the Mac's (local_vm) or Windows' (windows_vm).
def vm():
    if sys.platform == "win32":
        from harness.machines import windows_vm

        return windows_vm
    return local_vm


# Returns: The guest's name in a sentence ("this Mac's Linux VM", "this PC's Linux VM", or a
#   ``backend``'s own: "the machine x").
def name(backend=None) -> str:
    if backend is not None and hasattr(backend, "name"):
        return backend.name()
    return "this PC's Linux VM" if sys.platform == "win32" else "this Mac's Linux VM"


# Returns: What maps this computer's paths to the guest's: ``backend`` when it has a mapping
#   (a saved machine's), else this PC's VM on Windows; None where the paths are the same (a
#   Mac).
def _mapping(backend=None):
    if backend is not None and hasattr(backend, "guest_path"):
        return backend
    return vm() if sys.platform == "win32" else None


# Returns: Where path ``p`` of this computer is in the guest (the same path on a Mac).
def there(p, backend=None) -> str:
    m = _mapping(backend)
    return m.guest_path(p) if m is not None else str(p)


# Returns: ``data`` with this computer's paths in it given as the guest's (as it is on a Mac).
def guest_data(data, backend=None):
    m = _mapping(backend)
    return m.guest_data(data) if m is not None else data


# Returns: ``data`` with the guest's paths in it given as this computer's.
def host_data(data, backend=None):
    m = _mapping(backend)
    if m is None:
        return data
    if isinstance(data, dict):
        return {k: host_data(v, backend) for k, v in data.items()}
    if isinstance(data, list):
        return [host_data(v, backend) for v in data]
    return m.host_path(data) if isinstance(data, str) else data


# Returns: The guest's ``plan`` with the paths of its places (each a Path) given as this
#   computer's (the same plan on a Mac); a path only the guest has keeps its guest form.
def host_plan(plan, backend=None):
    m = _mapping(backend)
    if m is None:
        return plan
    import dataclasses

    here = m.host_path
    conv = lambda xs: tuple(Path(here(str(x).replace(os.sep, "/"))) for x in xs)
    one = lambda x: Path(here(str(x).replace(os.sep, "/"))) if x is not None else None
    return dataclasses.replace(
        plan, chdir=one(plan.chdir), ro=conv(plan.ro), rw=conv(plan.rw),
        hidden=conv(plan.hidden), sealed=conv(plan.sealed),
        own_folders=tuple((one(o), one(d)) for o, d in plan.own_folders),
        kept_databases=tuple(dataclasses.replace(s, db=one(s.db)) for s in plan.kept_databases),
        browser_uploads=conv(plan.browser_uploads),
        offered_skills=one(plan.offered_skills), login_shell=one(plan.login_shell))


# harness.entries.remote's transport to the guest: each command one SSH command there (on
# ``backend``, default this computer's VM).
class SshTransport:

    # ``backend``: the guest whose commands it runs (default this computer's VM).
    def __init__(self, backend=None) -> None:
        self.b = backend if backend is not None else vm()

    # Runs ``command`` there. Returns: The CompletedProcess (its output bytes).
    def run(self, command: str, *, stdin=None, stdout=None,
            timeout: float = remote.COMMAND_TIMEOUT) -> subprocess.CompletedProcess:
        if isinstance(stdin, bytes) or stdin is None:
            return self.b.run(command, input=stdin, stdout=stdout, timeout=timeout,
                              binary=True)
        return self.b.run(command, stdin=stdin, stdout=stdout, timeout=timeout, binary=True)


# Returns: Why entry ``m`` (and its skill pack's manifest ``pack``, or None) runs in the VM on
#   this computer ("" when it runs natively).
def wanted(m, pack=None) -> str:
    return vm().reason(m) or (vm().reason(pack) if pack is not None else "")


# Returns: Why this computer cannot run ``m`` now though its Linux VM would (``wanted``): that VM
#   is not set up, said with how to set it up; "" when it is ready, or ``m`` runs natively.
def refusal(m) -> str:
    why = wanted(m)
    return vm().refusal(m.name, why) if why else ""


# Returns: Whether this computer's Linux VM is set up and can take entry ``m`` on ``connection``:
#   it holds it (local_vm.holds), and ``m`` does not sign in to a plan itself on that connection,
#   as such a sign-in never leaves this computer (Session.broker).
def takes(m, connection: str = "") -> bool:
    conns = getattr(getattr(m, "models", None), "connections", None) or {}
    return (sys.platform in ("darwin", "win32") and local_vm.holds(m)
            and conns.get(connection) != "native" and bool(vm().state().get("ready")))


# Returns: Why ``m`` runs in this computer's Linux VM though it has a build for this computer and
#   could be held here otherwise (``wanted`` is ""), or "" when it runs natively: that VM takes
#   it on ``connection``, and its parts for this system were made for an older pin
#   (EntryManifest.behind_on) or this computer's own sandbox does not hold it now
#   (support.sandbox_problem). A sentence, its English keeping its saying.
def prefers(m, connection: str = "") -> str:
    from harness.entries import support

    if not takes(m, connection) or wanted(m):
        return ""
    if behind(m):
        return kept(saying("{name} has not been checked on {system} in this version",
                           name=m.name, system=system_name()))
    return support.sandbox_problem(m)


# Returns: Whether ``m`` has parts for this Mac or Windows PC made for another pin than the one it
#   has now (upstream.other_systems); never one that runs in the VM anyway (``wanted``).
def behind(m) -> bool:
    from harness.entries import install

    return (sys.platform in ("darwin", "win32") and m.behind_on(install.platform_key())
            and not wanted(m))


# Returns: This computer's system by name.
def system_name() -> str:
    return "Windows" if sys.platform == "win32" else "macOS"


# Returns: What a person is told of entry ``m`` whose parts here are behind its pin (``behind``):
#   that its version has not been checked on this system, and where it runs: in the Linux VM
#   (``there``), here until that VM is set up, or here. "" for any other entry. Its English
#   keeping its saying.
def unchecked(m, there: bool = False) -> str:
    if not behind(m):
        return ""
    if there:
        return kept(saying("Haskap has not checked this version on {system} yet, so it runs in "
                           "this computer's Linux VM.", system=system_name()))
    if local_vm.holds(m) and not vm().state().get("ready") and not vm().unavailable():
        return kept(saying("Haskap has not checked this version on {system} yet. It still runs "
                           "here; once you set up the Linux VM (Settings, Machines), it runs "
                           "there instead.", system=system_name()))
    return kept(saying("Haskap has not checked this version on {system} yet. It still runs "
                       "here.", system=system_name()))


# Returns: The platform entry ``m`` runs as on this computer: its Linux VM's where it runs there
#   (``wanted``, ``prefers``), else this computer's own.
def run_platform(m) -> str:
    from harness.entries import install

    if sys.platform in ("darwin", "win32") and (wanted(m) or prefers(m)):
        return local_vm.guest_platform()
    return install.platform_key()


# One run in the VM, or with ``backend`` on that guest (a saved machine's:
# harness.machines.machine_guest). ``transport`` and ``popen`` stand in for SSH in tests.
class Session:

    # ``guest``: the command prefix of Haskap's Linux side there (default the backend's).
    def __init__(self, *, transport=None, popen=None, guest: str | None = None,
                 backend=None) -> None:
        self.b = backend if backend is not None else vm()
        self.backend = backend
        self.t = transport or SshTransport(self.b)
        self.m = remote.Machine(self.t)
        self.popen = popen or self._popen
        # The guest command prefix (Haskap's environment there) and its Python.
        self.guest = guest if guest is not None else (self.b.guest_env()
                                                      + self.b.guest_python())
        # The guest in a sentence's middle ("the Linux VM", "the machine lab-box").
        self.where = name(backend) if backend is not None else "the Linux VM"
        self.places: list[Path] = []
        # What the person should know of what came back (remote.mirror).
        self.told: list[str] = []
        # The project the run works in, and all that was sent.
        self._project: Path | None = None
        self._sent: set[Path] = set()
        # The run's places as they were sent the last time, and the folder here that this is noted in.
        self._noted: dict[Path, remote.Noted] = {}
        self._notes: tempfile.TemporaryDirectory | None = None
        self.id = uuid.uuid4().hex[:10]
        self._ssh: subprocess.Popen | None = None
        # Where the entry keeps anything there: what prepared it, which waits for the run to be over.
        self._keeps: subprocess.Popen | None = None
        self._keeps_said: deque[bytes] = deque(maxlen=5)
        self._made: list[str] = []
        self._local_sock: Path | None = None
        self._record: str = ""
        # What tells the guest of the run's custom entry (installed; vm_guest --custom).
        self._custom: tuple[str, ...] = ()
        # The run's accounts as they go to the guest (use_keys): its KeyPlan, the folder here
        # of its store of placeholders, its KeyGate here and the gate's authority's folder.
        self.keys = None
        self._keys_dir: Path | None = None
        self._gate = None
        self._ca_dir: Path | None = None
        # On a machine: (the run's private tmp here, its short folder there), so each socket in
        # it is within a Unix socket's 107 bytes there whatever this PC's and the machine
        # user's folders are named (broker).
        self._tmp: tuple[Path, str] | None = None

    # Has the run's accounts go to the guest as they go to a machine (harness.entries.remote):
    # ``keys`` (intercept.plan of the run's ``manifests``) gives a placeholder for each key
    # whose service Haskap stands in for and nothing for any other; each key is taken out of
    # all that is sent there (its places, its context, its launch); its adapter and broker
    # there read a store of the run's own (the accounts ``manifests`` declare, each setting as
    # it is, each key its placeholder or left out, nothing else: no sign-in's refresh token or
    # client); its way out goes home through the run's KeyGate here (broker), which puts each
    # key in a request to its service's hosts.
    # Errors: VmRefused when a key would still be in the store.
    def use_keys(self, keys, manifests) -> None:
        from harness.entries import accounts

        saved = accounts._read()
        store: dict[str, dict[str, str]] = {}
        declared = [a for m in manifests if m is not None
                    for a in (getattr(m, "accounts", ()) or ())]
        for account_id in dict.fromkeys(declared):
            a = accounts.ACCOUNTS.get(account_id)
            mine = saved.get(account_id) or {}
            if a is None:
                continue
            kept = {}
            for f in a.fields:
                v = mine.get(f.env) or ""
                shown = keys.scrub(v) if v else ""
                if shown and not ((f.secret or f.file) and shown == v):
                    kept[f.env] = shown
            if kept:
                store[account_id] = kept
        text = json.dumps({"accounts": store}, indent=1, sort_keys=True) + "\n"
        if any(v and v in text for v in keys.replacing()):
            raise VmRefused("an account's key would have gone to the guest, so the run did not")
        self.keys = keys
        self._keys_dir = Path(tempfile.mkdtemp(prefix="hx-acc-", dir=remote.spool_dir()))
        (self._keys_dir / "entry-accounts.json").write_text(text, encoding="utf-8")
        self.push([self._keys_dir])

    # Returns: ``value`` (text, or lists and dicts of it) with every account key of the run
    #   taken out (its placeholder, or nothing), as for a machine (remote._env_without_keys);
    #   a variable of an "env" that held only a key not given left out.
    def _scrubbed(self, value, key: str = ""):
        if self.keys is None:
            return value
        if isinstance(value, str):
            shown = self.keys.scrub(value)
            if whose := self.keys.left(shown.encode("utf-8", "surrogateescape")):
                raise VmRefused(f"what goes to the guest would hold your {whose}, so the run did not start")
            return shown
        if isinstance(value, dict):
            out = {k: self._scrubbed(v, k) for k, v in value.items()}
            if key == "env":
                out = {k: v for k, v in out.items() if v or not value[k]}
            return out
        if isinstance(value, (list, tuple)):
            return type(value)(self._scrubbed(v) for v in value)
        return value

    # Returns: Each request the run's KeyGate put a key in, and each presigned URL signed again
    #   in what the run wrote (adapter_control records, never a key), for the run's record.
    def key_events(self) -> list[dict]:
        return [*(self._gate.records if self._gate is not None else ()),
                *(getattr(self.keys, "resigned", None) or ())]

    # Returns: The started process of session ``argv`` (its standard streams piped here).
    def _popen(self, argv: list[str]) -> subprocess.Popen:
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=self.b.subprocess_env())

    # Returns: Where path ``p`` here is in this session's guest (on a machine, one in the run's
    #   private tmp in that tmp's short folder there).
    def there(self, p) -> str:
        if self._tmp is not None:
            here, at = self._tmp
            q = Path(p)
            if q == here:
                return at
            if here in q.parents:
                return f"{at}/{q.relative_to(here).as_posix()}"
        return there(p, self.backend)

    # Runs vm_guest's command ``args`` there (``input`` its standard input).
    # Returns: Its JSON answer. Errors: VmRefused when it did not answer or refused.
    def _guest(self, *args: str, input: bytes | None = None,
               timeout: float = remote.COMMAND_TIMEOUT) -> dict:
        cmd = f"{self.guest} -m harness.machines.vm_guest {shlex.join([*args, *self._custom])}"
        try:
            p = self.t.run(cmd, stdin=input, timeout=timeout)
        except (MachineError, subprocess.TimeoutExpired, OSError) as exc:
            raise VmRefused(f"{self.where} did not answer: {exc}") from None
        out = (p.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        if p.returncode != 0 or not out:
            err = (p.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-1:]
            raise VmRefused(f"{self.where} refused: " + (err[0][:400] if err else
                                                         f"exit {p.returncode}"))
        try:
            return json.loads(out[-1])
        except ValueError:
            raise VmRefused(f"{self.where} answered nothing readable") from None

    # Returns: Where ``entry`` is installed in the guest as pinned, installing it there first
    #   when it is not (``said`` is told before a first install, which can take minutes).
    # Errors: VmRefused when it cannot be installed there.
    #   A licence the person accepted for it (harness.entries.licence_accept) is taken there.
    def installed(self, entry, said=None) -> Path:
        if entry.custom:
            # One of the person's custom entries: the version that runs, sent there as it is.
            where = entry.adapter_dir.parent
            self.push([where], ())
            self._custom = ("--custom", entry.slug, entry.digest, self.there(where))
        got = self._guest("installed", entry.id).get("installed")
        self._accept(entry)
        if not got:
            if said:
                said({"event": "adapter_control", "control": "vm_install",
                      "reason": f"installing {entry.manifest.name} in {name(self.backend)} "
                                "(the first run there)"})
            got = self._guest("installed", entry.id, "--install",
                              timeout=INSTALL_TIMEOUT).get("installed")
        if not got:
            raise VmRefused(f"{entry.manifest.name} could not be installed as pinned in "
                            f"{name(self.backend)}")
        return Path(got)

    # Takes to the guest what the person accepted here for ``entry`` (its licence, or that of a
    # vendor program it needs): nothing for one that asks for none, or not accepted here.
    def _accept(self, entry) -> None:
        from harness.entries import licence_accept

        holder = licence_accept.holder(entry)
        if holder.manifest.install.accept is not None and licence_accept.accepted(entry):
            self._guest("accept", input=json.dumps(
                {holder.id: licence_accept.record(entry)}).encode() + b"\n")

    # Fetches skill pack ``pack``'s optional data set ``name`` in the guest (nothing without one).
    # Returns: (the names of its sets that are there, why ``name`` could not be fetched or "").
    def optional(self, pack, name: str = "") -> tuple[frozenset[str], str]:
        got = self._guest("optional", pack.id, *((name,) if name else ()),
                          timeout=INSTALL_TIMEOUT if name else remote.COMMAND_TIMEOUT)
        return frozenset(got.get("ready") or ()), str(got.get("error") or "")

    # Installs skill pack ``pack`` in the guest, as ``installed``, with each entry its skills
    # also use (pack.companions) that the person installed here, its licence accepted.
    def pack_installed(self, pack, said=None) -> None:
        from harness.entries import install, licence_accept, registry

        block = pack.manifest.pack
        for other in (pack, *(registry.get(c) for c in (block.companions if block else ()))):
            if other is None or (other is not pack and (
                    install.installed(other) is None or not licence_accept.accepted(other))):
                continue
            if other.custom or other.source_dir is not None \
                    or other.manifest.install.method != "none":
                self.installed(other, said)

    # Has the guest make what installed skill pack ``pack`` gives its host for this run's entry
    # point ``point`` (vm_guest's ``pack``): its working copy, in ``scratch`` (brought back here),
    # with ``checkout`` the checkout kept across its runs, and what it keeps for ``project``: what
    # the person is told of that is added to ``kept``. ``here``: what the files of it say that
    # Haskap itself reads (pack_kept.there); ``over`` says what they say once the run is over.
    # Returns: (the brief before the task, "" for none, naming the guest's folders; its working
    #   copy here, or None).
    # Errors: ValueError with why the pack cannot run there; VmRefused.
    def pack(self, pack, point, *, outputs_dir: Path, scratch: Path, checkout: bool,
             said=None, project: str = "", kept: list | None = None, here: dict | None = None) -> tuple[str, Path | None]:
        self.push([scratch])
        store = {} if self._keys_dir is None else {
            "accounts_store": self.there(self._keys_dir / "entry-accounts.json")}
        got = self._guest("pack", input=json.dumps({
            **store, "pack": pack.id, "entry_point": point.id, "outputs_dir": self.there(outputs_dir),
            "scratch": self.there(scratch), "checkout": checkout, "project": project,
            "here": guest_data(here or {}, self.backend)}).encode() + b"\n",
            timeout=INSTALL_TIMEOUT)
        if got.get("refused"):
            raise ValueError(str(got["refused"]))
        for event in got.get("events") or () if said else ():
            said(event)
        if kept is not None:
            kept += [str(x) for x in got.get("kept") or ()]
        workdir = PurePosixPath(str(got.get("workdir") or "")).name
        if workdir:
            self.pull([scratch])
        return str(got.get("brief") or ""), Path(scratch) / workdir if workdir else None

    # Ships ``paths`` (folders or files here) to the same paths in the guest, each replaced
    # there by a copy whose digest is checked; one already the same there is not sent again.
    # ``back``: those of them that are brought back (pull); None for all.
    def push(self, paths, back=None) -> None:
        for p in dict.fromkeys(Path(x) for x in paths if x):
            if not os.path.lexists(p):
                continue
            self._sent.add(p)
            noted = None
            if (back is None or p in back) and p.is_dir():
                if self._notes is None:
                    self._notes = file_lock.temporary_folder(prefix="hx-sent-", dir=remote.spool_dir())
                had = self._noted.get(p)
                to = Path(self._notes.name) / str(len(self._noted)) if had is None else had.own[0].parent
                noted = remote.note(p, to, had)
            # (Each account key in it taken out first: remote._without_keys.)
            with remote._without_keys(p, self.keys, p == self._project) as sent:
                if noted is not None:
                    noted = self._noted[p] = remote.sent_as(noted, p, sent)
                digest = noted.digest if noted else tree_digest(sent)
                if self.m._agent("have", digest, self.there(p), ok=(0, 3, 4)).returncode != 0:
                    self.m._ship(sent, digest, self.there(p))

    # Brings ``paths`` back from the guest and makes each place here what it is there, but for links that lead out of it
    #   (remote.mirror) and for what changed here since it was sent (remote.meanwhile). What the person should know of that is
    #   added to ``told``. ``project``: the one of them the run worked in, once it is over.
    # Errors: remote.RemoteRefused for an archive that is unsafe or could not be fetched.
    def pull(self, paths, project: Path | None = None) -> None:
        paths = [Path(p) for p in dict.fromkeys(paths) if p]
        if not paths:
            return
        with file_lock.temporary_folder(prefix="hx-vm-back-", dir=remote.spool_dir()) as d:
            left, lost = self.m.fetch([self.there(p) for p in paths], Path(d)) or {}, []
            for i, here in enumerate(paths):
                got = Path(d) / str(i)
                if os.path.lexists(got):
                    try:
                        out = remote.inward(got, here, left.get(i, []), [self.there(here)])
                        mine = remote.meanwhile(self._noted.get(here), here, got)
                    except remote.BROKEN as exc:
                        lost.append(f"{remote.why_not(exc)}{remote.kept_copy(got)}")
                        continue
                    if getattr(self.keys, "swaps", None):
                        # As from a machine: presigned URLs its jail made with a placeholder
                        # signed again with the key here, and the person's own files given
                        # their keys back where the guest did not change them.
                        from harness.entries import intercept

                        self.keys.resigned.extend(intercept.resign_outputs(got, self.keys))
                    remote._unscrub(got, here, self.keys, here == self._project)
                    try:
                        here.parent.mkdir(parents=True, exist_ok=True)
                        said = remote.mirror(got, here, left=out, sent=self._sent if here == project else None, mine=mine)
                    except remote.BROKEN as exc:
                        lost.append(f"{remote.why_not(exc)}{remote.kept_copy(got)}")
                        continue
                    self.told += [s for s in said if s not in self.told]
            if lost:
                raise remote.RemoteRefused("; ".join(lost))

    # Has the entry's adapter prepare the run in the guest (its places shipped first, and what
    # the adapter wrote into them brought back after). What the person is told of what it keeps there
    # for its project is added to ``kept``.
    # Returns: The LaunchPlan, its paths the guest's (the same as here for the run's places).
    # Errors: ValueError with the adapter's own refusal; VmRefused.
    def prepare(self, ctx, extra=(), kept: list | None = None) -> object:
        self.places = [p for p in dict.fromkeys(
            (ctx.workspace, ctx.outputs_dir, ctx.scratch)) if p]
        self._project = Path(ctx.workspace) if ctx.workspace else None
        inside = lambda p: any(Path(p) == w or w in Path(p).parents
                               for w in self.places)
        self.push([*self.places,
                   *(p for p in (*ctx.inputs.values(), *extra) if p and not inside(p))], self.places)
        data = self._scrubbed(guest_data(vm_guest.context_data(ctx), self.backend))
        if self._keys_dir is not None:
            data["accounts_store"] = self.there(self._keys_dir / "entry-accounts.json")
        # (Its broker there holds this while it is there: still_running.py.)
        data["lock"] = f"{self._own()}/lock"
        self._made = [self._own()]
        self._keeps = self.popen(self.b.ssh_argv(
            f"{self.guest} -m harness.machines.vm_guest {shlex.join(['prepare', *self._custom])}"))
        # (What it says meanwhile is read as it comes, so that it never waits for that.)
        errors = self._keeps.stderr
        self._keeps_heard = threading.Thread(target=lambda: self._keeps_said.extend(errors or ()), daemon=True)
        self._keeps_heard.start()
        # (An orchestrator's agent is installed there the first time it is asked for.)
        got = self._told(data, INSTALL_TIMEOUT if getattr(ctx.entry.manifest, "agents", ())
                         else remote.COMMAND_TIMEOUT)
        if not got.get("stays"):
            self._let_go()
        if got.get("refused"):
            raise ValueError(str(got["refused"]))
        if kept is not None:
            kept += [str(x) for x in got.get("kept") or ()]
        plan = host_plan(vm_guest.plan_from(got["plan"]), self.backend)
        if plan.agent_jails:
            raise VmRefused("its agents each run in a jail of their own, which Haskap does not "
                            f"give in {name(self.backend)} yet")
        self.pull(self.places)
        return plan

    # Returns: This run's own folder there: in /tmp in a VM; on a machine in Haskap's folder of the machine's user
    #   (backend.runs_dir), with the run's private tmp in it, short: "t".
    def _own(self) -> str:
        return f"{getattr(self.b, 'runs_dir', '/tmp')}/hx-vm-{self.id}"

    # Starts Haskap's broker in the guest for launch ``request`` (as harness.entries.run built
    # it), with every service socket it names forwarded home, and the run's places shipped
    # again (what the Mac's side wrote since the adapter prepared).
    # Returns: The broker's socket here, for the launch to be sent to.
    # Errors: VmRefused when the request needs what the VM does not give, or the broker there
    #   did not start.
    def broker(self, request: dict, tmp: Path) -> str:
        if request.get("signin"):
            raise VmRefused("it uses the plan's own sign-in in its sandbox, which never leaves "
                            f"this computer, so it cannot run in {self.where} on this connection")
        if request.get("agents_socket"):
            raise VmRefused("its agents each run in a jail of their own, which Haskap does not "
                            f"give in {name(self.backend)} yet")
        own = self._own()
        if hasattr(self.b, "runs_dir"):
            self._tmp = (Path(tmp), f"{own}/t")
        if self.keys is not None:
            request.update(self._scrubbed(dict(request)))
            if self.keys.swaps and str(request.get("proxy_socket") or "").startswith("/tmp/"):
                # Its way out through the run's KeyGate here (in the run's private tmp, so the
                # guest reaches it as it reaches the way out), the gate's authority sent for its
                # jail to trust.
                from harness.entries import intercept

                way_out = Path(tmp) / str(request["proxy_socket"])[len("/tmp/"):]
                self._gate = intercept.KeyGate(way_out, self.keys.swaps, parent=Path(tmp))
                self.keys.gate = self._gate
                self._ca_dir = Path(tempfile.mkdtemp(prefix="hx-keys-ca-", dir=str(tmp)))
                self._gate.write_ca(self._ca_dir)
                request["proxy_socket"] = "/tmp/" + self._gate.path.relative_to(
                    Path(tmp)).as_posix()
        socks, folders = _sockets_and_folders(request, Path(tmp))
        self._record = str(request.get("exec_record") or "")
        tmp = Path(tmp)
        self.push([*self.places, *(f for f in folders
                                   if not any(f == w or w in f.parents for w in self.places))], self.places)
        dirs = sorted({self.there(Path(s).parent) for s in socks}
                      | ({self.there(Path(self._record).parent)} if self._record else set())
                      | {own, self.there(tmp)})
        self._made = [own]
        self.m.sh("mkdir -p -m 700 -- " + " ".join(shlex.quote(d) for d in dirs))
        fd, sock_name = tempfile.mkstemp(prefix="hxvm-", suffix=".sock", dir=str(tmp))
        os.close(fd)
        os.unlink(sock_name)
        self._local_sock = Path(sock_name)
        conf = {"socket": f"{own}/broker.sock", "lock": f"{own}/lock", "private_tmp": self.there(tmp),
                "writable": [self.there(p) for p in self.places]}
        if hasattr(self.b, "runs_dir"):
            # On a saved machine (never in a VM, which has no Docker of its own for one), an
            # entry's appliance runs on the machine's own Docker, as on a machine run from Linux.
            conf["own_docker"] = True
        if self._keys_dir is not None:
            conf["accounts_store"] = self.there(self._keys_dir / "entry-accounts.json")
        if self._ca_dir is not None:
            self.push([self._ca_dir])
            conf["keys_ca"] = self.there(self._ca_dir)
        if sys.platform == "win32":
            # (The launch goes to the broker there as it is now: with the guest's paths.)
            request.update(guest_data(dict(request), self.backend))
        argv = self.b.ssh_argv(
            f"{self.guest} -m harness.machines.vm_guest {shlex.join(['broker', *self._custom])}",
            local=((sock_name, conf["socket"]),), reverse=tuple((self.there(s), s) for s in socks))
        self._ssh = self.popen(argv)
        self._ssh.stdin.write(json.dumps(conf).encode() + b"\n")
        self._ssh.stdin.flush()
        got: list[bytes] = []
        t = threading.Thread(target=lambda: got.append(self._ssh.stdout.readline()), daemon=True)
        t.start()
        t.join(READY_WAIT)
        if not got or got[0].strip() != b"ready":
            err = b""
            with contextlib.suppress(Exception):
                self._ssh.kill()
                err = self._ssh.stderr.read() or b""
            last = err.decode("utf-8", "replace").strip().splitlines()[-1:]
            raise VmRefused(f"Haskap's broker did not start in {self.where}"
                            + (f": {last[0][:300]}" if last else ""))
        return sock_name

    # Writes ``line`` to what prepared the run there. Returns: Its JSON answer.
    # Errors: VmRefused when there is none within ``timeout`` seconds.
    def _told(self, line: dict, timeout: float) -> dict:
        proc, got = self._keeps, []
        assert proc is not None and proc.stdin is not None and proc.stdout is not None

        # (What an adapter itself prints is none.)
        def read() -> None:
            with contextlib.suppress(OSError, ValueError):
                for raw in proc.stdout:
                    with contextlib.suppress(ValueError, RecursionError):
                        if isinstance(said := json.loads(raw), dict):
                            got.append(said)
                            return

        with contextlib.suppress(OSError, ValueError):
            proc.stdin.write(json.dumps(line).encode() + b"\n")
            proc.stdin.flush()
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        reader.join(timeout)
        if got:
            return got[0]
        ended = not reader.is_alive()
        with contextlib.suppress(OSError):
            proc.kill()
        self._keeps_heard.join(5)
        last = [s for raw in list(self._keeps_said) if (s := raw.decode("utf-8", "replace").strip())][-1:]
        self._let_go()
        if not ended:
            raise VmRefused(f"{self.where} did not answer: it took longer than {timeout:g} seconds")
        raise VmRefused(f"{self.where} refused: {last[0][:400]}" if last else f"{self.where} did not answer")

    # Lets what prepared the run there end: it keeps what there is to keep first, when the run was not said to be over.
    def _let_go(self) -> None:
        proc, self._keeps = self._keeps, None
        if proc is None:
            return
        with contextlib.suppress(OSError, ValueError):
            proc.stdin.close()
        try:
            proc.wait(timeout=KEEP_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        for stream in (proc.stdout, proc.stderr):
            with contextlib.suppress(OSError, ValueError, AttributeError):
                stream.close()

    # Has the entry's adapter there keep what the run left for the entry's next one, once ``finish`` brought the run's
    #   places back; ``returncode``: how its program ended, None when it was stopped.
    # Returns: {"status", "detail", "passed_on", "kept", "here"} as they are said there (vm_guest._over), {} for an entry
    #   that keeps nothing there; "problem": why what it left may not be kept.
    def over(self, returncode: int | None, began: bool = True) -> dict:
        if self._keeps is None:
            return {}
        try:
            got = self._told({"returncode": returncode, "began": began}, KEEP_TIMEOUT)
        except VmRefused as exc:
            return {"problem": f"what this run left for the next one may not be kept: {exc}"}
        self._let_go()
        # (A run there may have made them: they are looked at before anything goes through them.)
        return {**got, "here": host_data(pack_kept.readable(got["here"]), self.backend)} if "here" in got else got

    # After the entry ended: brings its places (and the exec check's record) back here.
    # Returns: "" or what could not be brought back.
    def finish(self) -> str:
        try:
            self.pull(self.places, self._project)
            if self._record:
                with file_lock.temporary_folder(prefix="hx-vm-rec-",
                                                dir=remote.spool_dir()) as d:
                    self.m.fetch([self.there(self._record)], Path(d))
                    got = Path(d) / "0"
                    if got.is_file():
                        with open(self._record, "ab") as out:
                            out.write(got.read_bytes())
        except (remote.RemoteRefused, OSError) as exc:
            return f"what the entry wrote in {self.where} could not be brought back: {exc}"
        return ""

    # Ends the session: the broker there stops (its input closes), and the run's places and
    # folders there are removed.
    def close(self) -> None:
        if self._ssh is not None:
            with contextlib.suppress(OSError, ValueError):
                self._ssh.stdin.close()
            try:
                self._ssh.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self._ssh.kill()
            self._ssh = None
        # (Once its broker there has ended the run, and while its places are still there.)
        self._let_go()
        if self._local_sock is not None:
            with contextlib.suppress(OSError):
                self._local_sock.unlink()
        if self._gate is not None:
            self._gate.close()
        if self._notes is not None:
            self._notes.cleanup()
        sent = [p for p in (self._keys_dir, self._ca_dir) if p is not None]
        for p in sent:
            file_lock.rmtree(p, ignore_errors=True)
        gone = [*self._made, *(self.there(p) for p in [*self.places, *sent])]
        if gone:
            with contextlib.suppress(Exception):
                self.m.sh("rm -rf -- " + " ".join(shlex.quote(g) for g in gone))
        # On a machine, the folders that held its copies there and are left empty (in the VM its
        # drives are this PC's own, never touched).
        empty = _emptied_parents(gone, getattr(self.b, "drives", None)) \
            if hasattr(self.b, "runs_dir") else []
        if empty:
            # (rmdir removes a folder only when it is empty: another run's places stay.)
            with contextlib.suppress(Exception):
                self.m.sh("rmdir -- " + " ".join(shlex.quote(d) for d in empty)
                          + " 2>/dev/null || true")


# Returns: The folders that held ``gone`` (a run's copies there, removed) below ``drives`` (a
#   machine's folder of this PC's drives, MachineGuest.drives), deepest first, each before its
#   own parent: up to the folders just inside ``drives``, never ``drives`` or above it. None
#   without ``drives`` (a VM's).
def _emptied_parents(gone, drives) -> list[str]:
    if not isinstance(drives, str) or not drives.startswith("/"):
        return []
    top = PurePosixPath(drives)
    found: set[PurePosixPath] = set()
    for g in gone:
        p = PurePosixPath(g)
        if top not in p.parents:
            continue
        for d in p.parents:
            if d == top or top not in d.parents:
                break
            found.add(d)
    return [str(d) for d in sorted(found, key=lambda d: (-len(d.parts), str(d)))]


# Windows marks a Unix socket's file with this reparse tag (IO_REPARSE_TAG_AF_UNIX); its
#   stat mode says no socket.
_AF_UNIX_TAG = 0x80000023


# Returns: (the Unix sockets ``request`` names that exist here; the folders it names in the
#   run's private tmp that are not sockets, e.g. its interception folder), each found among
#   its top-level text values. A value the run names as /tmp/<relative> (harness.entries.run's
#   _as_tmp) is the file under ``tmp`` here, which the broker there finds at the same place.
def _sockets_and_folders(request: dict, tmp: Path) -> tuple[list[str], list[Path]]:
    socks, folders = [], []
    for key, v in request.items():
        if not isinstance(v, str) or not v.startswith("/"):
            continue
        real = str(Path(tmp) / v[len("/tmp/"):]) if v.startswith("/tmp/") else v
        try:
            st = os.lstat(real) if sys.platform == "win32" else os.stat(real)
        except OSError:
            continue
        mode = st.st_mode
        if stat.S_ISSOCK(mode) or getattr(st, "st_reparse_tag", 0) == _AF_UNIX_TAG:
            socks.append(real)
        elif stat.S_ISDIR(mode) and key in ("intercept_dir", "skills_dir"):
            folders.append(Path(real))
    return list(dict.fromkeys(socks)), folders


# Opens a session for one run: the VM held (started when it is stopped) until the run ends;
# with ``backend`` (a saved machine's), that guest made ready (its Linux side set up there).
# Errors: VmRefused when the VM is not set up or does not start, or the guest cannot be made
#   ready.
@contextlib.contextmanager
def open_session(backend=None, **kw):
    try:
        with (backend if backend is not None else vm()).use():
            s = Session(backend=backend, **kw)
            try:
                yield s
            finally:
                s.close()
    except MachineError as exc:
        raise VmRefused(str(exc)) from None
