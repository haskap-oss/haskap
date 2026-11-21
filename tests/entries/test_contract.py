# tests/entries/test_contract.py
# Purpose: The owner's rule, held for every entry adapters/index.yaml lists: an entry works
#   with every connection Haskap offers and on every compute option (this PC, and a machine: an
#   Incus instance there, harness.machines.placement), or it is not supported.
#   Every (connection, compute) cell of its support matrix is supported by its adapter, but a
#   cell its manifest lists under ``exceptions:`` with a plain reason (shown on its page);
#   the list is exact, so an exception the adapter would in fact support fails too. What
#   this computer lacks now (no machine added or no Incus here, no Xvfb, another platform) is not
#   a gap of the adapter and never counts: support.adapter_refusal leaves it out, and the
#   matrix still names it (support.here_refusal). Also: every entry declares every control,
#   each by a mechanism Haskap has, and every refusal it declares is shown on its page.
# Used by: pytest (scripts/run_tests.py collects it). Nothing runs: manifests and the
#   support rules only.

from __future__ import annotations

import pytest
import yaml

from harness.entries import manifest, registry, support
from harness.paths import harness_root

LISTED = (yaml.safe_load((harness_root() / "adapters" / "index.yaml").read_text())
          or {}).get("entries") or []


def _manifest(entry_id: str):
    return registry.load_one(entry_id).manifest


@pytest.mark.parametrize("entry_id", LISTED)
def test_every_cell_is_supported_but_its_listed_exceptions(entry_id):
    m = _manifest(entry_id)
    gaps = {(c, k): why for c, row in support.adapter_matrix(m).items()
            for k, why in row.items() if why and m.exception(c, k) is None}
    assert not gaps, (f"{m.name} is not supported on every connection and compute; each gap "
                      "is closed in its adapter, or listed under exceptions with its reason: "
                      + "; ".join(f"{c}/{k}: {why}" for (c, k), why in sorted(gaps.items())))


@pytest.mark.parametrize("entry_id", LISTED)
def test_its_exceptions_are_exact(entry_id):
    # Each exception is a cell the adapter really does not support (support.gap, which reads
    # no exception), and the support rules refuse it with the manifest's own reason.
    m = _manifest(entry_id)
    for x in m.exceptions:
        for k in x.compute:
            assert support.gap(m, x.connection, k), (
                f"{m.name}'s exception for {x.connection} on {k} is stale: its adapter "
                "supports that cell, so the exception must go")
            why = support.adapter_refusal(m, x.connection, k)
            assert " ".join(x.reason.split()) in " ".join(why.split()), why


@pytest.mark.parametrize("entry_id", LISTED)
def test_every_control_is_declared(entry_id):
    m = _manifest(entry_id)
    assert set(m.controls) == set(manifest.CONTROLS), m.controls
    for c, how in m.controls.items():
        assert how in manifest.DELIVERY[c], (c, how)


@pytest.mark.parametrize("entry_id", LISTED)
def test_its_page_shows_its_exceptions_and_declared_refusals(entry_id):
    from harness.ui import entries_routes

    m = _manifest(entry_id)
    status, page = entries_routes.entry_page(entry_id)
    assert status == 200, page
    assert len(page["exceptions"]) == len(m.exceptions)
    for shown, x in zip(page["exceptions"], m.exceptions, strict=True):
        assert shown["why"] == " ".join(x.reason.split()) and shown["compute"]
    assert page["limits"] == support.declared(m)


