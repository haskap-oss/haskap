# adapters/_shared/injail/grant_guard.py
# Purpose: Keeps the run's grant token in the agent's own process (its model client) and away
#   from every program it starts, for an entry whose program Haskap's Python shim runs inside
#   that process (install(), called first thing by the shim):
#   * the process is made non-dumpable (confine.not_dumpable), so no other process of the
#     jail can read its /proc environ or memory; on Windows its access list names no process
#     of the AppContainer (confine.protect_process), so none can open it to read either;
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
#     os.fork) that runs code of the model's is confined the same way and forgets them;
#   * with ``observable=True``, on Windows the other processes of the AppContainer may still
#     wait for it, ask about it and end it, never read it (confine.protect_process
#     ``observable``): for a program whose worker watches it by its id (browser-use's REPL
#     worker, which exits at once when it cannot open its parent to wait for it).
#   install() returns what applied, for the shim's record.
#   On Windows (sys.platform == "win32"), where the jail is Windows' sandbox (an AppContainer)
#   and neither Landlock nor /proc exists: the grant is still read in-process only and kept from
#   every program it starts, but no program is given a preexec_fn (Windows' Popen refuses one);
#   a worker its multiprocessing spawns (AIDE's interpreter's; there is no fork there) is given
#   its pipes by the process in place of opening it to take them, so that one is closed too;
#   and an environment it gives a program has each value that is exactly ${HASKAP_MCP_<n>_<i>}
#   (on Windows) or ${HASKAP_OWN_SEARCH} (the grant of Haskap's web tools)
#   filled from its own (own_values: Haskap's MCP servers' values, which the jail rewrites
#   in an environment but never in a file, as gemini_cli_adapter.runner.windows_servers names
#   them; Kimi CLI's MCP servers on Windows).
#   check_shell_lines(), for a program whose own shell mode runs a typed line with no hook
#   (an interactive Kimi CLI): its asyncio shell lines through Haskap's checked shell.
#   hand_on(), for a program whose own worker processes need the grant (Kimi CLI's web server,
#   whose sessions each run in a worker of its own): a worker it starts as `python -m MODULE`
#   is started under the same guard instead (grant_run.py), given the grant; every other
#   program it starts still runs without it.
#   confine_others(), for a program whose own processes hand the grant to one another (Hermes
#   Agent's chat, gateway and workers): every program one of them starts without the grant is
#   confined the same way; one started with it (its own next process) is not.
# Used by: the shims of entries whose program runs in Haskap's Python process (adapters/
#   <id>_adapter/shim/*.py: mini-swe-agent, OpenHands, AIDE, BambooAI, browser-use,
#   ShinkaEvolve, GPT Researcher, Pynguin, VideoLingo, and
#   others), with adapters/_shared/injail on their sys.path; confine_others() by
#   adapters/hermes_agent_adapter/startup/sitecustomize.py. Standard library only.

from __future__ import annotations

import os
import re
import subprocess
import sys

# Its own folder (for confine.py), last: what the program finds first stays its own.
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import confine

_INSTALLED: dict = {}
# The variables install() holds ({name: value}) and the worker modules hand_on() names.
_HELD: dict = {}
_HAND_ON: dict = {}
# Whether a child can run code before its program (a preexec_fn): not on Windows, where
# Popen refuses one (protect_process keeps the grant holder unreadable there instead).
_PREEXEC = sys.platform != "win32"
GRANT_RUN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "grant_run.py")
# A value of a program's environment filled from this process's (own_values).
_MCP_VALUE = re.compile(r"\$\{(HASKAP_MCP_[0-9]+_[0-9]+|HASKAP_OWN_SEARCH)\}")
_MCP_NAME = re.compile(r"HASKAP_MCP_[0-9]+_[0-9]+")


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


