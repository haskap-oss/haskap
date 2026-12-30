# adapters/bernstein_adapter/sender.py
# Purpose: What Haskap sends on this computer for Bernstein's runs (harness.entries.senders): the pull
#   request of its --auto-pr, once the person has seen it and said yes (pull_request.py).
# Used by: harness.entries.senders (SENDERS, for Bernstein's runs).

from __future__ import annotations

from adapters.bernstein_adapter import pull_request

SENDERS = {pull_request.NAME: pull_request.handle}