def test_the_known_exceptions_are_the_deliberate_ones():
    # Today's exceptions, each deliberate: the Claude plan's own sign-in never leaves this
    # computer (Claude Code, and the orchestrators that run it on that plan), nor does the
    # checked shell of Codex's terminal (Gas City on the ChatGPT plan), and
    # the container engine for ZAP and Strix (and for the programs Manim's and MLT's packs
    # run on their pinned images), Penpot's server stack, the container daemon Trail of Bits'
    # Docker and kind steps need, and SteamCMD's Steam sign-in and 32-bit runtime are given
    # only on this computer.
    listed = {(i, x.connection, k) for i in LISTED for x in _manifest(i).exceptions
              for k in x.compute}
    signin = {(i, "claude_sub", "machine")
              for i in ("claude-code", "bernstein", "ralph-orchestrator", "gascity")}
    # Gas City's Codex terminals on the ChatGPT plan: Haskap's checked shell, their login
    # shell, is given only on this computer so far.
    terminal = {("gascity", "chatgpt_sub", "machine")}
    engine = {(i, c, "machine") for i in ("zaproxy", "strix", "manim", "mlt", "penpot",
                                          "trail-of-bits-skills", "steamcmd")
              for c in manifest.CONNECTIONS}
    assert listed == signin | terminal | engine


def test_what_this_computer_lacks_is_not_a_gap(monkeypatch):
    # No machine set up here: the matrix says so, but the adapter supports the cell.
    from harness.machines import incus, placement
    from harness.machines import registry as machines

    monkeypatch.setattr(incus, "local_socket", lambda: None)
    monkeypatch.setattr(machines, "load", list)
    m = _manifest("gitleaks")
    assert "none is added" in support.refusal(m, "api_key", "machine")
    assert support.adapter_refusal(m, "api_key", "machine") == ""
    # Machines that cannot be read are this computer's state too.
    monkeypatch.setattr(placement, "any_ready",
                        lambda: "needs a machine, and the machines cannot be read")
    assert "cannot be read" in support.here_refusal(m, "api_key", "machine")
    assert support.adapter_refusal(m, "api_key", "machine") == ""


def test_another_platform_is_this_computers_lack_and_said_on_the_page(monkeypatch):
    from harness.entries import install

    m = _manifest("promptfoo")
    assert m.platforms == ("linux-x64",)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-arm64")
    why = support.refusal(m, "api_key", "local")
    assert "runs only on Linux x86-64" in why and "Linux ARM64" in why
    assert support.adapter_refusal(m, "api_key", "local") == ""
    assert {"what": "Where it runs", "why": "Only on Linux x86-64"} in support.declared(m)


def test_a_declared_one_connection_entry_point_is_refused_a_second():
    m = _manifest("ralph-orchestrator")
    assert support.second_refusal(m, "review", "local") == ""
    assert "takes one connection" in support.second_refusal(m, "build", "local")
    # Its two agents each need a jail of their own, given only on this computer so far.
    assert "on a machine" in support.second_refusal(m, "review", "machine")
    assert "takes one connection" in support.second_refusal(_manifest("codex"))


def test_an_exception_must_name_a_cell_once_with_a_reason():
    base = _manifest("gitleaks").model_dump(by_alias=True)
    for bad in ([{"connection": "nowhere", "compute": ["local"], "reason": "a plain reason here"}],
                [{"connection": "api_key", "compute": ["local"], "reason": "no"}],
                [{"connection": "api_key", "compute": [], "reason": "a plain reason here"}],
                [{"connection": "api_key", "compute": ["local"], "reason": "a plain reason here"},
                 {"connection": "api_key", "compute": ["local", "machine"],
                  "reason": "another plain reason here"}]):
        with pytest.raises(ValueError):
            manifest.EntryManifest.model_validate({**base, "exceptions": bad})


def test_skills_from_the_working_copy_on_a_saved_machine_are_a_declared_refusal():
    m = _manifest("codex")
    assert support.workspace_skills_refusal(m, "local") == ""
    why = support.workspace_skills_refusal(m, "machine")
    assert "only on this computer" in why
    assert {"what": "Skills from the working copy on a machine",
            "why": why[:1].upper() + why[1:]} in support.declared(m)
    # Only a host agent is offered them, so no other entry declares it.
    assert "not a host agent" in support.workspace_skills_refusal(_manifest("gitleaks"))
    assert not any("working copy" in d["what"] for d in support.declared(_manifest("gitleaks")))

