# adapters/pr_agent_adapter/shim/gitea/giteapy/rest.py
# Purpose: The error a refused or failed request to a Gitea server raises, under the name pr-agent
#   catches it by.
# Used by: adapters/pr_agent_adapter/shim/gitea/giteapy/__init__.py, and pr-agent's own Gitea
#   provider (from giteapy.rest import ApiException).

from __future__ import annotations


# A request the server did not answer with success: its status, reason, body and headers.
class ApiException(Exception):
    def __init__(self, status=None, reason=None, body=None, headers=None) -> None:
        super().__init__(reason)
        self.status, self.reason, self.body, self.headers = status, reason, body, headers

    def __str__(self) -> str:
        return f"({self.status})\nReason: {self.reason}\n" + (
            f"HTTP response body: {self.body}\n" if self.body else "")
