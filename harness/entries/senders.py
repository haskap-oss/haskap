# harness/entries/senders.py
# Purpose: Senders on this computer, for a tool in an entry's jail whose upstream would send
#   something of the run's to a service of its own (browser-use's browser_feedback, to the
#   Browser Use team's PostHog): the tool only says, through the run's ask socket, what it
#   would send (harness.entries.ask_person, {"op": "send"}); its sender here, outside every
#   jail the model drives, makes it what upstream would send, asks the person with exactly
#   that, and on their yes sends it with upstream's own program in a jail of its own on this
#   computer whose one way out reaches that service's hosts alone (a HostsGate of its own,
#   each connection recorded with the run's). The jail the model drives is never given those
#   hosts, and may read but not change the folder senders write in (``sealed``). A sender is
#   an adapter's own (its sender.py: SENDERS = {name: function(request, Context) ->
#   {"sent", "text"}}), run for that entry or pack only.
# Used by: harness.entries.run (the senders of a run's entry and pack, given to its ask
#   service), adapters/browser_use_adapter/sender.py, tests/entries/test_senders.py.

from __future__ import annotations

import importlib.util
import json
import secrets
from collections.abc import Callable
from pathlib import Path

from harness.entries import registry
from harness.runtime import file_lock

# An adapter's senders: its sender.py's SENDERS.
FILE = "sender.py"
# The longest one of a sender's jails may run, in seconds.
JAIL_S = 120


