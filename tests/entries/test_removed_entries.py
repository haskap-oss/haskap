# tests/entries/test_removed_entries.py
# Purpose: Checks what is left of an entry that is no longer in the catalog (Humanizer and Burp
#   Suite, removed on 2026-11-24, and Unity's kept sign-in; SteamCMD, removed then, is back since
#   2026-11-26 as a non-free entry of its own): nothing of them is listed, searched, sized or starred,
#   and no file of Haskap's own names them but where it must; an installation and a kept vendor
#   sign-in one left here are found, named as no longer available and removed only when asked,
#   never an entry's the catalog or an adapter still has, a link, or anything when the catalog
#   cannot be read; and a plan, workflow, agent, estimate, run's credit or account that names one
#   says so or leaves it out, and never breaks. Made-up data only.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.entries import areas, leftovers, registry, vendor_signins
from harness.paths import harness_root
from harness.ui import entries_routes
from tests.support.sources import assert_source

GONE = ("humanizer", "burp-suite")


def test_nothing_of_them_is_listed_searched_sized_or_starred():
    root = harness_root()
    assert not set(GONE) & set(registry.listed())
    for name in ("config/entry-sizes.json", "config/entry-stars.json"):
        assert not set(GONE) & set(json.loads((root / name).read_text(encoding="utf-8"))["entries"]), name
    sizes = (root / "config/install_sizes.json").read_text(encoding="utf-8")
    skills = json.loads((root / "data/tool_search/skills.json").read_text(encoding="utf-8"))["entries"]
    lines = json.loads((root / "data/tool_search/expansions.json").read_text(encoding="utf-8"))["skills"]
    for i in GONE:
        assert f'"{i}"' not in sizes and i not in skills
        assert not [k for k in lines if k.startswith(i + "/")]
        assert not (root / "adapters" / f"{i.replace('-', '_')}_adapter").exists()
        for folder in ("catalog_upstream", "nonfree_upstream"):
            assert not (root / folder / i).exists(), (folder, i)
    for x in ("LicenseRef-PortSwigger-Burp-Terms",):
        assert x not in areas.NON_FREE_TERMS and x not in areas.SHOWN
    # Trail of Bits' own source is as pinned; its card does not promise Burp Suite.
    tob = registry.get("trail-of-bits-skills")
    assert_source(tob)
    note = next(s.note for s in tob.manifest.pack.skills if s.name == "burpsuite-project-parser")
    assert "entry" not in note and "does not include" in note


@pytest.fixture
def left(monkeypatch, tmp_path):
    installs, accounts = tmp_path / "toolchains" / "entries", tmp_path / "entry-accounts"
    monkeypatch.setattr(leftovers, "_root", lambda: installs)
    monkeypatch.setattr(vendor_signins, "root", lambda: accounts)
    for i in ("burp-suite", "unity", "gitleaks", "gascity"):
        (installs / i / "pin").mkdir(parents=True)
        (installs / i / "pin" / "f").write_bytes(b"x" * 5000)
    (installs / ".data").mkdir()
    (installs / ".lock-burp-suite").touch()
    (installs / "linked").symlink_to(tmp_path)
    for i in ("unity", "impeccable"):
        (accounts / i / "home").mkdir(parents=True)
        (accounts / i / "home" / "token").write_text("made-up", encoding="utf-8")
    (accounts / "unity.signins.jsonl").write_text("{}\n", encoding="utf-8")
    (accounts / "unity.signin").mkdir()   # (the home its sign-in ran in)
    (accounts / "unity.projects" / "lab-1" / "home").mkdir(parents=True)   # (each project's own programs)
    (accounts / "unity.signin-last").write_text("1", encoding="utf-8")
    (accounts / "unity.updates.jsonl").write_text("{}\n", encoding="utf-8")
    return installs, accounts


def test_what_one_left_is_named_and_removed_only_when_asked(left):
    installs, accounts = left
    got = {x["id"]: x for x in leftovers.found()}
    # Only those nothing knows: not a listed entry, an adapter kept but not listed, or a link.
    assert set(got) == {"burp-suite", "unity"}
    assert got["burp-suite"]["name"] == "Burp Suite" and got["burp-suite"]["installed"]
    assert not got["burp-suite"]["signin"] and got["unity"]["signin"]
    assert got["burp-suite"]["bytes"] > 0
    cat = entries_routes.catalog()
    assert [x["id"] for x in cat["left_behind"]] == ["burp-suite", "unity"]
    assert all(x["size"] for x in cat["left_behind"])
    assert not set(GONE) & {c["id"] for c in cat["entries"]}
    for i in ("gitleaks", "gascity", "impeccable", "linked", "../entry-accounts", "nothing-here"):
        assert leftovers.remove(i)[0] == 404, i
    assert (installs / "gitleaks/pin/f").is_file() and (accounts / "impeccable/home/token").is_file()
    (installs / "burp-suite" / "pin").chmod(0o555)
    status, body = leftovers.remove("burp-suite")
    assert (status, body) == (200, {"entry": "burp-suite", "removed": True})
    assert not (installs / "burp-suite").exists() and (accounts / "unity").is_dir()
    assert leftovers.remove("unity")[0] == 200
    assert not list(accounts.glob("unity*")) and leftovers.found() == []


