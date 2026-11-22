# tests/entries/test_areas.py
# Purpose: Checks the catalog's areas, by Debian's model (harness.entries.areas): a closed list
#   of free licences decides, with SPDX "OR"/"AND"/"WITH" read properly; every manifest gets
#   the area its licence and needs imply (non-free: a licence not on the list, Claude Code's
#   "proprietary" among them; contrib: free, but every way it runs needs a non-free entry;
#   main: the rest); a manifest cannot set its own area; no main entry requires a non-free
#   one; the area is shown in `harness entries list`, GET /api/catalog and GET /api/library.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import copy
import glob
from pathlib import Path

import pytest

from harness.entries import areas, manifest, registry

ROOT = Path(__file__).resolve().parents[2]


def _all_manifests() -> dict[str, manifest.EntryManifest]:
    out = {}
    for p in sorted(glob.glob(str(ROOT / "adapters" / "*_adapter" / "manifest.yaml"))):
        m = manifest.load(Path(p))
        out[m.id] = m
    return out


ALL = _all_manifests()


def _lookup(i):
    return ALL.get(i)


# ------------------------------------------------------------------ licences

@pytest.mark.parametrize("expr", [
    "MIT", "Apache-2.0", "MPL-2.0", "Unlicense", "LGPL-2.1", "LGPL-2.1-only", "EPL-2.0",
    "BSD-3-Clause", "AGPL-3.0", "AGPL-3.0-only", "AGPL-3.0-or-later", "Apache-2.0 OR MIT",
    "GPL-2.0", "GPL-2.0-only", "GPL-3.0", "GPL-3.0-or-later", "BSD-2-Clause", "ISC", "Zlib",
    "0BSD", "mit", "GPL-2.0+", "(MIT OR Apache-2.0) AND BSD-3-Clause",
    "GPL-2.0-only WITH Classpath-exception-2.0", "MIT OR CC-BY-NC-4.0",
    "Unlicense OR MIT"])
def test_free_licences_and_expressions(expr):
    assert areas.is_free(expr)


@pytest.mark.parametrize("expr", [
    "proprietary", "LicenseRef-proprietary", "CC-BY-NC-4.0", "CC-BY-NC-SA-4.0",
    "PolyForm-Noncommercial-1.0.0", "MIT AND CC-BY-NC-4.0", "LicenseRef-some-terms",
    "SSPL-1.0", "BUSL-1.1", "", "MIT AND", "MIT OR", "(MIT", "MIT WITH Commons-Clause",
    "MIT; rm -rf"])
def test_anything_not_on_the_list_or_unreadable_is_not_free(expr):
    assert not areas.is_free(expr)


def test_every_licence_the_catalog_uses_is_known():
    # Each licence a manifest names today is on the list, but Claude Code's, Academic
    # Research Skills' (CC BY-NC 4.0), What-If Oracle's (CC BY-NC-SA 4.0), DeepSpot-M's
    # (PolyForm Noncommercial), CodeQL's (GitHub's CodeQL Terms), Unity's (Unity's terms, on
    # the person's own plan) and Rowan's (Rowan's terms, on the person's own account), whose
    # limit Haskap knows (NON_FREE_TERMS).
    used = {m.upstream.licence for m in ALL.values()}
    assert {x for x in used if not areas.is_free(x)} == {"proprietary", "CC-BY-NC-4.0",
                                                         "CC-BY-NC-SA-4.0",
                                                         "PolyForm-Noncommercial-1.0.0",
                                                         "LicenseRef-Rowan-Terms",
                                                         "LicenseRef-GitHub-CodeQL-Terms",
                                                         "LicenseRef-Unity-Terms",
                                                         "LicenseRef-PortSwigger-Burp-Terms",
                                                         "LicenseRef-Android-SDK-License",
                                                         "LicenseRef-Steam-Subscriber-Agreement"}
    assert all(x in areas.NON_FREE_TERMS for x in used if not areas.is_free(x))


def test_what_a_licence_allows_and_how_it_is_written():
    assert areas.shown("CC-BY-NC-4.0") == "CC BY-NC 4.0"
    assert areas.terms("CC-BY-NC-4.0") == ("Free for non-commercial use only", "non-commercial")
    assert areas.terms("MIT")[0] == "Free to use, change and share, for any purpose"
    assert "same licence" in areas.terms("AGPL-3.0-only")[0]
    assert areas.terms("Apache-2.0 OR MIT")[1] == ""
    # A proprietary program is used under the person's own subscription: nothing is asked.
    assert areas.terms("proprietary")[1] == ""
    assert areas.terms("LicenseRef-unheard-of")[1] == "unknown"
    # CodeQL's terms: open-source code, research and demonstrations only, asked about.
    assert areas.shown("LicenseRef-GitHub-CodeQL-Terms") == "GitHub CodeQL Terms"
    assert areas.terms("LicenseRef-GitHub-CodeQL-Terms")[1] == "open-source-only"
    # Rowan's terms: its hosted service on the person's own account, whose plan Haskap asks
    # about; not free, and not the "proprietary" of a program used on a subscription.
    assert not areas.is_free("LicenseRef-Rowan-Terms")
    assert areas.shown("LicenseRef-Rowan-Terms") == "Rowan Terms"
    assert areas.terms("LicenseRef-Rowan-Terms")[1] == "own-plan"
    assert areas.terms("PolyForm-Noncommercial-1.0.0")[1] == "non-commercial"


