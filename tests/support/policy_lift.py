# tests/support/policy_lift.py
# Purpose: Lifts a provider rule (harness.providers.route_policy) for tests that exercise the path it closes, against stand-ins only.
# Used by: tests/support/claude_fixture.py, tests/support/journey_world.py,
#   scripts/demo_walkthrough.py, tests/delegation/test_delegation_routes.py and 50 other test modules.
# The rules are documented in docs/providers-policy.md. A lift is HASKAP_POLICY_LIFT
# (`<route>:<mode>,...`), which route_policy honours only in a test process (local-only, in a run
# root the suite made) or an isolated local-only process with its egress socket guard installed;
# there nothing can reach a provider. Import the fixture a module needs; it applies to that module
# only.
#     from tests.support.policy_lift import lift_kimi_key  (with ruff's F401 waived)

from __future__ import annotations

import contextlib
import os

import pytest

ENV = "HASKAP_POLICY_LIFT"


# Adds `pairs` to HASKAP_POLICY_LIFT through `monkeypatch` (undone with it).
def _lift(monkeypatch, *pairs: str) -> None:
    have = {x for x in (os.environ.get(ENV) or "").split(",") if x}
    monkeypatch.setenv(ENV, ",".join(sorted(have | set(pairs))))


# The same lift for one block, where no monkeypatch is at hand (a world's helper): the variable is
# put back as it was.
@contextlib.contextmanager
def lifted(*pairs: str):
    before = os.environ.get(ENV)
    have = {x for x in (before or "").split(",") if x}
    os.environ[ENV] = ",".join(sorted(have | set(pairs)))
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(ENV, None)
        else:
            os.environ[ENV] = before


# Module-scoped, so a module's own servers and worlds (often module-scoped,
# started before any test's fixture) are started with the lift too.
# Fixture (autouse, module scope, for the module that imports it): lifts the rule against the Kimi
# Code membership key sent by Haskap's own client ("kimi-code:client").
@pytest.fixture(autouse=True, scope="module")
def lift_kimi_key():
    with pytest.MonkeyPatch.context() as mp:
        _lift(mp, "kimi-code:client")
        yield


# Fixture (autouse, module scope, for the module that imports it): lifts the rule against Claude's
# sign-in driven from Haskap's page with the code relayed ("claude-code:signin_relay").
@pytest.fixture(autouse=True, scope="module")
def lift_claude_relay():
    with pytest.MonkeyPatch.context() as mp:
        _lift(mp, "claude-code:signin_relay")
        yield
