# tests/planning/test_profile_defaults.py
# Purpose: Checks the recommended setup's Apply, Restore and automatic fills
#   (harness.runtime.profile_defaults).
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/security/test_damaged_settings_fail_restricted.py imports world.
# What is checked is state: image roles only on routes that send images; what Apply writes, what
# its backup holds and what Restore puts back, on the test's isolated configuration; that a new
# connection fills only empty profiles; and that a turned-off connection leaves the saved chains
# alone while a paused run is not resumed when it is turned on again. Nothing is sent to any
# provider.

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path

import pytest

from harness import providers
from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from harness.runtime import profile_defaults as pd

SUBS = ("claude-code", "chatgpt", "kimi-code", "glm-coding")
APIS = ("anthropic", "openai", "kimi")
FAMILY = {"claude-code": "anthropic", "anthropic": "anthropic", "chatgpt": "openai",
          "openai": "openai", "kimi-code": "moonshot", "kimi": "moonshot",
          "glm-coding": "zai", "glm": "zai"}
CONTRIBUTORS = ("builder", "lead-builder", "builder-helper", "research-helper", "lead-researcher")
REVIEWERS = ("reviewer-security", "reviewer-architecture", "lead-reviewer", "reviewer-helper")
# Kimi Plus: HighSpeed is Pro and above (kimi.com/code/docs/en/kimi-code/models.html,
# read 2026-10-11), recorded as the account's plan refusal.
PLUS_HS = {"kimi-for-coding-highspeed": {"problem": "plan", "limited": True, "persistent": True,
                                          "reason": "Not included in your Kimi Code plan (Plus)."}}


# Returns: A simulated accounts.Route for aid in the given state (an unsupported adapter shows
#   as unsupported unless not connected).
def route(aid, state="ready", model_limits=None, permitted=True):
    a = providers.adapter(aid)
    if a.unsupported and state != "not_connected":
        state = "unsupported"
    return accounts.Route(adapter=a, connected=state != "not_connected", permitted=permitted,
                          state=state, reason="" if state == "ready" else "Connect it.",
                          model_limits=model_limits)


# Returns: Simulated routes with the given ids connected (Kimi Code with its high-speed model
#   refused by the Plus plan), the rest not connected; keyword arguments replace single routes.
def world(connected=SUBS, **over):
    out = {}
    for a in providers.registry().values():
        if a.id in over:
            out[a.id] = over[a.id]
        elif a.id in connected:
            out[a.id] = route(a.id, model_limits=PLUS_HS if a.id == "kimi-code" else None)
        else:
            out[a.id] = route(a.id, "not_connected")
    return out


# Returns: Each profile's proposed chain, for the agents that have one.
def chains(out) -> dict[str, list[dict]]:
    return {a["profile"]: a["proposed"] for a in out["agents"] if a["proposed"]}


# Returns: The model families of every entry in the proposed chains of the given profiles.
def fams(out, ids) -> set[str]:
    c = chains(out)
    return {FAMILY[e["route"]] for i in ids for e in c.get(i, [])}


# ------------------------------------------------------------------ the engine


# Even when the catalogue records image input for GLM, image roles are proposed only on routes
# that send images; with GLM alone they get no chain and one gap names images.
def test_image_roles_only_on_routes_that_send_images_never_on_native_vision_alone(monkeypatch):
    # Pretend the catalogue recorded image input for GLM: the GLM route still sends none, so no
    # image role may be given it.
    from harness.catalog import enforcement

    real = enforcement.model_info

    # Returns the real model info, with vision added for GLM Coding Plan models.
    def info(ref):
        out = dict(real(ref))
        if ref.startswith("glm-coding/"):
            out["caps"] = ["tool_calls", "vision"]
        return out

    monkeypatch.setattr(enforcement, "model_info", info)
    vision = [p for p in ap.PROFILES if "vision" in p.needs]
    out = pd.for_profiles(world(("glm-coding", "claude-code")), saved={})
    for p in vision:
        ch = chains(out)[p.id]
        assert all(e["route"] in pd.IMAGE_ROUTES for e in ch), (p.id, ch)
    only_glm = pd.for_profiles(world(("glm-coding",)), saved={})
    assert all(a["proposed"] is None for a in only_glm["agents"]
               if "vision" in ap.BY_ID[a["profile"]].needs)
    assert len([g for g in only_glm["gaps"] if "images" in g]) == 1


# ------------------------------------------------------------------ apply, backup, restore


# Returns: The isolated configuration directory (harness.paths.config_dir).
def _cfg() -> Path:
    from harness.paths import config_dir

    return config_dir()


