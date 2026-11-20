# tests/entries/test_manifest_and_registry.py
# Purpose: Checks catalog entry manifests (every control delivered, by a known mechanism;
#   every connection routed; kinds that exist; a coherent search setting), the registry
#   (only listed entries load, each with its pinned upstream folder), the upstream tree
#   hash (any edit is found) and the support matrix (a missing piece is named, never
#   hidden).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each test builds its own adapters/ and catalog_upstream/ folders in a temporary directory.

from __future__ import annotations

import copy
import os

import pytest
import yaml

from harness.entries import manifest, registry, support, upstream

COMMIT = "a" * 40

BASE = {
    "schema": 1,
    "id": "echo-agent",
    "name": "Echo agent",
    "summary": "Writes back what it is given.",
    "outcome": "Repeat my words",
    "kind": "own-client",
    "shelf": "research",
    "group": "answer",
    "upstream": {"repo": "https://github.com/example/echo", "commit": COMMIT,
                 "tag": "v1.0.0", "licence": "MIT"},
    "source": {"path": "catalog_upstream/echo-agent"},
    "install": {"method": "pip-venv", "lockfile": "requirements.lock", "python": "3.12"},
    "entry_points": [{"id": "run", "argv": ["echo-agent"],
                      "inputs": [{"name": "task", "kind": "task"}],
                      "outputs": [{"name": "report", "kind": "report", "glob": "report.md"}]}],
    "models": {"protocol": "openai-chat",
               "env": {"base_url": "OPENAI_BASE_URL", "key": "OPENAI_API_KEY"},
               "connections": {"api_key": "proxy", "openrouter": "proxy", "local": "proxy",
                               "claude_sub": "rehost", "chatgpt_sub": "rehost",
                               "kimi_sub": "rehost", "glm_sub": "rehost",
                               "copilot_sub": "rehost"}},
    "controls": {"pause": "proxy-hold-and-stop", "resume": "restart",
                 "search": "blocked", "risky_commands": "environment-shim",
                 "result_checks": "by-output-kind", "approval": "settings-mode",
                 "credit": "graph-node"},
}


def _m(**changes) -> dict:
    data = copy.deepcopy(BASE)
    # BASE's group belongs to its shelf: a test that names another shelf (or none) names
    # its group too, or has none.
    if "shelf" in changes and "group" not in changes:
        data.pop("group", None)
    for dotted, value in changes.items():
        node, *path = dotted.split("__")
        target = data
        keys = [node, *path]
        for k in keys[:-1]:
            target = target[k]
        if value is _DELETE:
            del target[keys[-1]]
        else:
            target[keys[-1]] = value
    return data


_DELETE = object()


def test_a_complete_manifest_is_accepted():
    m = manifest.EntryManifest.model_validate(_m())
    assert m.id == "echo-agent" and m.controls["credit"] == "graph-node"


@pytest.mark.parametrize("control", manifest.CONTROLS)
def test_every_control_must_be_delivered(control):
    data = _m()
    del data["controls"][control]
    with pytest.raises(ValueError, match="every control must be delivered"):
        manifest.EntryManifest.model_validate(data)


def test_an_unknown_delivery_mechanism_is_refused():
    with pytest.raises(ValueError, match="no such delivery mechanism"):
        manifest.EntryManifest.model_validate(_m(controls__risky_commands="trust-me"))


def test_an_unknown_field_is_refused():
    with pytest.raises(ValueError):
        manifest.EntryManifest.model_validate(_m(surprise=True))


def test_every_connection_must_be_routed():
    data = _m()
    del data["models"]["connections"]["claude_sub"]
    with pytest.raises(ValueError, match="models.connections"):
        manifest.EntryManifest.model_validate(data)


def test_output_kinds_must_exist():
    data = _m()
    data["entry_points"][0]["outputs"][0]["kind"] = "not-a-kind"
    with pytest.raises(ValueError, match="unknown artifact kind"):
        manifest.EntryManifest.model_validate(data)


def test_search_setting_and_its_control_must_agree():
    with pytest.raises(ValueError, match="search as recorded"):
        manifest.EntryManifest.model_validate(_m(network={"search": "haskap"}))


