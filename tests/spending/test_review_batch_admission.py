# tests/spending/test_review_batch_admission.py
# Purpose: Checks that a review round's spending batch is sized and admitted by the entries the
#   reviewers will actually run on, and that a delegated helper's admission is not refused
#   because of a request of its lead whose cost is unknown; and that such a request stays counted
#   at its worst case while every figure says it apart from the confirmed spend.
# Used by: pytest (scripts/run_tests.py collects it).
# Calls go through the production path (harness.loop.judge._reviews_admitted, the chain loop,
# the egress proxy and the ledger); the Kimi Platform is a stand-in (tests/support/kimi_standin.py)
# and the Claude subscription and the Anthropic API are connected and turned off, so nothing is
# sent to them.

from __future__ import annotations

SONNET, OPUS = "anthropic/claude-sonnet-5", "anthropic/claude-opus-5"
K3, K26 = "kimi/kimi-k3", "kimi/kimi-k2.6"