# Returns: The "profiles" mapping of the saved agent-profiles.json.
def _store() -> dict:
    return json.loads((_cfg() / "agent-profiles.json").read_text())["profiles"]


MINE = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}


# Apply writes a 0600 backup of the profiles first, then the whole proposal (a named custom
# profile included); Restore puts back exactly the earlier profiles and backs up what it replaced.
def test_apply_backs_up_first_then_writes_the_setup_and_restore_puts_it_back(monkeypatch):
    rts = world()
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    ap.save("builder", MINE, [], rts=rts)
    before = _store()
    # The builder's own choice is kept unless named.
    out = pd.apply(rts, include=["builder"])
    assert out["backup"] and out["changes"]
    path = _cfg() / pd.BACKUP_DIR / out["backup"]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    kept = json.loads(path.read_text())
    assert kept["profiles"] == before and kept["reason"] == "apply-defaults"
    assert {c["profile"] for c in kept["changes"]} == {c["profile"] for c in out["changes"]}
    now = _store()
    assert set(now) == {p.id for p in ap.PROFILES}
    want = chains(out["proposal"])
    for pid, raw in now.items():
        assert [raw["primary"], *raw["backups"]] == want[pid]
    assert pd.backups()[0]["name"] == out["backup"]
    # Restore: exactly the profiles from before, and what it replaced is kept too.
    back = pd.restore(out["backup"])
    assert _store() == before
    assert back["backup"] != out["backup"] and len(pd.backups()) == 2
    replaced = json.loads((_cfg() / pd.BACKUP_DIR / back["backup"]).read_text())
    assert replaced["profiles"] == now


# The CLI dry run prints one line per profile and writes nothing; apply-defaults --replace and
# profiles restore change and restore the custom builder.
def test_dry_run_and_the_cli_print_the_mapping_and_change_nothing(monkeypatch, capsys):
    from harness import cli

    rts = world()
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    ap.save("builder", MINE, [], rts=rts)
    snapshot = {p.name: p.read_bytes() for p in _cfg().rglob("*") if p.is_file()}
    args = cli.build_parser().parse_args(["profiles", "apply-defaults", "--dry-run"])
    assert args.func(args) == 0
    printed = capsys.readouterr().out
    assert {p.name: p.read_bytes() for p in _cfg().rglob("*") if p.is_file()} == snapshot
    for p in ap.PROFILES:
        assert any(line.startswith(p.name + ":") for line in printed.splitlines()), p.name
    assert "nothing was written" in printed
    # A customised profile is kept unless named.
    assert "Kept 1 customised profile(s): builder" in printed
    args = cli.build_parser().parse_args(["profiles", "apply-defaults", "--replace", "builder"])
    assert args.func(args) == 0
    name = pd.backups()[0]["name"]
    assert ap.get("builder").primary != MINE
    args = cli.build_parser().parse_args(["profiles", "restore", name])
    assert args.func(args) == 0
    assert ap.get("builder").primary == MINE and list(_store()) == ["builder"]


# A recommended chain that the profiles' own check refuses (agent_profiles.validate) stops
# apply-defaults with a clear message and exit status 1, never a traceback, and nothing is
# written; with --json the refusal is the printed result.
def test_a_refused_recommended_chain_is_said_and_exits_non_zero(monkeypatch, capsys):
    from harness import cli

    rts = world()
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    real = ap.validate

    # Refuses the builder's recommended chain as a connection gone since the preview would.
    def refusing(profile_id, primary, backups, rts=None):
        if profile_id == "builder":
            return [{"slot": "primary", "message": "Claude subscription is not connected"}]
        return real(profile_id, primary, backups, rts=rts)

    monkeypatch.setattr(ap, "validate", refusing)
    # Returns what is saved, the profiles' lock file aside.
    def saved() -> dict:
        return {p.name: p.read_bytes() for p in _cfg().rglob("*")
                if p.is_file() and p.suffix != ".lock"}

    snapshot = saved()
    args = cli.build_parser().parse_args(["profiles", "apply-defaults", "--replace", "builder"])
    assert args.func(args) == 1
    said = capsys.readouterr()
    assert said.out == "" and "Traceback" not in said.err
    assert said.err.startswith("not applied: the recommended models for builder were refused")
    assert "Claude subscription is not connected" in said.err and "Nothing was changed" in said.err
    assert saved() == snapshot
    args = cli.build_parser().parse_args(["profiles", "apply-defaults", "--json"])
    assert args.func(args) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["profile"] == "builder"
    assert out["problems"] == [{"slot": "primary",
                                "message": "Claude subscription is not connected"}]


