# tests/support/glm_fixture.py
# Purpose: The unsupported GLM API for the tests: Z.ai's general API as a loopback stand-in behind the egress proxy, to show that nothing reaches it.
# Used by: tests/conftest.py (registers glm_api), tests/support/delegation_world.py,
#   tests/providers/test_glm_api_removed.py.
# The stand-in is tests/support/zai_standin.py, placed where a run would reach it through the
# egress proxy: the proxy's upstream for the `glm` route is the stand-in and the GLM API key in the
# process's credential store (ZAI_API_KEY) is the one the stand-in accepts. The GLM API is not
# supported (Adapter.unsupported): the proxy refuses a request on it unsent, so a test asserts that
# the stand-in saw nothing.
# The `glm_api` fixture ends by asserting that the stand-in saw no break of Z.ai's documented
# contract (`srv.violations`): a test that provokes one on purpose empties the list itself, after
# asserting what it contains.

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support import zai_standin

_ROOT = Path(__file__).resolve().parents[2]


# Points the proxy's `glm` route at `srv` and puts the key it accepts in the process's credential
# store, for the test's lifetime.
# Returns: srv.
def attach(monkeypatch, srv: zai_standin.ZaiStandin) -> zai_standin.ZaiStandin:
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "glm", srv.base)
    monkeypatch.setitem(credentials._SECRETS, "ZAI_API_KEY", srv.key)
    return srv


# Fixture (function scope): a started Z.ai stand-in attached to the proxy.
# Returns: yields the stand-in; at teardown releases held requests and stops it.
# Errors: AssertionError at teardown when the stand-in recorded contract violations.
@pytest.fixture
def glm_api(monkeypatch):
    srv = attach(monkeypatch, zai_standin.start())
    yield srv
    srv.release.set()
    srv.shutdown()
    srv.server_close()
    assert srv.violations == [], srv.violations


# ------------------------------------------------------------------ a role call

APPROACHES = [{"id": "A1", "overview": "o", "tradeoffs": "t", "risks": ""}]
FINISH = {"message": "m", "approaches": APPROACHES}


