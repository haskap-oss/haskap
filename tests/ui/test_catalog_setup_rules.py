# tests/ui/test_catalog_setup_rules.py
# Purpose: Checks the catalog-wide Setup rules on a plan's start form and an entry's card
#   (harness.ui.plan_runs, harness.ui.entries_routes, harness.entries.accounts): a required
#   sign-in with a vendor (Unity, Steam, Burp Suite) is a plan's blocker in plain words with its
#   Sign in, an optional one (Impeccable) never is; only the accounts an entry needs count as
#   missing, the optional ones are listed apart; an account a step's own task needs
#   (MoneyPrinterTurbo's "footage: pexels", Podcastfy's "voices: elevenlabs") blocks Start with
#   Connect in place; an account that bills the person outside Haskap's spending limit is said
#   so on its row, in its entry's risk and beside the plan's limit; a dual-use entry (REA) starts
#   only on the person's own tick; Install is off, said why, for an entry this computer cannot
#   run; and one "Works best with" line (a GPU, a companion entry, the person's own programs).
#   Offline: a stand-in conversation, no model, no real sign-in.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.entries import accounts, install, registry, vendor_signins
from harness.ui import entries_routes, host_runs, plan_runs

TASK = {"title": "Make the thing", "goal": "It is made", "done_when": ["it is made"],
        "version": 1}


# A conversation with Haskap whose plan is ``steps`` ([(entry, entry point, does)]), as
# harness.haskap_agents.planner.get would give it.
def _view(steps):
    return {"id": "planner-0123456789abcdef", "task": TASK, "speaking": False,
            "plan": [{"n": i + 1, "entry": e, "entry_point": p, "does": d}
                     for i, (e, p, d) in enumerate(steps)]}


@pytest.fixture
def plan(monkeypatch, tmp_path):
    from harness.haskap_agents import planner

    monkeypatch.setattr(install, "installed", lambda e: tmp_path)
    monkeypatch.setattr(host_runs, "_project", lambda st: None)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [])
    monkeypatch.setattr(accounts, "config_dir", lambda: tmp_path / "config")
    holder = {}
    monkeypatch.setattr(planner, "get", lambda cid: holder["v"])

    def form(*steps):
        holder["v"] = _view(steps)
        status, f = plan_runs.plan_form(SimpleNamespace(), "planner-0123456789abcdef")
        assert status == 200, f
        return f

    return form


def _point(entry_id):
    return registry.get(entry_id).manifest.entry_points[0].id


# A required sign-in not done is a blocker in plain words, with Sign in and its steps; once the
# vendor's own marker says signed in, it is gone. An optional one never blocks.
def test_a_required_vendor_sign_in_blocks_start_until_signed_in(plan):
    f = plan(("unity", _point("unity"), "build the game"))
    assert "Sign in to Unity first." in f["blockers"]
    (s,) = f["signins"]
    assert s["entry"] == "unity" and s["vendor"] == "Unity" and s["how"] == "window"
    assert s["steps"] and "folder" not in s and "signin" not in s
    assert f["signin_blockers"] == {"unity": f["blockers"].index("Sign in to Unity first.")}
    lic = vendor_signins.ensure("unity") / "home/.config/unity3d/Unity/licenses"
    lic.mkdir(parents=True)
    (lic / "UnityEntitlementLicense.xml").write_bytes(b"stand-in")
    f = plan(("unity", _point("unity"), "build the game"))
    assert "Sign in to Unity first." not in f["blockers"] and f["signins"] == []
    for vendor, entry in (("Steam", "steamcmd"), ("Burp Suite", "burp-suite")):
        assert f"Sign in to {vendor} first." in plan((entry, _point(entry), "x"))["blockers"]
    imp = plan(("impeccable", _point("impeccable"), "critique the page"))
    assert not [b for b in imp["blockers"] if "Sign in" in b] and imp["signins"] == []
    card = entries_routes.card(registry.get("impeccable"))["signin"]
    assert card["required"] is False and card["adds"] == "Signing in keeps your critiques and audits."


# A one-entry start (Haskap's own agents) is held to the same sign-in.
def test_a_one_entry_start_has_the_same_sign_in_blocker(plan):
    status, form = host_runs.start_form(SimpleNamespace(), "steamcmd")
    assert status == 200 and "Sign in to Steam first." in form["blockers"]


