# tests/delegation/test_delegation_ui.py
# Purpose: Checks delegation on the setup page in a real Chrome on the stand-ins: the
#   run's delegation limits are edited within the server's bounds, and the server's
#   check accepts or refuses a lead by delegation.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A lead and its helper templates are the tree's own nesting, each helper on its
# own model and connection. Who leads whom is edited in the tree, tested in
# tests/planning/test_team_tree_ui.py, whose world fixture this module uses.

from __future__ import annotations

import json

import pytest

from tests.planning.test_team_tree_ui import (  # noqa: F401 - the fixture and the world it needs
    CONNECTIONS,
    LEADS,
    SIZES,
    _api,
    _connect,
    _fits,
    _open,
    _save_profiles,
    _settled,
    _shot,
    _task,
    _team,
    world,
)


# At desktop and phone sizes the delegation limits behind More settings have the
# server's bounds, an out-of-bounds value is refused beside its field and never sent,
# and an in-bounds value is sent with the check.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_delegation_limits_are_edited_within_the_servers_bounds(world, tmp_path, size):  # noqa: F811
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world, LEADS)
    bounds = _team(world, sid)["delegation"]["bounds"]
    lo, hi = bounds["max_children"]
    page = _open(world, tmp_path, size, sid)
    try:
        # The limits box of a team with a lead: one number field per limit, held to the server's bounds.
        fields = page.js("return Object.fromEntries([...document.querySelectorAll('#delegation-limits input[type=number]')]"
                         ".map(i => [i.id, [Number(i.min), Number(i.max)]]))")
        # What the page sends to be checked, as the server is asked it.
        page.js("window.__checks = []; const real = window.fetch;"
                " window.fetch = (u, o) => { if (String(u).includes('/api/workflow/check') && o && o.body) window.__checks.push(JSON.parse(o.body));"
                " return real(u, o); }; return 1")
        # Behind More settings: opened, as a person does.
        closed = page.js("return !document.getElementById('more-settings').open")
        page.js("document.querySelector('#more-settings > summary').click();"
                " document.getElementById('delegation-limits').scrollIntoView(); return 1")
        # Out of bounds: said beside the field, nothing is sent.
        page.js(f"const i = document.getElementById('delegation-max_children'); i.value = '{hi + 1}';"
                " i.dispatchEvent(new Event('change')); return 1")
        error = page.js("return document.getElementById('delegation-max_children-error').innerText")
        # In bounds: the definition Start sends carries it.
        page.js(f"const i = document.getElementById('delegation-max_children'); i.value = '{lo + 1}';"
                " i.dispatchEvent(new Event('change')); return 1")
        _settled(page)
        _shot(page, f"setup-delegation-limits-{size}.png", target="delegation-limits")
        if size == "phone":
            _fits(page)
        sent = page.js("return window.__checks.map(c => c.parameters.delegation.max_children)")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert fields["delegation-max_children"] == [lo, hi], fields
    assert all(fields[f"delegation-{k}"] == list(b) for k, b in bounds.items() if f"delegation-{k}" in fields), fields
    assert closed and error == f"Between {lo} and {hi}."
    assert sent and sent[-1] == lo + 1 and hi + 1 not in sent, sent


# A Lead Builder team keeps delegation on even when the parameters turn it off (the
# delegated workflow needs it), while a Lead Reviewer with delegation off gets a refusal
# on its own profile.
def test_the_server_accepts_a_lead_with_delegation_on_and_refuses_it_with_delegation_off(world):  # noqa: F811
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    sid = _task(world, LEADS)
    status, setup = _api(world, "GET", f"/api/setup?session={sid}")
    params = setup["parameters"]
    assert params["agents"]["builder-a"]["profile"] == "lead-builder"
    status, ok = _api(world, "POST", "/api/workflow/check", {"version": 4, "parameters": params})
    assert status == 200 and ok["ok"] or all(p.get("code") for p in ok["problems"]), json.dumps(ok)[:600]
    # A Lead Builder is the Delegated implementation workflow, which runs with
    # delegation on: turning it off in the parameters is not a way out of the
    # workflow (harness.workflow.blueprints.sync_delegation).
    assert "implement-delegated" in params["stack"]
    off = json.loads(json.dumps(params))
    off["delegation"] = {**off["delegation"], "enabled": False}
    status, kept = _api(world, "POST", "/api/workflow/check", {"version": 4, "parameters": off})
    assert status == 200 and (kept["ok"] or all(p.get("code") for p in kept["problems"])), \
        json.dumps(kept)[:600]
    assert {p["path"] for p in kept.get("problems") or []} == \
        {p["path"] for p in ok.get("problems") or []}, "nothing refused that was accepted"
    assert kept["definition"]["parameters"]["delegation"]["enabled"] is True
    # A lead that is no delegated workflow's (a Lead Reviewer) still needs
    # delegation on: turning it off adds a refusal on the lead's own profile.
    lr = json.loads(json.dumps(params))
    lr["agents"] = {k: v for k, v in lr["agents"].items() if v.get("parent") != "builder-a"}
    lr["agents"]["builder-a"] = {**lr["agents"]["builder-a"], "profile": "builder", "edited": True}
    lr["stack"] = ["implement" if x == "implement-delegated" else x for x in lr["stack"]]
    lr["agents"]["design-reviewer"] = {**lr["agents"]["design-reviewer"], "profile": "lead-reviewer",
                                       "edited": True}
    status, ok2 = _api(world, "POST", "/api/workflow/check", {"version": 4, "parameters": lr})
    lr["delegation"] = {**lr["delegation"], "enabled": False}
    status, refused = _api(world, "POST", "/api/workflow/check", {"version": 4, "parameters": lr})
    before = {p["path"] for p in ok2.get("problems") or []}
    after = {p["path"] for p in refused["problems"]}
    assert not refused["ok"] and "parameters.agents.design-reviewer.profile" in after - before, refused