# Restore refuses any name that is not a kept backup (path climbs, the live file, absolute paths,
# a well-formed name with no file) and leaves the profiles as they are.
@pytest.mark.parametrize("name", ["../agent-profiles.json", "agent-profiles.json",
                                  "/etc/passwd", "agent-profiles-20260101-000000.json"])
def test_restore_refuses_anything_but_a_kept_backup(name):
    ap._write({"builder": {"primary": MINE, "backups": [], "saved_at": 1.0}})
    pd._backup_dir()            # exists, so a name climbing out of it would resolve
    with pytest.raises(pd.RestoreError):
        pd.restore(name)
    assert list(_store()) == ["builder"]


# ------------------------------------------------------------------ a new connection


# A new connection fills only empty profiles and those it filled before that nobody changed:
# saved and edited profiles stay, a repeat fill does nothing, and reviewers begin outside the
# builders' family once a second family is connected.
def test_a_new_connection_fills_only_empty_profiles_and_never_a_saved_one(monkeypatch):
    first = world(("claude-code",))
    ap.save("builder", MINE, [], rts=first)
    mine_saved = _store()["builder"]
    ev = pd.fill_new_connections(first)
    assert ev and ev["routes"] == ["claude-code"]
    assert "builder" not in ev["filled"] and _store()["builder"] == mine_saved
    assert "spec" in ev["filled"] and not set(ev["filled"]) & set(REVIEWERS)
    assert pd.notice().startswith("Claude subscription connected")
    # Nothing new: nothing changes and no event is added.
    snap = _store()
    assert pd.fill_new_connections(first) is None and _store() == snap
    # The person edits one filled profile; then ChatGPT is connected.
    ap.save("coordinator", {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}, [],
            rts=first)
    mine_coord = _store()["coordinator"]
    second = world(("claude-code", "chatgpt"))
    ev2 = pd.fill_new_connections(second)
    assert ev2["routes"] == ["chatgpt"]
    store = _store()
    assert store["builder"] == mine_saved and store["coordinator"] == mine_coord
    # The reviewers, empty until now, begin outside the builders' family.
    for rid in REVIEWERS:
        assert rid in ev2["filled"]
        assert FAMILY[store[rid]["primary"]["route"]] == "openai"
    # A profile the fill made and nobody changed is brought up to date.
    assert "spec" in ev2["filled"]


# The first start of a new data root whose subscriptions were connected before it fills every
# empty profile as a sign-in would, with paid API backups only after every subscription position
# and the Agent profiles notice saying so.
def test_a_new_data_root_with_subscriptions_already_connected_is_filled_whole_at_start(
        monkeypatch, tmp_path):
    from harness.config import load_config
    from harness.ui import server

    rts = world(("claude-code", "chatgpt", "kimi"))
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    assert not (_cfg() / "agent-profiles.json").exists() and pd.state() == {}
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    srv.server_close()
    store = _store()
    for pid in ("spec", "builder", "documentation", "reviewer-security", "reviewer-architecture",
                "coordinator", "escalation"):
        assert pid in store, (pid, sorted(store))
    paid = [pid for pid, p in store.items()
            if any(providers.adapter(c["route"]).route != providers.SUBSCRIPTION
                   for c in [p["primary"], *p.get("backups", [])])]
    # "Paid API last": only after every subscription position, and said on the page.
    for pid in paid:
        chain = [store[pid]["primary"], *store[pid]["backups"]]
        kinds = [providers.adapter(c["route"]).route == providers.SUBSCRIPTION for c in chain]
        assert kinds == sorted(kinds, reverse=True), (pid, chain)
    assert paid, "the stand-in world proposes a paid backup somewhere"
    assert "Where a paid API backup was added, after the subscriptions" in pd.notice(), pd.notice()


# The fill notice does not mention paid backups when the fill added none.
def test_the_fill_line_says_nothing_of_paid_backups_when_there_are_none():
    pd.fill_new_connections(world(("claude-code", "chatgpt")))
    assert pd.notice() and "paid API" not in pd.notice()


# Turning a connection off and on again triggers no fill and changes no saved profile.
def test_turning_a_connection_off_and_on_changes_no_profile():
    on = world(("claude-code", "chatgpt"))
    pd.fill_new_connections(on)
    snap = _store()
    off = dict(on)
    off["chatgpt"] = route("chatgpt", "not_permitted", permitted=False)
    assert pd.fill_new_connections(off) is None
    assert pd.fill_new_connections(on) is None
    assert _store() == snap


