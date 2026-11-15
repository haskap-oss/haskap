# tests/entries/test_entry_credit.py
# Purpose: Checks the run graph credits a catalog entry on the node it worked as: a builder
#   turn on its builder's node, an adapter step on its step's node, with the project's name,
#   repository, pinned version and licence from the pinned manifest.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from harness.entries import registry
from harness.record import events
from harness.ui import run_graph


def _graph(audit, nodes):
    g = run_graph._Builder.__new__(run_graph._Builder)
    g.audit, g.nodes = audit, {n: {"id": n} for n in nodes}
    return g


def _started(state: str):
    return events.AdapterStarted(ticket_id="T", state=state, entry_id="mini-swe-agent",
                                 entry_point="solve", commit="a" * 40, connection="api_key",
                                 model="openai/gpt-x", grant_id="g")


def test_entries_are_credited_on_the_nodes_they_worked_as(monkeypatch):
    m = SimpleNamespace(name="mini-swe-agent", upstream=SimpleNamespace(
        repo="https://github.com/SWE-agent/mini-swe-agent", tag="v2.4.6", licence="MIT"))
    monkeypatch.setattr(registry, "get", lambda i, base=None: SimpleNamespace(manifest=m))
    g = _graph([_started("build:builder-a:r1"), _started("s2")],
               ["agent:builder-a", "agent:s2", "agent:other"])
    g._entries()
    c = g.nodes["agent:builder-a"]["credit"]
    assert (c["name"], c["repo"], c["version"], c["licence"]) == (
        "mini-swe-agent", "https://github.com/SWE-agent/mini-swe-agent", "v2.4.6", "MIT")
    assert g.nodes["agent:s2"]["credit"]["entry_point"] == "solve"
    assert "credit" not in g.nodes["agent:other"]


def test_an_entry_this_build_no_longer_lists_keeps_what_the_run_recorded(monkeypatch):
    monkeypatch.setattr(registry, "get", lambda i, base=None: None)
    g = _graph([_started("s2")], ["agent:s2"])
    g._entries()
    assert g.nodes["agent:s2"]["credit"]["version"] == "a" * 12


# The library page's read-only list of entries: what each is for, its project and pinned
# version, whether installed, and every connection's support or what is missing.
def test_the_library_lists_entries_with_their_support(monkeypatch):
    from harness.entries import install, support
    from harness.entries.manifest import EntryManifest
    from harness.ui import team
    from tests.entries.test_manifest_and_registry import _m

    m = EntryManifest.model_validate(_m())
    entry = SimpleNamespace(id=m.id, manifest=m)
    monkeypatch.setattr(registry, "entries", lambda base=None: {m.id: entry})
    monkeypatch.setattr(install, "installed", lambda e: None)
    [row] = team.entries_library()
    assert row["id"] == "echo-agent" and row["installed"] is False
    # A local model is a connection it works on; while a cell is unsupported (here a saved
    # machine, which its manifest does not declare) it is not a catalog entry.
    assert row["support"]["api_key"] == "" and row["support"]["local"] == ""
    assert "saved machine" in support.adapter_refusal(m, "api_key", "remote")
    assert row["catalog"] is False and row["repo"].startswith("https://")