# Only the accounts an entry needs count as missing; the optional ones are listed apart, and
# an account its step's task needs blocks Start with Connect in place.
def test_required_and_optional_accounts_and_a_tasks_own_needs(plan):
    f = plan(("moneyprinter-turbo", _point("moneyprinter-turbo"), "a video about tea"))
    assert f["accounts_missing"] == [] and not [b for b in f["blockers"] if "Connect" in b]
    (opt,) = f["accounts_optional"]
    assert [a["name"] for a in opt["accounts"]] == ["Pexels", "Pixabay", "Upload-Post"]
    assert all(a["required"] is False for a in opt["accounts"])


def test_moneyprinter_pexels_footage_is_a_blocker_before_start(plan, monkeypatch):
    from harness.haskap_agents import planner

    # The step's task as the run gets it starts with its settings (its goal's first line).
    monkeypatch.setitem(TASK, "goal", "footage: pexels\nA video about tea")
    try:
        f = plan(("moneyprinter-turbo", _point("moneyprinter-turbo"), "a video about tea"))
    finally:
        monkeypatch.setitem(TASK, "goal", "It is made")
    words = "Connect Pexels first: MoneyPrinterTurbo needs it for its Pexels footage."
    assert words in f["blockers"], f["blockers"]
    (need,) = f["accounts_missing"]
    assert need["accounts"][0]["id"] == "pexels" and need["for"] == "its Pexels footage"
    # Pexels is needed now, so it is not on the optional line.
    assert "pexels" not in {a["id"] for o in f["accounts_optional"] for a in o["accounts"]}
    accounts.save("pexels", {"PEXELS_API_KEY": "stand-in-key-0000"})
    monkeypatch.setitem(TASK, "goal", "footage: pexels\nA video about tea")
    f = plan(("moneyprinter-turbo", _point("moneyprinter-turbo"), "a video about tea"))
    assert words not in f["blockers"] and f["accounts_missing"] == []
    _ = planner


def test_each_runner_says_what_its_task_needs():
    from harness.entries import setup

    mpt = setup._adapter_module(registry.get("moneyprinter-turbo"))
    assert mpt.accounts_needed("footage: pixabay\npost: tiktok\nTea") == [
        ("pixabay", "its Pixabay footage"), ("upload-post", "posting the video")]
    assert mpt.accounts_needed("Tea") == [] and mpt.accounts_needed("footage: nope\nTea") == []
    pod = setup._adapter_module(registry.get("podcastfy"))
    assert pod.accounts_needed("voices: elevenlabs\nnotes") == [
        ("elevenlabs", "its ElevenLabs voices")]
    assert pod.accounts_needed("notes") == []
    gptr = setup._adapter_module(registry.get("gpt-researcher"))
    assert gptr.accounts_needed("images: modelslab\nWhy?") == [
        ("modelslab", "its report's ModelsLab pictures")]
    assert gptr.accounts_needed("images: on\nWhy?") == []


# A billed account: on its row, in its entry's risk, and beside the plan's limit when in use.
def test_an_account_billed_outside_the_limit_is_said_everywhere(plan):
    (row,) = [a for a in accounts.uses(registry.get("podcastfy").manifest)]
    assert row["billed"] is True and row["required"] is False
    risk = entries_routes.card(registry.get("podcastfy"))["risk"]
    said = "ElevenLabs is billed to your account, outside your spending limit, when it uses it."
    assert said in risk["reasons"] and risk["about"].endswith(said)
    assert plan(("podcastfy", _point("podcastfy"), "a podcast"))["outside_limit"]["words"] == ""
    accounts.save("elevenlabs", {"ELEVENLABS_API_KEY": "stand-in-key-0000"})
    f = plan(("podcastfy", _point("podcastfy"), "a podcast"))
    assert f["outside_limit"]["words"] == ("ElevenLabs is billed to your account, outside your "
                                           "spending limit.")
    # Its page now says ElevenLabs, before it is installed too.
    card = entries_routes.card(registry.get("podcastfy"))
    assert any("ElevenLabs" in n for n in card["notices"])
    assert not accounts.ACCOUNTS["pexels"].billed
    # Rowan's account is its own non-free entry's (adapters/rowan_adapter), never Scientific
    # Skills', and its workflows spend the person's credits.
    assert accounts.ACCOUNTS["rowan"].billed
    assert "rowan" not in registry.get("scientific-skills").manifest.accounts
    assert registry.get("rowan").manifest.accounts == ("rowan",)


