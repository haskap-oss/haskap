# adapters/_shared/injail/grant_guard.py
# Purpose: Keeps the run's grant token in the agent's own process (its model client) and away
#   from every program it starts, for an entry whose program Haskap's Python shim runs inside
#   that process (install(), called first thing by the shim):
#   * the process is made non-dumpable (confine.not_dumpable), so no other process of the
#     jail can read its /proc environ or memory;
#   * the variables HASKAP_CLIENT_ONLY names are taken out of the process environment that
#     children inherit (unsetenv) yet still read in-process by its model client: os.environ
#     becomes a mapping that answers them from memory, never lists or copies them, so neither
#     a child started with env=None nor one given a copy of os.environ has them;
#   * every subprocess.Popen (subprocess.run, asyncio's subprocesses, os.popen, and os.system,
#     which is made to go through it) is started without them in an explicit env and in a
#     Landlock domain of its own (confine.prepared), dumpable again for the program it runs
#     (for the exec check), so it cannot read another process's environment or memory
#     through /proc either;
#   * with ``forked=True``, a child made by fork alone (multiprocessing's fork start method,
#     os.fork) that runs code of the model's is confined the same way and forgets them.
#   install() returns what applied, for the shim's record.
#   confine_others(), for a program whose own processes hand the grant to one another (Hermes
#   Agent's chat, gateway and workers): every program one of them starts without the grant is
#   confined the same way; one started with it (its own next process) is not.
# Used by: the shims of entries whose program runs in Haskap's Python process (adapters/
#   <id>_adapter/shim/*.py: mini-swe-agent, OpenHands, AIDE, BambooAI, browser-use,
#   ShinkaEvolve, GPT Researcher, MoneyPrinterTurbo, Podcastfy, Pynguin, VideoLingo, and
#   others), with adapters/_shared/injail on their sys.path; confine_others() by
#   adapters/hermes_agent_adapter/startup/sitecustomize.py. Standard library only.

from __future__ import annotations

import os
import subprocess
import sys

# Its own folder (for confine.py), last: what the program finds first stays its own.
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import confine

_INSTALLED: dict = {}


class _Held(type(os.environ)):
    """os.environ whose held variables are read in this process only (see the header)."""

    def __getitem__(self, key):
        try:
            return super().__getitem__(key)
        except KeyError:
            held = self.__dict__.get("_held") or {}
            if key in held:
                return held[key]
            raise

    def forget(self) -> None:
        self.__dict__["_held"] = {}


# Installs the guard (see the header) once per process. Returns: {"dumpable": bool,
#   "held": [names], "landlock": ABI or 0}.
def install(*, forked: bool = False) -> dict:
    if _INSTALLED:
        return dict(_INSTALLED)
    names = confine.client_only()
    dumpable_off = confine.not_dumpable()
    held = {n: os.environ[n] for n in names if n in os.environ}
    for n in held:
        del os.environ[n]  # unsetenv: no child started with env=None inherits it
    if held:
        guarded = object.__new__(_Held)
        guarded.__dict__.update(os.environ.__dict__)
        guarded.__dict__["_held"] = held
        os.environ = guarded  # noqa: B003 - the same environment, held names answered
    child = confine.prepared()
    _patch_popen(child, set(names))
    _patch_system()
    if forked:
        def after_fork() -> None:
            child()
            if isinstance(os.environ, _Held):
                os.environ.forget()

        os.register_at_fork(after_in_child=after_fork)
    elif dumpable_off:
        # A child made by fork alone is dumpable again (it may exec a program the exec check
        # must read); it is not confined, as it runs this program's own code.
        os.register_at_fork(after_in_child=confine.dumpable_again)
    version = 0 if getattr(child, "unconfined", False) else confine.abi()
    _INSTALLED.update(dumpable=dumpable_off, held=sorted(held), landlock=version)
    return dict(_INSTALLED)


# For a program whose own processes start one another with the grant (Hermes Agent's chat, its
# gateway and its workers, each reading it from its own environment): installs, once per
# process, a subprocess.Popen that starts every program given an environment without the
# variables HASKAP_CLIENT_ONLY names (those running a command, code of its model's, a server
# of Haskap's) in a Landlock domain of its own (confine.prepared), while one given them (the
# program's own next process) starts as it would. So no process holding the grant is in a
# domain below one that does not: none of those can read a holder's /proc environ or memory,
# and the program's own processes keep reading one another's as they do.
# Returns: {"landlock": ABI or 0, "held": [names]}.
def confine_others() -> dict:
    if _INSTALLED:
        return dict(_INSTALLED)
    names = frozenset(confine.client_only())
    child = confine.prepared()
    init = subprocess.Popen.__init__

    def guarded_init(self, *args, **kw):
        env = args[10] if len(args) > 10 else kw.get("env")
        given = os.environ if env is None else env
        if len(args) < 7 and not any(n in given for n in names):
            own = kw.get("preexec_fn")
            if own is None:
                kw["preexec_fn"] = child
            else:
                def both():
                    child()
                    own()
                kw["preexec_fn"] = both
        init(self, *args, **kw)

    subprocess.Popen.__init__ = guarded_init
    version = 0 if getattr(child, "unconfined", False) else confine.abi()
    _INSTALLED.update(landlock=version, held=sorted(names))
    return dict(_INSTALLED)


# os.system as subprocess runs a shell (so its command is started as every other one is),
# returning the wait status os.system gives.
def _patch_system() -> None:
    def system(command):
        p = subprocess.Popen(command, shell=True)
        rc = p.wait()
        return rc << 8 if rc >= 0 else -rc

    os.system = system


def _patch_popen(child, names: set) -> None:
    init = subprocess.Popen.__init__

    def guarded_init(self, *args, **kw):
        env = kw.get("env")
        if env is not None:
            kw["env"] = {k: v for k, v in dict(env).items() if k not in names}
        if len(args) < 7:  # preexec_fn given by keyword, or not at all
            own = kw.get("preexec_fn")
            if own is None:
                kw["preexec_fn"] = child
            else:
                def both():
                    child()
                    own()
                kw["preexec_fn"] = both
        init(self, *args, **kw)

    subprocess.Popen.__init__ = guarded_init