# ------------------------------------------------------------------ entries

# The entries not in main today, and why. A new entry's area is what its licence and needs
# imply; add it here when it is not main.
NOT_MAIN = {
    "claude-code": ("non-free", ()),
    # (Not listed.) Gas Town starts Claude Code as its only agent.
    "gastown": ("contrib", ("Claude Code",)),
    # (Not listed.) AI-Scientist v3 starts Claude Code as its only agent.
    "ai-scientist-v3": ("contrib", ("Claude Code",)),
    # CC BY-NC 4.0; it runs on Claude Code or Codex, so it needs nothing non-free besides.
    "academic-research-skills": ("non-free", ()),
    # GitHub's CodeQL Terms (open-source code, research and demonstrations only); it runs on
    # Claude Code, Codex or OpenCode, so it needs nothing non-free besides.
    "codeql": ("non-free", ()),
    # Unity's terms, on the person's own Unity account; it runs on Claude Code, Codex or
    # OpenCode, so it needs nothing non-free besides.
    "unity": ("non-free", ()),
    # PortSwigger's terms (Community free, Professional on the person's licence); it runs on
    # Claude Code, Codex or OpenCode.
    "burp-suite": ("non-free", ()),
    # Google's Android SDK licence agreement (apps for Android only, accepted before it is
    # installed); it runs on Claude Code, Codex or OpenCode. Game Dev Skills uses it where it
    # is installed and never needs it, so stays in main.
    "android-sdk": ("non-free", ()),
    # Valve's Steam Subscriber Agreement, with the person's own Steam account; it runs on Claude
    # Code, Codex or OpenCode.
    "steamcmd": ("non-free", ()),
    # CC BY-NC-SA 4.0 (the skill's own licence); it runs on Claude Code, Codex or OpenCode.
    "what-if-oracle": ("non-free", ()),
    # PolyForm Noncommercial 1.0.0 (the skill's own licence); it runs on Claude Code, Codex or
    # OpenCode.
    "deepspot-m": ("non-free", ()),
    # Rowan's terms (its skill's "Proprietary"), on the person's own Rowan account; it runs on
    # Claude Code, Codex or OpenCode.
    "rowan": ("non-free", ()),
}


def test_every_manifest_gets_the_area_its_licence_and_needs_imply():
    got = {i: (areas.area(m, _lookup), areas.needs(m, _lookup)) for i, m in ALL.items()}
    assert {i: v for i, v in got.items() if v[0] != areas.MAIN} == NOT_MAIN
    for i, m in ALL.items():
        a, needs = got[i]
        assert (a == areas.NON_FREE) == (not areas.is_free(m.upstream.licence)), i
        assert (a == areas.CONTRIB) == bool(needs), i


def test_the_licence_line_says_the_area():
    assert areas.licence_line(ALL["claude-code"], _lookup) == "proprietary · non-free"
    assert areas.licence_line(ALL["gastown"], _lookup) == "MIT · needs Claude Code"
    assert areas.licence_line(ALL["codex"], _lookup) == "Apache-2.0"
    assert areas.licence_line(ALL["lychee"], _lookup) == "Apache-2.0 OR MIT"


def test_an_unknown_licence_is_non_free_and_a_non_commercial_one_says_so():
    m = ALL["premortem"]
    data = m.model_dump(by_alias=True, mode="json")
    data["upstream"]["licence"] = "LicenseRef-our-terms"
    data["source"] = {"path": "nonfree_upstream/premortem"}
    odd = manifest.EntryManifest.model_validate(data)
    assert areas.area(odd) == areas.NON_FREE
    assert areas.licence_line(odd) == "LicenseRef-our-terms · non-free"
    assert "does not know" in areas.question(odd)
    data["upstream"]["licence"] = "CC-BY-NC-4.0"
    nc = manifest.EntryManifest.model_validate(data)
    assert areas.facts(nc) == {
        "area": "non-free", "licence": "CC-BY-NC-4.0",
        "licence_line": "CC BY-NC 4.0 · non-free",
        "allows": "Free for non-commercial use only.", "needs": []}
    # The licence in short, as View workflow's Licence row says it: no "needs" there.
    assert areas.licence_short(nc) == "CC BY-NC 4.0 · non-free"
    assert areas.licence_short(m) == "MIT"
    assert areas.licence_short(ALL["claude-code"]) == "Proprietary · non-free"
    assert areas.question(nc) == ("premortem is free for non-commercial use only. Is this "
                                  "work non-commercial?")
    # A free licence, and Claude Code's, are never asked about.
    assert areas.question(m) == "" and areas.question(ALL["claude-code"]) == ""