# The contract says search is recorded, never capped: the old control name is refused with
# what it became, and its old "run-limit" delivery is no mechanism now.
def test_the_old_search_cap_control_is_refused_with_what_it_became():
    data = _m()
    data["controls"] = {**{k: v for k, v in data["controls"].items() if k != "search"},
                        "search_cap": "blocked"}
    with pytest.raises(ValueError, match="controls.search_cap is now controls.search"):
        manifest.EntryManifest.model_validate(data)
    data = _m(network={"search": "haskap"})
    data["controls"] = {**data["controls"], "search": "run-limit"}
    with pytest.raises(ValueError, match="no such delivery mechanism: search=run-limit"):
        manifest.EntryManifest.model_validate(data)
    assert manifest.DELIVERY["search"] == frozenset({"blocked", "recorded"})
    assert "search_cap" not in manifest.CONTROLS


def test_source_must_be_its_own_oss_folder():
    with pytest.raises(ValueError, match="catalog_upstream/echo-agent"):
        manifest.EntryManifest.model_validate(_m(source={"path": "catalog_upstream/other"}))
    with pytest.raises(ValueError):
        manifest.EntryManifest.model_validate(_m(source={"path": "../outside"}))


def test_commit_must_be_a_full_id():
    with pytest.raises(ValueError, match="40-character"):
        manifest.EntryManifest.model_validate(_m(upstream__commit="abc123"))


def test_an_entry_point_starts_one_way():
    data = _m()
    data["entry_points"][0]["shim"] = "shim/run.py"
    with pytest.raises(ValueError, match="exactly one of argv or shim"):
        manifest.EntryManifest.model_validate(data)
    # A skill pack's third way (uses: its host's entry point) is still only one way.
    data = _m()
    data["entry_points"][0]["uses"] = "change"
    with pytest.raises(ValueError, match="exactly one of argv or shim"):
        manifest.EntryManifest.model_validate(data)


def _checkout(tmp_path, data=None, listed=("echo-agent",)):
    data = data or _m()
    adapters = tmp_path / "adapters"
    (adapters / "echo_agent_adapter").mkdir(parents=True)
    (adapters / "index.yaml").write_text(yaml.safe_dump({"entries": list(listed)}))
    (adapters / "echo_agent_adapter" / "manifest.yaml").write_text(yaml.safe_dump(data))
    src = tmp_path / "catalog_upstream" / "echo-agent"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "main.py").write_text("print('echo')\n")
    (src / "LICENSE").write_text("MIT\n")
    upstream.write_record(src, repo=BASE["upstream"]["repo"], commit=COMMIT, tag="v1.0.0",
                          licence="MIT", imported="2026-11-13")
    return src


def test_registry_loads_listed_entries_with_their_folders(tmp_path):
    src = _checkout(tmp_path)
    es = registry.entries(tmp_path)
    assert list(es) == ["echo-agent"]
    e = es["echo-agent"]
    assert e.source_dir == src and e.adapter_dir.name == "echo_agent_adapter"
    assert e.source_refusal() == ""


def test_an_unlisted_adapter_is_never_loaded(tmp_path):
    _checkout(tmp_path, listed=())
    assert registry.entries(tmp_path) == {}


# The shelf is chosen by hand in the manifest: a closed set, with a group from the shelf's own
# set exactly when the shelf has groups.
def test_shelf_and_group_are_closed_sets():
    ok = manifest.EntryManifest.model_validate(_m(shelf="content", group="video"))
    assert (ok.shelf, ok.group) == ("content", "video")
    with pytest.raises(ValueError, match="unknown shelf 'act'"):
        manifest.EntryManifest.model_validate(_m(shelf="act"))
    with pytest.raises(ValueError, match="unknown group 'video' on the shelf 'software'"):
        manifest.EntryManifest.model_validate(_m(shelf="software", group="video"))
    with pytest.raises(ValueError, match="names its group"):
        manifest.EntryManifest.model_validate(_m(shelf="software"))
    with pytest.raises(ValueError, match="unknown group 'testing' on the shelf 'secure'"):
        manifest.EntryManifest.model_validate(_m(shelf="secure", group="testing"))
    with pytest.raises(ValueError, match="name the shelf too"):
        manifest.EntryManifest.model_validate(_m(shelf=_DELETE, group="video"))
    # An adapter that is not listed may have none.
    assert manifest.EntryManifest.model_validate(_m(shelf=_DELETE)).shelf is None