def test_the_route_removes_one(left):
    class H:
        state = None

        def _json(self, status, body):
            self.out = (status, body)

    h = H()
    assert entries_routes.post(h, "/api/catalog/burp-suite/remove-leftover", {})
    assert h.out[0] == 200
    assert entries_routes.post(h, "/api/catalog/burp-suite/remove-leftover", {})
    assert h.out[0] == 404 and "left nothing" in h.out[1]["error"]
    for tail in ("install", "uninstall"):
        assert entries_routes.post(h, f"/api/catalog/burp-suite/{tail}", {})
        assert h.out[0] == 404


def test_a_catalog_that_cannot_be_read_offers_nothing(left, monkeypatch):
    def broken(*a):
        raise ValueError("bad index")

    monkeypatch.setattr(registry, "listed", broken)
    assert leftovers.found() == [] and leftovers.remove("burp-suite")[0] == 409
    assert (left[0] / "burp-suite").is_dir()


@pytest.mark.parametrize("entry_id", GONE)
def test_what_names_one_says_so_and_never_breaks(entry_id, tmp_path):
    from harness.entries import install_queue, tiers
    from harness.entries import run as entry_run
    from harness.haskap_agents import catalog_view, groupchat, planner, spread
    from harness.host import estimate
    from harness.ui import (
        agents_page,
        entry_accounts_routes,
        host_runs,
        plan_graph,
        plan_runs,
        step_details,
    )

    assert registry.get(entry_id) is None
    q, why = planner.licence_question(entry_id)
    assert q is None and why
    assert install_queue.request(entry_id)[0] == 404
    assert entries_routes.graph_page(entry_id)[0] == 404
    # A plan or workflow that names it: named, refused, never started or drawn as its own.
    assert "no catalog entry" in catalog_view.step_refusal(entry_id, "search")
    assert catalog_view.page(entry_id) is None
    assert plan_graph._entry_graph(entry_id, "search") == (None, None)
    assert estimate.step(entry_id, "search", "openai/gpt-5.5", [])["requests"] is None
    assert step_details._manifest(entry_id) is None
    assert plan_runs.accounts_missing([entry_id]) == []
    step = {"entry": entry_id, "entry_point": "search", "n": 1}
    assert not spread._step_calls_model(step)
    assert catalog_view.skill_problem(entry_id, "x")
    # A past run or a saved agent that used it: its id as its name, at the highest risk.
    assert agents_page._entry_name(entry_id) == groupchat._entry_name(entry_id) == entry_id
    assert host_runs._entry_view(entry_id)["entry"]["name"] == entry_id
    assert tiers.risk_of([{"event": "adapter_started", "entry_id": entry_id}])[0] == "R3"

    class H:
        def _json(self, status, body):
            self.out = (status, body)

    h = H()
    assert entry_accounts_routes.get(h, f"/api/entry-signin/{entry_id}", {}) and h.out[0] == 404
    assert entry_accounts_routes.get(h, "/api/entry-accounts", {"entry": [entry_id]})
    assert h.out[0] == 404
    with pytest.raises(entry_run.EntryRefused, match="no catalog entry"):
        entry_run.run_entry(entry_id, "x", proxy_state=None, proxy_port=1, provider="openai",
                            workspace=tmp_path, outputs_dir=tmp_path / "o",
                            scratch=tmp_path / "s", inputs={}, connection="api_key",
                            model="openai/gpt-5.5", checker=None, broker_path="", tmp=tmp_path)


def test_the_queue_and_its_route_answer_for_one_that_left_nothing(left):
    from harness.entries import install_queue

    assert install_queue.remove_leftover("nothing-here")[0] == 404
    assert install_queue.remove_leftover("burp-suite") == (200, {"entry": "burp-suite",
                                                                 "removed": True})

    class H:
        state = None

        def _json(self, status, body):
            self.out = (status, body)

    h = H()
    assert entries_routes.post(h, "/api/catalog/leftovers/unity/remove", {})
    assert h.out == (200, {"entry": "unity", "removed": True})
    assert entries_routes.post(h, "/api/catalog/leftovers/unity/remove", {})
    assert h.out[0] == 404 and "left nothing" in h.out[1]["error"]


def test_the_command_line_says_so_when_there_is_nothing_to_remove(left, capsys):
    from harness import cli

    assert cli.main(["entries", "remove", "nothing-here"]) == 2
    out = capsys.readouterr()
    assert "left nothing" in out.err and "removed" not in out.out
    assert cli.main(["entries", "remove", "burp-suite"]) == 0
    assert "burp-suite" in capsys.readouterr().out


# What a removed entry left is named as the entry was ("OSV-Scanner MCP", not "Osv Scanner
# Mcp"), and every name kept is of an entry no longer in the catalog.
def test_a_removed_entry_keeps_its_proper_name():
    assert leftovers.name_of("osv-scanner-mcp") == "OSV-Scanner MCP"
    assert leftovers.name_of("pdf-math-translate-mcp") == "PDFMathTranslate MCP"
    assert leftovers.name_of("some-new-thing") == "Some New Thing"
    assert not set(leftovers.RETIRED) & set(registry.listed())