# What a sender is given: its entry, a folder of its own for each send (``work``, in the run's
# scratch), the person's answer to a question (``ask``) and a jail of its own (``jailed``).
class Context:

    def __init__(self, entry: registry.Entry, *, ask: Callable[[str, list], dict],
                 broker_path: str, tmp: Path, folder: Path, emit=None,
                 record: Path | None = None, places: tuple[Path, ...] = (),
                 task: Path | None = None, approval: Callable[[], str] = lambda: "ask",
                 pages: int = 0, project: str = "") -> None:
        self.entry, self._ask, self.broker_path = entry, ask, broker_path
        self.tmp, self.folder, self.record = Path(tmp), Path(folder), record
        self.emit = emit or (lambda _e: None)
        # The run's own folders (its working copy, its outputs), whose files it may be sent.
        self.places = tuple(Path(p) for p in places)
        # The run's task, the approval mode in force for it now (harness.runtime.approval_settings) and
        # the pages a browser may open in it (its page-visit limit).
        self.task, self.approval, self.pages = task, approval, pages
        # The name of the project the run works on, whose part of what a custom entry keeps its jails see.
        self.project = project

    # Returns: The person's answer to ``question`` with ``choices`` ({"answered", "choice",
    #   ...} or {"answered": False, "why"}), asked as the entry's own questions are. It is taken back when the tool
    #   that had it sent goes away; one that ``lasts`` only when the run ends (for work a sender does after its answer).
    def ask(self, question: str, choices: list, *, lasts: bool = False) -> dict:
        return self._ask(question, choices, True) if lasts else self._ask(question, choices)

    # Returns: Whether the tool that asked for this send has gone away, or the run is ending.
    def gone(self) -> bool:
        return bool(getattr(self._ask, "gone", lambda: False)())

    # Returns: A new, empty folder for one send, in the run's scratch.
    def work(self, name: str) -> Path:
        d = self.folder / f"{name}-{secrets.token_hex(4)}"
        d.mkdir(parents=True)
        return d

    # Copies the file its jail names as ``path`` to ``to``: a regular file in the run's own
    #   folders alone, whatever links lead to it (the jail that names it could write one to a
    #   file of the person's), so what the person is asked about is what is sent.
    # Returns: ``to``. Errors: ValueError for any other file, or none.
    def file(self, path: str, to: Path) -> Path:
        import os
        import shutil
        import stat

        roots = [Path(os.path.realpath(p)) for p in self.places]
        real = Path(os.path.realpath(path))
        inside = any(real.is_relative_to(r) and real != r for r in roots)
        if not path or not inside:
            raise ValueError(f"{Path(path).name or 'it'} is not a file of this run")
        try:
            fd = os.open(real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        except OSError as exc:
            raise ValueError(f"{real.name} cannot be read ({exc.strerror})") from None
        with os.fdopen(fd, "rb") as src:
            # (A folder on its way swapped for a link since: where the open file really is.)
            opened = Path(f"/proc/self/fd/{src.fileno()}")
            at = Path(os.path.realpath(opened if opened.exists() else real))
            if not stat.S_ISREG(os.fstat(src.fileno()).st_mode) \
                    or not any(at.is_relative_to(r) for r in roots):
                raise ValueError(f"{real.name} is not a file of this run")
            with open(to, "xb") as out:
                shutil.copyfileobj(src, out)
        return Path(to)

    # Runs ``argv`` in a jail of its own on this computer through the run's broker: the entry's
    # launch (its installation, adapter and source readable as its manifest has them) with
    # none of its sandbox needs (broker "sender"), ``ro`` and ``rw`` bound, ``env`` its
    # environment; no network at all without ``hosts``, else a way out reaching those hosts
    # alone on 443 (way_out.HostsGate), each connection recorded in the run's record; ``ports``
    # hosts it reaches on ports of their own instead (manifest network.sender_ports), and the person's
    # own servers its accounts name (network.sender_account_ports, network.account_ports).
    # Returns: The broker's last word ({"event": "exited", "returncode", "output"} or
    #   {"event": "refused", "reason"}) and the hosts:ports its way out reached.
    def jailed(self, argv: list[str], *, env: dict[str, str], ro: list[Path],
               rw: list[Path], chdir: Path, hosts: tuple[str, ...] = (),
               timeout_s: int = JAIL_S,
               ports: dict[str, tuple[int, ...]] | None = None) -> tuple[dict, list[str]]:
        from harness.entries import run as entry_run
        from harness.entries import way_out
        from harness.runtime import winsock_unix

        gate = (way_out.HostsGate(tuple(hosts), parent=self.tmp, record=self.record,
                                  entry_id=self.entry.id, services=ports)
                if hosts or ports else None)
        request = {"op": "launch", "entry": self.entry.id, "sender": True, "project": self.project,
                   "plan": {"argv": list(argv), "env": dict(env), "chdir": str(chdir),
                            "ro": [str(p) for p in ro], "rw": [str(p) for p in rw],
                            "hidden": [], "sealed": []},
                   "proxy_socket": entry_run._as_tmp(gate.path, self.tmp) if gate else "",
                   # (One on this computer's loopback is listened for in its jail.)
                   **(entry_run.service_request(ports, None) if ports else {}),
                   **({} if gate else {"no_way_out": True})}
        last: dict = {"event": "refused", "reason": "the entry broker did not start it"}
        try:
            with winsock_unix.unix_connect(self.broker_path) as s:
                s.settimeout(timeout_s)
                f = s.makefile("rb")
                s.sendall(json.dumps(request).encode() + b"\n")
                for line in iter(f.readline, b""):
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("event") in ("refused", "exited"):
                        last = msg
                        break
        except OSError as exc:
            last = {"event": "refused", "reason": f"its jail did not finish ({exc})"}
        finally:
            reached = sorted(set(gate.reached())) if gate else []
            if gate is not None:
                gate.close()
        if reached:
            # Its connections, recorded with the run's as its own hosts' are.
            hosts: dict[str, int] = {}
            for r in reached:
                hosts[r.rpartition(":")[0]] = hosts.get(r.rpartition(":")[0], 0) + 1
            self.emit({"event": "adapter_control", "control": "hosts_reached", "hosts": hosts,
                       "reason": ", ".join(f"{h} (its sender on this computer)"
                                           for h in sorted(hosts))})
        return last, reached


# Returns: {name: handler(request, ask) -> {"sent", "text"}} of the senders of ``entries``'
#   adapters (each one's sender.py), bound to the run's broker, private /tmp, a folder in its
#   scratch, events, way-out record and the run's own folders (``places``), ``more`` of what Context is
#   given; {} when none has any.
def for_run(entries, *, broker_path: str, tmp: Path, folder: Path, emit=None,
            record: Path | None = None,
            places: tuple[Path, ...] = (), **more) -> dict[str, Callable]:
    out: dict[str, Callable] = {}
    for entry in entries:
        if entry is None:
            continue
        if entry.custom:
            # (A custom entry's sender runs in a sandbox too: harness.custom_entries.confined.)
            from harness.custom_entries import confined

            def context_of(ask, _entry=entry) -> Context:
                return Context(_entry, ask=ask, broker_path=broker_path, tmp=tmp, folder=folder,
                               emit=emit, record=record, places=places, **more)

            for name, handler in confined.senders(entry, context_of).items():
                out.setdefault(name, handler)
            continue
        path = Path(entry.adapter_dir) / FILE
        if not path.is_file():
            continue
        spec = importlib.util.spec_from_file_location(
            f"haskap_sender_{entry.id.replace('-', '_')}", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for name, fn in dict(getattr(mod, "SENDERS", {}) or {}).items():

            def handler(req: dict, ask, _fn=fn, _entry=entry) -> dict:
                return _fn(req, Context(_entry, ask=ask, broker_path=broker_path, tmp=tmp,
                                        folder=folder, emit=emit, record=record,
                                        places=places, **more))

            out.setdefault(str(name), handler)
    return out


# Makes ``folder``, where a run's senders write (Context.folder), when one of its jail's writable
#   places ``rw`` holds it.
# Returns: What its jail may read and not change for it: the folder, or nothing.
def sealed(folder: Path, rw) -> tuple[Path, ...]:
    if not any(Path(folder).is_relative_to(p) for p in rw):
        return ()
    Path(folder).mkdir(parents=True, exist_ok=True)
    return (Path(folder),)


# Removes ``folder`` (a send's work folder), whatever is in it.
def done(folder: Path) -> None:
    file_lock.rmtree(folder, ignore_errors=True)
