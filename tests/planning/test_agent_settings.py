# tests/planning/test_agent_settings.py
# Purpose: Checks agent-setting precedence, editable built-in storage, inheritance and payload data.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.catalog import agent_settings
from harness.runtime import agent_profiles as ap
from harness.runtime import private_json, search_settings


def _settings(**profiles):
    return search_settings.Settings(limit_per_run=20, profiles=profiles)


def test_every_declared_choice_has_meaning_and_phase_availability():
    declarations = agent_settings.declarations()
    assert tuple(declarations) == agent_settings.FIELDS
    for key, declaration in declarations.items():
        assert declaration["label"] and declaration["default"] in agent_settings.TRAITS[key].values
        assert [c["value"] for c in declaration["choices"]] == list(agent_settings.TRAITS[key].values)
        assert all(c["label"] and c["meaning"] for c in declaration["choices"])
        assert all(isinstance(c["available"], bool) for c in declaration["choices"])
    board = next(c for c in declarations["communication"]["choices"]
                 if c["value"] == agent_settings.BOARD)
    assert board["available"] is True
    assert declarations["downloads"]["default"] == agent_settings.OPEN
    assert agent_settings.declared_values("documentation")["downloads"] == agent_settings.OFFLINE


def _isolated_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("HASKAP_LAYOUT", raising=False)
    monkeypatch.delenv(search_settings.ENV, raising=False)
    return private_json.config_dir() / search_settings.NAME


@pytest.mark.parametrize("profile_id", ["builder", "lead-builder", "attacker"])
def test_every_available_trait_value_round_trips_for_each_agent_kind(
        monkeypatch, tmp_path, profile_id):
    path = _isolated_home(monkeypatch, tmp_path)
    assert not ap.BY_ID[profile_id].custom
    for key in search_settings.PROFILE_TRAITS:
        for choice in agent_settings.TRAITS[key].choices:
            if not choice.available:
                continue
            out = search_settings.save_profile_settings(profile_id, {key: choice.value})
            assert out["ok"] and out["values"][key] == choice.value
            assert search_settings.saved().trait_of(profile_id, key) == choice.value
            assert json.loads(path.read_text())["profile_settings"][profile_id][key] == choice.value
    out = search_settings.save_profile_settings(
        profile_id, {key: "" for key in search_settings.PROFILE_TRAITS})
    assert out["ok"] and out["saved"] == {key: "" for key in search_settings.PROFILE_TRAITS}
    assert profile_id not in json.loads(path.read_text())["profile_settings"]


def test_invalid_saved_traits_are_restricted_and_named(monkeypatch, tmp_path):
    path = _isolated_home(monkeypatch, tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"profile_settings": {
        "builder": {"communication": "everything", "interrupts": 3},
        "lead-builder": {"communication": "board", "interrupts": "notifies"},
        "research": "broken"}}))
    current = search_settings.saved()
    assert current.trait_of("builder", "communication") == "blind"
    assert current.trait_of("builder", "interrupts") == "silent"
    assert current.trait_of("lead-builder", "communication") == "board"
    assert current.trait_of("lead-builder", "interrupts") == "notifies"
    assert current.trait_of("research", "communication") == "blind"
    assert current.trait_of("research", "interrupts") == "silent"
    assert any("builder.communication" in p and "builder.interrupts" in p for p in current.problems)
    out = search_settings.save_profile_settings("research", {"communication": "handoffs"})
    assert out["ok"] and out["saved"] == {
        "downloads": "offline", "communication": "handoffs", "interrupts": "silent"}


@pytest.mark.parametrize("values", [
    None, [], {"web_search": "on"}, {"communication": "downloads"},
    {"interrupts": None}, {"communication": "board", "interrupts": "loud"},
])
def test_invalid_profile_settings_are_refused_before_writing(monkeypatch, tmp_path, values):
    path = _isolated_home(monkeypatch, tmp_path)
    out = search_settings.save_profile_settings("builder", values)
    assert not out["ok"] and not path.exists()
    assert not search_settings.save_profile_settings("not-a-profile", {
        "communication": "board"})["ok"]
    assert not path.exists()


