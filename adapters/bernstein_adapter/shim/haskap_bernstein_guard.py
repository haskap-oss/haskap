# adapters/bernstein_adapter/shim/haskap_bernstein_guard.py
# Purpose: What holds for every program Bernstein's own processes start in a run of its whole
#   orchestration (`bernstein run` and what it starts: its task server, its orchestrator, one
#   worker per agent; haskap_bernstein_run.py). Each of them is a Python process that hands its
#   environment to the next, so this is installed in each as it starts (sitecustomize.py), and
#   decides by what is started:
#   * Bernstein's own next process (its orchestrator, its workers) starts as it asks, under these
#     same rules whatever environment it is given; its task server, which needs none, starts without
#     it and confined, and opens on Bernstein's own web page (haskap_bernstein_server.py);
#   * an agent (a wrapper in the folder HASKAP_BERNSTEIN_AGENTS names) starts as it asks: the
#     wrapper gives it its own controls;
#   * git, the programs that only look at the computer (LOOKS) and the readers of its agents'
#     output Bernstein writes itself (`python -c`) start without the grant, in a
#     Landlock domain of their own, git with no hook, file watcher or signing of the project's;
#   * anything else (the person's tests and quality gates, a completion signal the manager
#     wrote, a plan's own commands) is shown to Haskap's safety check first, then starts the
#     same way; one that is refused does not run and says why.
#   Where its git is about to hide what Bernstein wrote for an agent, to take that away or to merge the agent's branch,
#   what is the agent's in it is kept first (haskap_bernstein_own.py).
# Used by: adapters/bernstein_adapter/shim/sitecustomize.py.

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import threading
from pathlib import Path

import haskap_bernstein_own as own

AGENTS = "HASKAP_BERNSTEIN_AGENTS"
# What an agent's wrapper needs of its environment, which Bernstein filters: the run's grant (the
# wrapper keeps it from every command) and where the jail has Haskap's own services.
FOR_AGENTS = ("HASKAP_HOST_GRANT", "HASKAP_RISK_SOCKET", "HASKAP_METER_SOCKET",
              "HASKAP_SIGNIN_SOCKET", "HASKAP_SKILLS_SOCKET", "HASKAP_PROXY_ADDR")
# What this needs in each of Bernstein's processes, whatever Bernstein gives one.
CARRIED = (AGENTS, "HASKAP_INJAIL", "HASKAP_CLIENT_ONLY", "PYTHONPATH", *FOR_AGENTS)
SERVER_APP = "bernstein.core.server:app"
OUR_APP = "haskap_bernstein_server:app"
LOOKS = frozenset({"ps", "pgrep", "uname", "which", "lsof", "nproc", "hostname", "free", "df",
                   "sw_vers", "sysctl", "tty", "stty", "tput", "ss", "netstat", "nvidia-smi"})
# Settings of git's no configuration of the project's overrides (GIT_CONFIG_COUNT).
GIT = (("core.hooksPath", "/dev/null"), ("core.fsmonitor", "false"), ("commit.gpgsign", "false"),
       ("tag.gpgsign", "false"))


# Returns: The words of the command ``args`` as Popen was given them, and whether a shell reads
#   them.
def words_of(args, shell: bool) -> tuple[list[str], bool]:
    if isinstance(args, (str, bytes, os.PathLike)):
        args = [args]
    return [os.fsdecode(a) for a in args], bool(shell)


# Returns: What ``words`` is: "own" (Bernstein's next process), "server", "agent", "git",
#   "looks" or "other". ``agents``: the folder of its agents' wrappers.
def kind_of(words: list[str], shell: bool, agents: str) -> str:
    if shell or not words:
        return "other"
    name = os.path.basename(words[0])
    if words[0] == sys.executable and words[1:2] == ["-c"]:
        return "looks"
    if name.startswith("python") and "-m" in words[1:3]:
        at = words.index("-m")
        module = words[at + 1] if len(words) > at + 1 else ""
        if module == "uvicorn" and any(w in (SERVER_APP, OUR_APP) for w in words):
            return "server"
        if module == "bernstein" or module.startswith("bernstein."):
            return "server" if words[at + 2:at + 3] == ["serve"] else "own"
    found = words[0] if os.sep in words[0] else next(
        (p for d in os.environ.get("PATH", "").split(os.pathsep)
         if os.access(p := os.path.join(d, name), os.X_OK)), "")
    if agents and found and os.path.dirname(os.path.abspath(found)) == os.path.abspath(agents):
        # (Its own command line, beside them, is started as Bernstein's next process.)
        return "own" if name == "bernstein" else "agent"
    return "git" if name == "git" else "looks" if name in LOOKS else "other"


