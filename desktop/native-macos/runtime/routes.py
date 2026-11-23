"""Native conversation endpoints on the real authenticated Haskap server.

These endpoints do not launch Haskap's Linux agent engine or grant access to
repository tools. Native conversation execution is a separate, tool-free path.

The same extension makes the shared API speak for the Mac: answers from the
setup, sign-in, provider, installation and capability routes have their
Linux-only instructions (``./setup.sh ...``, "the execution computer",
Landlock/bubblewrap) replaced through ``harness.ui.platform_text``, and the
page gets the same wording table, so the byte-identical frontend can say the
Mac thing. Conversation and run records are never rewritten.
"""
from __future__ import annotations

import hashlib
from urllib.parse import urlparse

# API answers whose messages are Haskap's own setup/sign-in/capability text.
# Conversation, run-record, library and file answers are deliberately absent:
# what a person or an agent wrote is never rewritten.
LOCALIZED_PREFIXES = (
    "/api/auth/", "/api/setup", "/api/providers", "/api/subscriptions/", "/api/install",
    "/api/system/checks", "/api/machines", "/api/agent-profiles", "/api/agent-settings",
    "/api/custom/", "/api/attachments", "/api/stack/check", "/api/workflow/check",
    "/api/profile-defaults", "/api/planner", "/api/github",
    "/api/web-search", "/api/catalog/refresh", "/api/team", "/api/run-suggestions",
)
# A run's records (/api/run/<id>/..., /api/entry-runs/...) are not listed. (The old run page's
# Start answer and CAD model view went with it, M13 S4.)
LOCALIZED_EXACT = ("/api/meta",)
# Public answers that also say the page runs in the Mac app (before sign-in,
# where /api/meta is locked): only the platform and the wording table.
PUBLIC_PLATFORM = ("/api/auth/status", "/api/setup/status")


def localized(path: str) -> bool:
    return path in LOCALIZED_EXACT or path.startswith(LOCALIZED_PREFIXES)


def attach(server, accounts, chat, *, capabilities=None):
    """Extend only this local server instance, retaining all existing guards."""
    base = server.RequestHandlerClass
    # Only the trusted launcher supplies this snapshot. Accept no partial or
    # contradictory claims; it is a state contract, not a substitute for OS
    # validation performed by the launcher and by every execution boundary.
    declared = capabilities if isinstance(capabilities, dict) else {}
    workflows = (declared.get("agent_execution") is True
                 and declared.get("confinement_verified") is True
                 and declared.get("conversation_only") is False)
    from harness.ui import platform_text

    wording = platform_text.client_wording()
    # Catalog entry runs are offered exactly when native workflows are (the same Seatbelt
    # readiness decision); which entries can run is each one's harness.entries.support
    # .refusal, which on a Mac also names what macOS cannot give.
    native = {"agent_execution": workflows, "conversation_only": not workflows,
              "confinement_verified": workflows, "catalog_entries": workflows,
              "unsupported": ["browser", "open-terminal-network"],
              "platform": "macos", "wording": wording}

    class NativeHandler(base):
        def _native_guard(self, *, write=False):
            if not self._host_is_loopback():
                self._json(403, {"error": "loopback only"})
                return False
            if write:
                refusal = self._write_is_same_site()
                if refusal:
                    self._json(403, {"error": refusal})
                    return False
            if self._locked():
                return False
            if not self._is_local():
                self._json(403, {"error": "Native account connections are available only on this Mac."})
                return False
            return True

        def _native_scope(self):
            return hashlib.sha256((self._session_header() or "").encode()).hexdigest()

        def _json(self, status, body):
            path = urlparse(self.path).path
            if localized(path) and isinstance(body, (dict, list)):
                body = platform_text.localize(body)
            if path == "/api/meta" and status == 200 and isinstance(body, dict):
                body = {**body, "native_macos": dict(native)}
            elif path in PUBLIC_PLATFORM and isinstance(body, dict):
                body = {**body, "native_macos": {"platform": "macos", "wording": wording}}
            return super()._json(status, body)

        def do_GET(self):
            path = urlparse(self.path).path
            if path.startswith("/api/native-macos/"):
                if not self._native_guard():
                    return
                if path == "/api/native-macos/accounts":
                    return self._json(200, accounts.accounts_status())
                if path.startswith("/api/native-macos/chat/"):
                    ident = path.removeprefix("/api/native-macos/chat/")
                    return self._json(*chat.status(self._native_scope(), ident))
                return self._json(404, {"error": "no such native endpoint"})
            return super().do_GET()

        def _do_post(self):
            path = urlparse(self.path).path
            if path.startswith("/api/native-macos/"):
                if not self._native_guard(write=True):
                    return
                if path == "/api/native-macos/chat":
                    return self._json(*chat.submit(self._native_scope(), self._body()))
                if path.startswith("/api/native-macos/connect/"):
                    provider = path.removeprefix("/api/native-macos/connect/")
                    return self._json(*accounts.connect_account(provider))
                return self._json(404, {"error": "no such native endpoint"})
            return super()._do_post()

    server.RequestHandlerClass = NativeHandler
    return server
