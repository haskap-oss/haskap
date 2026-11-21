# adapters/mini_swe_agent_adapter/shim/haskap_mswea_env.py
# Purpose: The environment class mini-swe-agent is told to use (its documented
#   --environment-class option, a dotted path it imports): its own local environment, with
#   every command first checked by Haskap's supervisor (risk_client). A refused command is not
#   run; the agent is told why in the command's output, as mini-swe-agent shows any output.
#   Imported into mini-swe-agent's own process, it installs Haskap's grant guard there
#   (adapters/_shared/injail/grant_guard.py): the process non-dumpable, the variables
#   HASKAP_CLIENT_ONLY names (the run's grant token, which only its model client reads) kept
#   out of every command's environment, and every command in a Landlock domain of its own, so
#   none can read the token from the process's environment or memory either.
# Used by: adapters/mini_swe_agent_adapter/runner.py (put on PYTHONPATH inside the jail).
#   Runs under the entry's own Python; imports mini-swe-agent and the standard-library
#   risk_client and grant_guard only.

from __future__ import annotations

import grant_guard
from minisweagent.environments.local import LocalEnvironment
from risk_client import ask

GUARD = grant_guard.install()


class CheckedEnvironment(LocalEnvironment):

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        command = str(action.get("command", ""))
        allowed, reason = ask(command, cwd or self.config.cwd)
        if not allowed:
            return {"output": "Haskap's safety check did not allow this command, so it was "
                              f"not run: {reason}", "returncode": 1,
                    "exception_info": "refused by Haskap's safety check"}
        return super().execute(action, cwd, timeout=timeout)