# Installs the guard (see the header) once per process; ``forked`` and ``observable`` as there.
# Returns: {"dumpable": bool, "held": [names], "landlock": ABI or 0}.
def install(*, forked: bool = False, observable: bool = False) -> dict:
    if _INSTALLED:
        return dict(_INSTALLED)
    names = confine.client_only()
    if sys.platform == "win32":
        # Its multiprocessing's children (spawned: Windows has no fork) then never open it,
        # which protect_process closes to them as to every other process of the jail.
        _spawn_unopened()
    dumpable_off = confine.not_dumpable(observable)
    held = {n: os.environ[n] for n in names if n in os.environ}
    for n in held:
        del os.environ[n]  # unsetenv: no child started with env=None inherits it
    if held:
        guarded = object.__new__(_Held)
        guarded.__dict__.update(os.environ.__dict__)
        guarded.__dict__["_held"] = held
        os.environ = guarded  # noqa: B003 (its variables are unset above, one by one)
    child = confine.prepared()
    _HELD.update(held)
    _patch_popen(child, set(names))
    _patch_system()
    _no_uvloop()
    if forked:
        def after_fork() -> None:
            child()
            if isinstance(os.environ, _Held):
                os.environ.forget()

        if hasattr(os, "register_at_fork"):
            os.register_at_fork(after_in_child=after_fork)
    elif dumpable_off and hasattr(os, "register_at_fork"):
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
#   ``also`` names variables that hold a grant of the program's own beside those: on Windows, where
#   a program other than Python that holds one cannot run (harness.platform.windows.windows_private closes
#   it, and one of .NET then stops), they and the values of Haskap's MCP servers (HASKAP_MCP_<n>_<i>)
#   are taken out of the environment of every program started without the grant.
def confine_others(also: tuple[str, ...] = ()) -> dict:
    if _INSTALLED:
        return dict(_INSTALLED)
    names = frozenset(confine.client_only())
    child = confine.prepared()
    init = subprocess.Popen.__init__
    if not _PREEXEC and any(n in os.environ for n in names):
        # Windows: a process of its own holding the grant cannot be opened by any other
        # process of the AppContainer (confine.protect_process), what the domain below does.
        confine.protect_process()

    def guarded_init(self, *args, **kw):
        env = args[10] if len(args) > 10 else kw.get("env")
        given = os.environ if env is None else env
        if not _PREEXEC and len(args) <= 10 and not any(n in given for n in names):
            kw["env"] = {k: v for k, v in dict(given).items()
                         if k not in also and not _MCP_NAME.fullmatch(k)}
        if len(args) < 7 and not any(n in given for n in names) and _PREEXEC:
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
    _no_uvloop()
    version = 0 if getattr(child, "unconfined", False) else confine.abi()
    _INSTALLED.update(landlock=version, held=sorted(names))
    return dict(_INSTALLED)


# Sends every command line the program runs through asyncio.create_subprocess_shell to
# ``checked`` (Haskap's checked shell, which checks the line before it runs it: `checked -c
# LINE`, with the call's own options) in place of /bin/sh, but a call made from one of the
# modules ``exempt`` names (a program's own hook runner, whose hooks are Haskap's): an
# interactive Kimi CLI's shell mode runs a line a person types (or an orchestrator types into
# its pane) with no hook of its own, so it is checked there. The caller is told by the module of
# the frame that calls (code the model writes never runs in this process). Fails closed: a
# call from any other module is checked.
def check_shell_lines(checked: str, exempt: tuple[str, ...] = ()) -> None:
    import asyncio
    import asyncio.subprocess as aio_subprocess

    shell, run = asyncio.create_subprocess_shell, asyncio.create_subprocess_exec

    def create_subprocess_shell(cmd, *args, **kw):
        caller = sys._getframe(1).f_globals.get("__name__", "")
        if caller in exempt:
            return shell(cmd, *args, **kw)
        line = os.fsdecode(cmd) if isinstance(cmd, bytes) else str(cmd)
        return run(checked, "-c", line, *args, **kw)

    asyncio.create_subprocess_shell = create_subprocess_shell
    aio_subprocess.create_subprocess_shell = create_subprocess_shell
    _INSTALLED["checked_shell"] = checked


# For a program whose own worker processes read the grant themselves (Kimi CLI's web server:
# each session's worker, `sys.executable -m kimi_cli.web.runner.worker SESSION`, runs its agent
# and its model client): every program it starts as `sys.executable -m MODULE ...` with MODULE
# in ``workers`` ({MODULE: SCRIPT}) is started as `sys.executable grant_run.py SCRIPT ...`
# instead (SCRIPT: Haskap's script that runs MODULE, or MODULE itself), given the variables
# this guard holds, so it runs under the same guard: non-dumpable, the grant read in its own
# process only and kept from every program it starts, each in a Landlock domain of its own.
# It is itself started in a Landlock domain of its own (as every program this process starts),
# so no program another worker starts can read it. Only a launch of exactly this Python with
# -m and a module named here is handed on; any other keeps none of the grant.
# uvloop is made unimportable in this process: an event loop of uvloop's (uvicorn's choice when
# it is installed, as for Kimi CLI's web server) starts its subprocesses through libuv, never
# through subprocess.Popen, so neither this hand-on nor the guard's confinement would apply to
# them; asyncio's own loop (uvicorn's choice without uvloop) starts them through Popen.
# Errors: RuntimeError before install().
def hand_on(workers: dict) -> None:
    if not _INSTALLED:
        raise RuntimeError("hand_on() needs install() first")
    _no_uvloop()
    _HAND_ON.update({str(k): str(v) for k, v in workers.items()})
    _INSTALLED["hand_on"] = sorted(_HAND_ON)


# Makes uvloop unimportable in this process: an event loop of uvloop's (uvicorn's choice when
# it is installed: Kimi CLI's web server, any guarded program serving with uvicorn) starts its
# subprocesses through libuv, never through subprocess.Popen, so the guard's confinement and
# grant stripping would not apply to them; asyncio's own loop starts them through Popen.
def _no_uvloop() -> None:
    sys.modules["uvloop"] = None  # `import uvloop` now raises ImportError