def test_a_listed_entry_without_a_shelf_is_refused(tmp_path):
    _checkout(tmp_path, data=_m(shelf=_DELETE))
    with pytest.raises(ValueError, match="names its catalog shelf"):
        registry.entries(tmp_path)
    # The same adapter, not listed, still loads when asked for by its id.
    (tmp_path / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": []}))
    assert registry.load_one("echo-agent", tmp_path).manifest.shelf is None


# Finance is not Haskap's: its four adapters are kept, unlisted, and still load by id.
def test_the_finance_adapters_are_kept_but_not_listed():
    from tests.support.unlisted import UNLISTED

    listed = registry.listed()
    for i in UNLISTED:
        assert i not in listed
        assert registry.get(i) is None
        assert registry.load_one(i).manifest.id == i
    assert all(registry.get(i).manifest.shelf for i in listed)


def test_a_pinned_commit_the_upstream_folder_does_not_hold_is_refused(tmp_path):
    _checkout(tmp_path, data=_m(upstream__commit="b" * 40))
    with pytest.raises(ValueError, match="holds commit"):
        registry.entries(tmp_path)


def test_any_edit_to_the_upstream_copy_is_found(tmp_path):
    src = _checkout(tmp_path)
    e = registry.entries(tmp_path)["echo-agent"]
    (src / "pkg" / "main.py").write_text("print('patched')\n")
    assert "changed since it was imported" in e.source_refusal()


def test_a_new_file_or_a_mode_change_is_found_too(tmp_path):
    src = _checkout(tmp_path)
    e = registry.entries(tmp_path)["echo-agent"]
    os.chmod(src / "pkg" / "main.py", 0o755)
    assert "changed" in e.source_refusal()
    os.chmod(src / "pkg" / "main.py", 0o644)
    assert e.source_refusal() == ""
    (src / "extra.py").write_text("x = 1\n")
    assert "changed" in e.source_refusal()


def test_support_matrix_names_every_missing_piece():
    m = manifest.EntryManifest.model_validate(_m())
    assert support.refusal(m, "api_key") == ""
    # A local model is a connection Haskap has now (harness.providers.local_models).
    assert support.refusal(m, "local") == ""
    assert "machine" in support.refusal(m, "api_key", "machine")
    # A connection its manifest does not route is refused, named.
    closed = manifest.EntryManifest.model_validate(_m(models__connections__local="unsupported"))
    assert "does not work on a local model" in support.refusal(closed, "local")
    assert support.connection_of("chatgpt") == "chatgpt_sub"
    assert support.connection_of("anthropic") == "api_key"
    assert not support.fully_supported(m)
    grid = support.matrix(m)
    assert set(grid) == set(manifest.CONNECTIONS)
    assert all(set(row) == set(support.COMPUTE) for row in grid.values())


# A need this computer cannot give is refused with what is missing; one it can give is
# supported. Asked of a stand-in for this computer, so the result does not depend on
# whether Xvfb happens to be installed here.
def test_support_reports_a_sandbox_need_this_computer_cannot_give(monkeypatch):
    from harness.runtime import display

    m = manifest.EntryManifest.model_validate(_m(sandbox={"needs": ["display"]}))
    monkeypatch.setattr(display, "problem", lambda: "needs Xvfb, which is not installed")
    assert "Xvfb" in support.refusal(m, "api_key")
    monkeypatch.setattr(display, "problem", lambda: "")
    assert support.refusal(m, "api_key") == ""


def test_the_checkout_index_loads():
    # The real adapters/index.yaml: every listed entry loads and its upstream copy is
    # unchanged (the tree hash of each catalog_upstream/<id>).
    for e in registry.entries(registry.root()).values():
        assert e.source_refusal() == "", e.id
