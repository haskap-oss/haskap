# tests/planning/test_role_setup_sources.py
# Purpose: Checks the sources the recommended setup cites for a role's demand, as the profile
#   preview's Sources section resolves them.
# Used by: pytest (scripts/run_tests.py collects it).
# Reads harness.runtime.role_setup and profile_defaults directly: the Documentation role cites
# the live quota readings under `live-quota-readings`, `profile_defaults.source_texts` resolves
# every cited key to its text, and no source key or text names an internal development round.

from __future__ import annotations

import re

from harness.runtime import profile_defaults as pd
from harness.runtime import role_setup as rs

DEV_ROUND = re.compile(r"\brounds? \d|-r\d+\b")


# The Documentation role cites `live-quota-readings`; source_texts resolves exactly the cited keys
# and gives that key its "live runs (harness usage readings ..." text.
def test_documentation_cites_the_live_quota_readings():
    cited = rs.tier("documentation").sources
    assert "live-quota-readings" in cited
    texts = pd.source_texts({"agents": [{"profile": "documentation", "sources": list(cited)}]})
    assert set(texts) == set(cited)
    assert texts["live-quota-readings"].startswith("live runs (harness usage readings")


# No key or text in role_setup.SOURCES or profile_defaults.SOURCES matches DEV_ROUND.
def test_no_source_names_a_development_round():
    for key, text in {**rs.SOURCES, **pd.SOURCES}.items():
        assert not DEV_ROUND.search(key), key
        assert not DEV_ROUND.search(text), (key, text[:80])