# Windows: makes each child multiprocessing spawns (its start method there, as Windows has no
# fork) start without opening this process, which a child does to copy its handles from it
# (PROCESS_DUP_HANDLE, as good as reading it) and which protect_process refuses it: the pipe a
# child reads its process object from is inherited by it alone (PROC_THREAD_ATTRIBUTE_HANDLE_
# LIST) in place of copied from here by the child, and a pipe connection pickled for it (a
# Queue's) is copied into it by this process, through the handle that started it, in place of
# taken from here by the child. Each child has no handle to this process then
# (multiprocessing.parent_process() cannot wait for it); otherwise it runs as one started as
# Python starts it, its environment the same.
def _spawn_unopened() -> None:
    import _winapi
    import msvcrt
    from multiprocessing import context, popen_spawn_win32, reduction, spawn, util

    # multiprocessing's Popen.__init__ for Windows (popen_spawn_win32), as Python 3.12 has it
    # but for how the child gets its pipe (above).
    def start(self, process_obj):
        prep_data = spawn.get_preparation_data(process_obj._name)
        rhandle, whandle = _winapi.CreatePipe(None, 0)
        wfd = msvcrt.open_osfhandle(whandle, 0)
        cmd = spawn.get_command_line(pipe_handle=rhandle)
        python_exe = spawn.get_executable()
        env = None
        if popen_spawn_win32.WINENV and popen_spawn_win32._path_eq(python_exe, sys.executable):
            cmd[0] = python_exe = sys._base_executable
            env = os.environ.copy()
            env["__PYVENV_LAUNCHER__"] = sys.executable
        cmd = " ".join(f"\"{x}\"" for x in cmd)
        with open(wfd, "wb", closefd=True) as to_child:
            try:
                os.set_handle_inheritable(rhandle, True)
                try:
                    info = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [rhandle]})
                    hp, ht, pid, _tid = _winapi.CreateProcess(python_exe, cmd, None, None, True,
                                                              0, env, None, info)
                finally:
                    os.set_handle_inheritable(rhandle, False)
                _winapi.CloseHandle(ht)
            except BaseException:
                _winapi.CloseHandle(rhandle)
                raise
            self.pid = pid
            self.returncode = None
            self._handle = hp
            self.sentinel = int(hp)
            self.finalizer = util.Finalize(self, popen_spawn_win32._close_handles,
                                           (self.sentinel, int(rhandle)))
            context.set_spawning_popen(self)
            try:
                reduction.dump(prep_data, to_child)
                reduction.dump(process_obj, to_child)
            finally:
                context.set_spawning_popen(None)

    given = reduction.DupHandle.__init__

    # reduction.DupHandle.__init__: a handle for the child being spawned is copied into it, one
    # for this process copied through its own handle to itself; any other as Python does.
    def dup(self, handle, access, pid=None):
        popen = context.get_spawning_popen()
        if pid is None and getattr(popen, "_handle", None) is not None:
            # For the child being spawned: into it.
            into, pid = int(popen._handle), popen.pid
        elif pid is None or pid == os.getpid():
            # Into this process itself (its own handle to itself, never opened by its id).
            into, pid = _winapi.GetCurrentProcess(), os.getpid()
        else:
            given(self, handle, access, pid)
            return
        self._handle = _winapi.DuplicateHandle(_winapi.GetCurrentProcess(), handle, into,
                                               access, False, 0)
        self._access = access
        self._pid = pid

    popen_spawn_win32.Popen.__init__ = start
    reduction.DupHandle.__init__ = dup


# Returns: (argv, env) for a launch of ``argv`` with ``env`` (None: this process's) when it
#   starts a worker hand_on() names; None otherwise.
def _handed_on(argv, env):
    if not _HAND_ON or isinstance(argv, (str, bytes)):
        return None
    try:
        a = [os.fsdecode(x) for x in argv]
    except TypeError:
        return None
    if len(a) < 3 or a[0] != sys.executable or a[1] != "-m" or a[2] not in _HAND_ON:
        return None
    given = dict(os.environ if env is None else env)
    return ([a[0], GRANT_RUN, _HAND_ON[a[2]], *a[3:]], {**given, **_HELD})


# Returns: ``env`` with each value that is exactly ${HASKAP_MCP_<n>_<i>} (Windows) or
#   ${HASKAP_OWN_SEARCH} (elsewhere: the search grant of Haskap's web tools' server, which the
#   program's settings name) filled from this process's environment (left as it is when that
#   names none).
def own_values(env: dict) -> dict:
    out = {}
    for k, v in env.items():
        m = _MCP_VALUE.fullmatch(str(v))
        out[k] = os.environ.get(m.group(1), v) if m else v
    return out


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
        handed = _handed_on(args[0] if args else kw.get("args"), env) \
            if len(args) <= 1 and "executable" not in kw else None
        if handed is not None:
            # A worker of its own, given the grant under the same guard (hand_on).
            argv, kw["env"] = handed
            args = (argv, *args[1:]) if args else ()
            if not args:
                kw["args"] = argv
        elif env is not None:
            kw["env"] = own_values({k: v for k, v in dict(env).items() if k not in names})
        if len(args) < 7 and _PREEXEC:  # preexec_fn given by keyword, or not at all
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
