# adapters/mini_swe_agent_adapter/shim/haskap_mswea_env.py
# Purpose: The environment class mini-swe-agent is told to use (its documented
#   --environment-class option, a dotted path it imports): its own local environment, with
#   every command first checked by Haskap's supervisor (risk_client). A refused command is not
#   run; the agent is told why in the command's output, as mini-swe-agent shows any output.
#   Imported into mini-swe-agent's own process, it installs Haskap's grant guard there
#   (adapters/_shared/injail/grant_guard.py): the process non-dumpable, the variables
#   HASKAP_CLIENT_ONLY names (the run's grant token, which only its model client reads) kept
#   out of every command's environment, and every command in a Landlock domain of its own, so
#   none can read the token from the process's environment or memory either. Its docker
#   environment (CheckedDockerEnvironment, its benchmarks' containers on Haskap's container
#   daemon) is checked the same way: each command before `docker exec` runs it.
#   On Windows its local environment's commands (bash commands, which it runs with shell=True:
#   cmd.exe there) run in the pinned BusyBox's sh that its runner names (HASKAP_SH), as the
#   commands of Haskap's own workspace do.
# Used by: adapters/mini_swe_agent_adapter/runner.py (put on PYTHONPATH inside the jail).
#   Runs under the entry's own Python; imports mini-swe-agent and the standard-library
#   risk_client and grant_guard only.

from __future__ import annotations

import os
import subprocess
import sys

import grant_guard
from minisweagent.environments import local as _local
from minisweagent.environments.docker import DockerEnvironment
from minisweagent.environments.local import LocalEnvironment
from risk_client import ask

GUARD = grant_guard.install()
# Windows: the sh its commands run in (HASKAP_SH, BusyBox's: see the header).
SH_ENV = "HASKAP_SH"


# Windows: its local environment's _run (a command, its folder, environment and timeout) with the
# command given to BusyBox's sh -c, as /bin/sh runs it on Linux and macOS (shell=True runs
# cmd.exe there), its output and status as _run gives them; on its timeout the sh is ended.
def _run_in_sh(command: str, cwd: str, env: dict, timeout: int) -> subprocess.CompletedProcess:
    sh = os.environ.get(SH_ENV, "")
    if not sh:
        raise RuntimeError("its commands' sh (BusyBox's) was not given")
    process = subprocess.Popen([sh, "sh", "-c", command], text=True, cwd=cwd, env=env,
                               encoding="utf-8", errors="replace", stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    try:
        stdout, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, _ = process.communicate()
        raise subprocess.TimeoutExpired(command, timeout, output=stdout) from None
    return subprocess.CompletedProcess(command, process.returncode, stdout=stdout)


if sys.platform == "win32":
    _local._run = _run_in_sh


# Returns: What mini-swe-agent is told for a command Haskap's check refused (its output), or
#   None when it is allowed.
def _refused(command: str, cwd: str) -> dict | None:
    allowed, reason = ask(command, cwd)
    if allowed:
        return None
    return {"output": "Haskap's safety check did not allow this command, so it was "
                      f"not run: {reason}", "returncode": 1,
            "exception_info": "refused by Haskap's safety check"}


class CheckedEnvironment(LocalEnvironment):

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        refused = _refused(str(action.get("command", "")), cwd or self.config.cwd)
        if refused is not None:
            return refused
        return super().execute(action, cwd, timeout=timeout)


# Its docker environment (minisweagent.environments.docker), each command checked before it
# runs in the instance's container; a configuration's forward_env (variables of this process given to
# every command there) never gives the run's grant or an account's key.
class CheckedDockerEnvironment(DockerEnvironment):

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        kept = {n.strip() for n in os.environ.get("HASKAP_CLIENT_ONLY", "").split(",")}
        kept.update(GUARD["held"])
        self.config.forward_env = [n for n in self.config.forward_env if n not in kept]

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        refused = _refused(str(action.get("command", "")), cwd or self.config.cwd)
        if refused is not None:
            return refused
        return super().execute(action, cwd, timeout=timeout)