def test_a_manifest_cannot_set_its_own_area():
    data = ALL["premortem"].model_dump(by_alias=True, mode="json")
    for where in (data, data["upstream"]):
        bad = copy.deepcopy(data)
        (bad if where is data else bad["upstream"])["area"] = "main"
        with pytest.raises(ValueError, match="area"):
            manifest.EntryManifest.model_validate(bad)


def test_a_pack_that_runs_only_on_claude_code_is_contrib_and_one_on_codex_too_is_main():
    data = ALL["premortem"].model_dump(by_alias=True, mode="json")
    data["pack"]["hosts"] = ["claude-code"]
    only = manifest.EntryManifest.model_validate(data)
    assert areas.area(only, _lookup) == areas.CONTRIB
    assert areas.licence_line(only, _lookup) == "MIT · needs Claude Code"
    data["pack"]["hosts"] = ["claude-code", "codex"]
    assert areas.area(manifest.EntryManifest.model_validate(data), _lookup) == areas.MAIN


def test_an_entry_reached_only_through_claude_code_s_plans_is_contrib():
    data = ALL["mini-swe-agent"].model_dump(by_alias=True, mode="json")
    conns = data["models"]["connections"]
    for c in conns:
        conns[c] = "rehost" if c in ("claude_sub", "glm_sub") else "unsupported"
    m = manifest.EntryManifest.model_validate(data)
    assert areas.needs(m, _lookup) == ("Claude Code",)
    conns["chatgpt_sub"] = "rehost"     # the ChatGPT plan runs on Codex, which is free
    assert areas.area(manifest.EntryManifest.model_validate(data), _lookup) == areas.MAIN


def test_no_main_entry_requires_a_non_free_one():
    def free(i):
        return _lookup(i) is not None and areas.area(_lookup(i), _lookup) != areas.NON_FREE

    for i, m in ALL.items():
        if areas.area(m, _lookup) != areas.MAIN:
            continue
        if m.pack is not None:
            assert any(free(h) for h in m.pack.hosts), i
        if m.agents:
            assert any(free(a) for a in m.agents), i
        if m.models is not None:
            ways = [c for c, how in m.models.connections.items() if how != "unsupported"]
            assert not ways or any(
                c not in areas.CONNECTION_RUNTIME or free(areas.CONNECTION_RUNTIME[c])
                for c in ways), i
        if m.install.toolchain and m.install.toolchain != i and _lookup(m.install.toolchain):
            assert free(m.install.toolchain), i


# ------------------------------------------------------------------ where it is shown

def test_the_area_is_in_entries_list(capsys):
    import argparse

    from harness import cli

    assert cli.cmd_entries(argparse.Namespace(action="list", entry=None)) == 0
    out = capsys.readouterr().out
    # No listed entry is contrib today (Gas Town, which was, is not listed): its line is
    # tested from the manifests above.
    assert "(proprietary · non-free)" in out and "needs Claude Code)" not in out
    lines = out.splitlines()
    for entry_id, want in (("claude-code", "non-free"), ("codex", "main")):
        at = next(k for k, line in enumerate(lines) if line.startswith(entry_id + ":"))
        assert f"  area: {want}" in lines[at + 1:at + 4], entry_id


def test_the_area_is_in_the_catalog_and_the_library():
    from harness.ui import entries_routes, team

    cards = {c["id"]: c for c in entries_routes.catalog()["entries"]}
    assert cards["claude-code"]["area"] == "non-free"
    assert cards["claude-code"]["credit"]["licence_line"] == "proprietary · non-free"
    assert cards["codex"]["area"] == "main" and cards["codex"]["credit"]["allows"]
    lib = {e["id"]: e for e in team.entries_library()}
    assert lib["claude-code"]["area"] == "non-free" and "gastown" not in lib
    assert lib["codex"]["licence_line"] == "Apache-2.0"


def test_every_listed_entry_s_area_is_its_own_manifest_s():
    for i, e in registry.entries().items():
        assert areas.area(e.manifest) == areas.area(ALL[i], _lookup), i