def test_custom_agents_keep_traits_in_the_custom_store(monkeypatch, tmp_path):
    path = _isolated_home(monkeypatch, tmp_path)
    from harness.catalog import custom

    agent = custom.create({"name": "Own settings", "communication": "board"})
    out = search_settings.save_profile_settings(agent.id, {"interrupts": "asks"})
    assert not out["ok"] and not path.exists()
    assert custom.get(agent.id).communication == "board"
    assert custom.get(agent.id).interrupts == ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"profile_settings": {
        agent.id: {"communication": "blind", "interrupts": "approval"}}}))
    assert search_settings.current().trait_of(agent.id, "communication") == "board"
    assert search_settings.current().trait_of(agent.id, "interrupts") == "silent"


def test_profile_payloads_have_real_defaults_raw_values_and_effective_values(monkeypatch, tmp_path):
    _isolated_home(monkeypatch, tmp_path)
    assert search_settings.save_profile_settings("builder", {
        "communication": "board", "interrupts": "asks"})["ok"]
    from harness.config import load_config
    from harness.paths import harness_root
    from harness.ui import server

    config_path = harness_root() / "config" / "pipeline.yaml"
    state = server.UIState(load_config(config_path), config_path, tmp_path / "tickets")
    rows = state.agent_profiles()["profiles"]
    assert {p["id"] for p in rows} == {p.id for p in ap.PROFILES}
    for row in rows:
        for key in search_settings.PROFILE_TRAITS:
            assert row["setting_defaults"][key] in agent_settings.TRAITS[key].values
            assert isinstance(row["profile_settings"][key], str)
            assert row[key] == row["profile_settings"][key]
            assert row["agent_settings"][key]["value"] in agent_settings.TRAITS[key].values
        assert row["setting_defaults"]["web_search"] in agent_settings.TRAITS["web_search"].values
    builder = next(p for p in rows if p["id"] == "builder")
    assert builder["profile_settings"] == {
        "downloads": "", "communication": "board", "interrupts": "asks"}
    assert "network" not in builder


@pytest.mark.parametrize("legacy_on,expected", [(True, "open"), (False, "registries")])
def test_custom_legacy_network_capability_migrates_atomically(
        monkeypatch, tmp_path, legacy_on, expected):
    _isolated_home(monkeypatch, tmp_path)
    from harness.catalog import custom

    agent = custom.create({"name": "Legacy downloads"})
    path = custom.store_dir() / f"{agent.id}.json"
    doc = json.loads(path.read_text())
    doc.pop("downloads")
    if legacy_on:
        doc["capabilities"].append("network_commands")
    path.write_text(json.dumps(doc))

    migrated = custom.listing()["agents"][agent.id]
    assert migrated.downloads == expected
    assert migrated.version == agent.version
    assert "network_commands" not in migrated.capabilities
    saved = json.loads(path.read_text())
    assert saved["downloads"] == expected
    assert "network_commands" not in saved["capabilities"]


def test_new_custom_agents_inherit_downloads_and_legacy_imports_stay_registry_only(
        monkeypatch, tmp_path):
    _isolated_home(monkeypatch, tmp_path)
    from harness.catalog import custom

    agent = custom.create({"name": "Home downloads"})
    assert agent.downloads == ""
    assert agent_settings.profile_values(agent.id)["downloads"] == agent_settings.OPEN
    exported = custom.export_agent(agent.id)
    exported["agent"]["name"] = "Imported downloads"
    exported["agent"].pop("downloads")
    exported["agent"]["capabilities"].append("network_commands")
    imported = custom.import_agent(exported)
    assert imported.downloads == agent_settings.REGISTRIES
    assert "network_commands" not in imported.capabilities