# Saving a GLM Coding Plan key through the UI server fills the empty profiles and sets the
# connection notice.
def test_saving_a_subscription_key_fills_empty_profiles_through_the_server(monkeypatch):
    from harness.subscription import claude_code
    from harness.ui import server

    monkeypatch.setattr(claude_code, "installed", lambda: {"version": "x", "binary": "claude"})
    state = server.UIState.__new__(server.UIState)
    state.route_view = lambda pid: {"id": pid}
    out = server.UIState.provider_save(state, "glm-coding", "z" * 40)
    assert out["ok"], out
    saved = ap.saved()
    assert "builder" in saved and saved["builder"].primary["route"] == "glm-coding"
    assert pd.notice().startswith("GLM Coding Plan connected")


# ------------------------------------------------------------------ turned off, turned on


# A paused run held up by a connection that was turned off waits for the person: it is not due
# when the connection is turned on again, while the same pause without the switch would be due.
def test_a_paused_run_held_up_by_a_turned_off_connection_is_not_resumed_when_it_is_turned_on(
        tmp_path, monkeypatch):
    from harness.subscription import continuation

    rts = world(("claude-code", "chatgpt"))
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    run = tmp_path / "run"
    (run / "checkpoints").mkdir(parents=True)
    (run / "audit.jsonl").write_text(json.dumps(
        {"event": "ticket_outcome", "status": "paused_limit"}) + "\n")
    content = {"kind": "plan_limit", "reason": "limit", "on_limit": "resume_automatically",
               "reset_at": time.time() - 3600, "failure": {"kind": "exhausted"}}
    cp = {"checkpoint_id": "cp-1", "sha256": "x", "content": content}
    monkeypatch.setattr(continuation, "checkpoint", lambda run_dir: cp)
    team = {"agents": {"builder": {"profile": "builder", "chain": [
        {"route": "claude-code", "model": "anthropic/claude-sonnet-5-5"}]}}}
    monkeypatch.setattr(continuation, "_saved_params", lambda run_dir: team)
    # What the run's own start checks would say, on the connections as they are.
    monkeypatch.setattr(continuation, "resume_problems", lambda run_dir, *a: (
        ["Builder cannot start"] if rts["claude-code"].state != "ready" else []))
    later = time.time() + 86400
    # Turned off: not due, and from now on it waits for the person.
    rts["claude-code"] = route("claude-code", "not_permitted", permitted=False)
    ok, _why = continuation.due(run, later, "connected")
    assert ok is False and continuation.intent(run, cp)["mode"] == "manual"
    # Turned on again: eligible, but nothing resumes by itself.
    rts["claude-code"] = route("claude-code")
    assert continuation.due(run, later, "connected")[0] is False
    # The same pause with the connection never turned off would be due.
    (run / continuation.INTENT).unlink()
    assert continuation.due(run, later, "connected")[0] is True


# The fill notice is said once: once the page reports it shown (notice_seen with its
# notice_at), it is empty, until a later fill gives a new line.
def test_the_fill_notice_is_said_once_after_the_page_showed_it():
    ev = pd.fill_new_connections(world(("claude-code",)))
    assert ev and pd.notice().startswith("Claude subscription connected")
    at = pd.notice_at()
    assert at == ev["at"]
    assert pd.notice_seen(at) is True
    assert pd.notice() == "" and pd.notice_at() is None
    # An unknown stamp marks nothing.
    assert pd.notice_seen(at + 1) is False and pd.notice_seen("x") is False
    # A later fill (another connection) has its own line again.
    later = pd.fill_new_connections(world(("claude-code", "chatgpt")))
    assert later and pd.notice().startswith("ChatGPT")


# The fill notice is shown just after a fill and is empty once NOTICE_SECONDS have passed.
def test_the_fill_notice_goes_away_a_day_after_the_fill(tmp_path, monkeypatch):
    import time as _time

    at = _time.time()
    monkeypatch.setattr(pd, "state", lambda: {"events": [
        {"filled": ["documentation"], "routes": ["claude-code"],
         "route_names": ["Claude subscription"], "at": at}]})
    assert "Claude subscription connected" in pd.notice(now=at + 60)
    assert pd.notice(now=at + pd.NOTICE_SECONDS + 1) == ""


# An event that names no connection (as only an unsupported development version wrote, for a
# new profile) gives no line at all.
def test_a_fill_event_naming_no_connection_gives_no_notice(monkeypatch):
    import time as _time

    at = _time.time()
    monkeypatch.setattr(pd, "state", lambda: {"events": [
        {"filled": ["documentation"], "new_profiles": True, "at": at}]})
    assert pd.notice(now=at + 60) == ""