# Returns: ``env`` with git's settings GIT, over any configuration of the project's.
def with_git(env: dict) -> dict:
    out, n = dict(env), int(env.get("GIT_CONFIG_COUNT") or 0)
    for i, (key, value) in enumerate(GIT, n):
        out[f"GIT_CONFIG_KEY_{i}"], out[f"GIT_CONFIG_VALUE_{i}"] = key, value
    out["GIT_CONFIG_COUNT"] = str(n + len(GIT))
    return out


_KEEPING = threading.local()


# Keeps what is an agent's own of the files Bernstein writes for it, before git does ``words`` in ``cwd``.
def keep(words: list[str], cwd: Path) -> None:
    if getattr(_KEEPING, "on", False):
        return
    _KEEPING.on = True
    try:
        in_worktree = cwd.parent.parts[-2:] == tuple(own.WORKTREES.split("/"))
        if "merge" in words and words[-1].startswith(own.BRANCHES):
            if (cwd / own.WORKTREES / words[-1].removeprefix(own.BRANCHES) / ".git").is_file():
                own.settled(cwd, words[-1])
        elif in_worktree and own.ORDERS in words and "--skip-worktree" in words:
            own.written(cwd)
        elif in_worktree and own.ORDERS in words and ("--no-skip-worktree" in words or "checkout" in words):
            own.settled(cwd.parents[2], own.BRANCHES + cwd.name)
            if "checkout" in words:
                own.restored(cwd)
        elif words[1:3] == ["worktree", "remove"]:
            at = Path(os.path.abspath(cwd / words[-1]))
            if at.parent == cwd / own.WORKTREES and (at / ".git").is_file():
                cwd = at
                own.leaving(at)
    except Exception as exc:  # noqa: BLE001 - Bernstein's own work goes on, and the person is told
        own.aside(cwd / own.WORKTREES / words[-1].removeprefix(own.BRANCHES) if "merge" in words else cwd, exc)
    finally:
        _KEEPING.on = False


# Has every program this process starts go by the rules above.
def install() -> None:
    import confine
    import risk_client

    names = confine.client_only()
    child = confine.prepared()
    agents = os.environ.get(AGENTS, "")
    begin = subprocess.Popen.__init__

    # Popen's own, with ``args`` and ``env`` as the rules give them. (Its arguments may be given
    # by position: Bernstein gives only the first so.)
    def started(self, args, *more, **kw):
        words, shell = words_of(args, kw.get("shell", False))
        kind = kind_of(words, shell, agents)
        env = {os.fsdecode(k): os.fsdecode(v)
               for k, v in (os.environ if kw.get("env") is None else kw["env"]).items()}
        if kind == "own":
            env.update({k: os.environ[k] for k in CARRIED if k in os.environ})
            return begin(self, args, *more, **{**kw, "env": env})
        if kind == "agent":
            # (Its own programs go by its own controls, not these.)
            env.pop(AGENTS, None)
            env.update({k: os.environ[k] for k in FOR_AGENTS if k in os.environ})
            return begin(self, args, *more, **{**kw, "env": env})
        for name in names:
            env.pop(name, None)
        if kind == "git":
            keep(words, Path(os.fsdecode(kw.get("cwd") or os.getcwd())))
            env = with_git(env)
        elif kind == "server":
            args = [OUR_APP if w == SERVER_APP else w for w in words]
        elif kind == "other":
            line = words[0] if shell and len(words) == 1 else shlex.join(words)
            cwd = os.fsdecode(kw.get("cwd") or os.getcwd())
            ok, why = risk_client.ask(line, cwd)
            if not ok:
                said = f"Haskap's safety check did not allow it: {why}"
                args = ["/bin/sh", "-c", 'echo "$0" >&2; exit 126', said]
                kw = {**kw, "shell": False, "executable": None}
        asked = kw.get("preexec_fn")

        def before() -> None:
            if asked is not None:
                asked()
            child()

        return begin(self, args, *more, **{**kw, "env": env, "preexec_fn": before})

    subprocess.Popen.__init__ = started


if __name__ == "__main__":
    sys.exit("this file is installed by sitecustomize.py")
