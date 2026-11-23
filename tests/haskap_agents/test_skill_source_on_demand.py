# tests/haskap_agents/test_skill_source_on_demand.py
# Purpose: Checks that a skill pack whose pinned source is not fetched yet is fetched when one
#   of its skills is first needed (the native Mac app's fresh data folder: the Critic's
#   premortem), and that a fetch that fails is said, never skipped.
# Used by: pytest (scripts/run_tests.py collects it).
# The fetch itself (upstream.restore_from) is a stand-in here; nothing is downloaded.

from __future__ import annotations

import pytest

from harness.entries import registry, upstream
from harness.haskap_agents import catalog_view


@pytest.fixture
def pack(monkeypatch):
    e = registry.get("premortem")
    if e is None or e.manifest.pack is None:
        pytest.skip("premortem is not listed in this catalog")
    catalog_view._CHECKED.discard("premortem")
    state = {"missing": True, "fetched": 0, "fail": None}
    real_refusal = type(e).source_refusal

    def refusal(self):
        if self.id == "premortem" and state["missing"]:
            return f"{self.source_dir}: its source is not fetched yet"
        return real_refusal(self) if self.id != "premortem" else ""

    def restore(root):
        if state["fail"]:
            raise ValueError(state["fail"])
        state["fetched"] += 1
        state["missing"] = False
        return "fetched", ""

    monkeypatch.setattr(type(e), "source_refusal", refusal)
    monkeypatch.setattr(upstream, "missing_source", lambda root: state["missing"])
    monkeypatch.setattr(upstream, "restore_from", restore)
    yield e, state
    catalog_view._CHECKED.discard("premortem")


def test_a_missing_source_is_fetched_when_its_skill_is_needed(pack):
    e, state = pack
    skill = e.manifest.pack.skills[0].name
    if not (e.source_dir / e.manifest.pack.skills[0].path / "SKILL.md").is_file():
        pytest.skip("premortem's source is not in this checkout")
    assert catalog_view.skill_text("premortem", skill)
    assert state["fetched"] == 1
    catalog_view.skill_text("premortem", skill)
    assert state["fetched"] == 1, "fetched once"


def test_a_fetch_that_fails_is_said(pack):
    e, state = pack
    state["fail"] = "network unreachable"
    with pytest.raises(catalog_view.SkillUnavailable) as caught:
        catalog_view.skill_text("premortem", e.manifest.pack.skills[0].name)
    assert caught.value.kind == "source"
    assert "network unreachable" in caught.value.why and "try again" in caught.value.why
    assert state["fetched"] == 0