# REA starts only on the person's own tick for that run; nothing sets it for them.
def test_a_dual_use_entry_waits_for_the_persons_own_confirmation(plan, monkeypatch):
    f = plan(("rea", _point("rea"), "look at the binary"))
    (c,) = f["confirm"]
    assert c["entry"] == "rea" and "allowed to analyse" in c["text"]
    monkeypatch.setattr(plan_runs, "plan_form", lambda st, cid: (200, {
        **f, "blockers": [], "task_version": 1}))
    status, out = plan_runs.start(SimpleNamespace(), "planner-0123456789abcdef",
                                  {"task_version": 1, "request_id": "rea-1"})
    assert status == 409 and out["kind"] == "confirm" and "Tick the confirmation" in out["error"]
    rea = registry.get("rea").manifest
    assert "REA_ACCEPT_DISCLAIMER" not in rea.pack.mcp["rea"].env


# Install is off, said why, for an entry this computer cannot run, naming this computer's
# platform only: no card lists where an entry runs (adapters are to make them run everywhere).
def test_install_is_off_for_an_entry_this_computer_cannot_run(monkeypatch):
    pod = registry.get("podcastfy")
    assert not hasattr(entries_routes, "runs_on")
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    got = entries_routes.install_block(pod.manifest)
    assert got["install_block"] == "Not available on Mac (Apple silicon) yet"
    assert got["install_block_why"] == "Haskap can't run Podcastfy on Mac (Apple silicon) yet."
    assert "Linux" not in got["install_block"] + got["install_block_why"]
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    from harness.entries import needs

    monkeypatch.setattr(needs, "problem", lambda need: "needs a virtual display, and Xvfb is "
                        "not installed here: install the system's Xvfb package"
                        if need == "display" else "")
    entries_routes._NEED_SEEN.clear()
    with_display = next(e for e in registry.entries().values() if "display" in
                        e.manifest.sandbox.needs)
    got = entries_routes.install_block(with_display.manifest)
    assert got["install_block"].startswith("Needs a virtual display")
    # A missing Xvfb its own install brings never turns Install off.
    monkeypatch.setattr(needs, "problem", lambda need: "needs a virtual display, and Xvfb is "
                        "not installed here: installing the entry installs the pinned Xvfb"
                        if need == "display" else "")
    entries_routes._NEED_SEEN.clear()
    assert entries_routes.install_block(with_display.manifest)["install_block"] == ""
    entries_routes._NEED_SEEN.clear()


def test_install_is_refused_by_the_server_too(monkeypatch):
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")

    class H:
        state = None

        def _json(self, status, body):
            self.out = (status, body)

    h = H()
    assert entries_routes.post(h, "/api/catalog/podcastfy/install", {})
    assert h.out[0] == 409 and h.out[1]["error"] == ("Haskap can't run Podcastfy on Mac (Apple "
                                                     "silicon) yet.")


# One "Works best with" line: a GPU, a companion entry (linked), the person's own programs.
def test_the_works_best_with_line():
    gpu = entries_routes.works_best(registry.get("godogen").manifest)
    assert {"kind": "gpu", "text": "Uses a GPU when there is one; slower without"} in gpu
    game = entries_routes.works_best(registry.get("gamedev-skills").manifest)
    (comp,) = [x for x in game if x["kind"] == "companion"]
    assert comp["entry"] == "android-sdk" and comp["text"] == (
        "Android export needs the Android SDK entry installed with its licence accepted")
    (tools,) = [x for x in entries_routes.works_best(registry.get("rea").manifest)
                if x["kind"] == "tools"]
    assert "Ghidra" in tools["text"] and "JavaScript" in tools["text"] and tools["how"]
    assert entries_routes.works_best(registry.get("gitleaks").manifest) == []
    for e in ("godogen", "godot-ai", "blender-mcp", "unity", "gamedev-skills",
              "scientific-skills"):
        local = entries_routes.compute_of(registry.get(e).manifest)[0]
        assert local["note"] == "Uses a GPU when there is one; slower without.", e
