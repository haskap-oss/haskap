# tests/security/test_python_index.py
# Purpose: Checks that a run's installs use only the package indexes named to
#   Haskap, given to uv and pip explicitly, and never an index with credentials.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The indexes are HASKAP_PYTHON_INDEX, HASKAP_PYTHON_EXTRA_INDEX and
# HASKAP_PYTHON_TRUSTED_HOST (harness.runtime.python_index). No host or personal
# pip configuration applies, and an index carrying a user name or password is
# never used.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.runtime import confine, python_index, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox here: {WHY or 'Landlock ABI below 6'}")


# Unit check: python_index.settings refuses an extra index with credentials and
# a malformed trusted host without echoing the password; apply sets the uv and
# pip variables to the named indexes and PIP_CONFIG_FILE to /dev/null; a main
# index with credentials is not used; confine.untrusted_environment drops index
# URLs that carry credentials.
def test_the_settings_are_checked_and_given_to_both_installers(monkeypatch):
    monkeypatch.delenv("HASKAP_LOCAL_ONLY", raising=False)
    env = {"HASKAP_PYTHON_INDEX": "https://mirror.example/simple",
           "HASKAP_PYTHON_EXTRA_INDEX": "https://extra.example/simple https://u:pw@private.example/simple",
           "HASKAP_PYTHON_TRUSTED_HOST": "extra.example bad/host"}
    s = python_index.settings(env)
    assert s.index == "https://mirror.example/simple"
    assert s.extra == ["https://extra.example/simple"] and s.trusted == ["extra.example"]
    assert len(s.refused) == 2 and "pw" not in json.dumps(s.refused)
    got = python_index.apply({"PIP_INDEX_URL": "https://u:pw@host.example/simple", "PATH": "/bin",
                              "UV_INDEX": "https://old.example"}, s)
    assert got["UV_DEFAULT_INDEX"] == got["PIP_INDEX_URL"] == s.index
    assert got["UV_INDEX"] == got["PIP_EXTRA_INDEX_URL"] == "https://extra.example/simple"
    assert got["UV_INSECURE_HOST"] == got["PIP_TRUSTED_HOST"] == "extra.example"
    assert got["PIP_CONFIG_FILE"] == "/dev/null" and got["PATH"] == "/bin"
    assert python_index.uv_args(s) == ["--default-index", s.index, "--index", s.extra[0],
                                       "--allow-insecure-host", "extra.example"]
    # A main index with credentials is not used at all, and never reaches untrusted code.
    s = python_index.settings({"HASKAP_PYTHON_INDEX": "https://u:pw@mirror.example/simple"})
    assert s.index == "" and s.refused
    for name in python_index.URL_NAMES:
        assert name not in confine.untrusted_environment({name: "https://x:y@h.example/simple"})
        assert name in confine.untrusted_environment({name: "https://h.example/simple"})


