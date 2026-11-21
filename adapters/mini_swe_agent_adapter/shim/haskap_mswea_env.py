# adapters/mini_swe_agent_adapter/shim/haskap_mswea_env.py
# Purpose: The environment class mini-swe-agent is told to use (its documented
#   --environment-class option, a dotted path it imports): its own local environment, with
#   every command first checked by Haskap's supervisor (risk_client). A refused command is not
#   run; the agent is told why in the command's output, as mini-swe-agent shows any output.
#   An allowed command runs without the variables HASKAP_CLIENT_ONLY names (the run's grant
#   token, which only its model client reads): its local environment gives a command the
#   process's whole environment, so they are taken out of it while the command runs and put
#   back after (one command at a time, between model requests).
# Used by: adapters/mini_swe_agent_adapter/runner.py (put on PYTHONPATH inside the jail).
#   Runs under the entry's own Python; imports mini-swe-agent and the standard-library
#   risk_client only.

from __future__ import annotations

import os

from minisweagent.environments.local import LocalEnvironment
from risk_client import ask


# Returns: The variables HASKAP_CLIENT_ONLY names (comma-separated).
def client_only() -> tuple[str, ...]:
    return tuple(n.strip() for n in os.environ.get("HASKAP_CLIENT_ONLY", "").split(",")
                 if n.strip())


class CheckedEnvironment(LocalEnvironment):

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        command = str(action.get("command", ""))
        allowed, reason = ask(command, cwd or self.config.cwd)
        if not allowed:
            return {"output": "Haskap's safety check did not allow this command, so it was "
                              f"not run: {reason}", "returncode": 1,
                    "exception_info": "refused by Haskap's safety check"}
        held = {n: os.environ.pop(n) for n in client_only() if n in os.environ}
        try:
            return super().execute(action, cwd, timeout=timeout)
        finally:
            os.environ.update(held)
