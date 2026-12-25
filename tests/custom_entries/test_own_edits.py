# tests/custom_entries/test_own_edits.py
# Purpose: Checks what happens to a custom entry whose folder changes: one the person made here goes on
#   working while Haskap checks their change by itself, and asks only when it can access more; one
#   they were sent waits for them after any change; one tried without an account is tried again
#   once it is connected; and a run with keys saved for runs takes one like any entry.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import time

import pytest

from harness.custom_entries import making, registry, store
from harness.entries import accounts
from tests.support import custom_entries_world as world

ID = "custom-word-count"
HOSTS = ("hosts: []", "hosts: [example.com]")


# What a check of an entry would start, recorded instead: the slugs.
@pytest.fixture
def asked(home, monkeypatch):
    out = []
    monkeypatch.setattr(making, "live_run", lambda state, slug: "")
    monkeypatch.setattr(making, "check", lambda state, slug, body=None: (
        out.append(slug), (202, {"run_id": "r"}))[1])
    monkeypatch.setattr(making, "SETTLE_S", 0.0)
    return out


def test_one_made_here_goes_on_working_while_its_edit_is_checked(home, asked):
    before = world.usable(origin="made").digest
    where = store.folder.of("word-count")
    world.change(where, "tool/word_count.py", "found = count(", "found = 1 / 0 or count(")
    v = store.view("word-count")
    assert (v.state, v.works) == ("edited", before)
    e = registry.get(ID)
    assert e.digest == before and registry.why_not(e) is None
    assert making.keep_current(None) == ["word-count"] == asked
    # It does not pass: the version from before goes on, and it is not checked again by itself.
    store.checked("word-count", store.keep_edited("word-count"), ["it did not finish"])
    assert store.view("word-count").state == "edited" and registry.get(ID).digest == before
    assert making.keep_current(None) == []
    # Corrected, it passes, and is what runs from then on: nothing was asked.
    world.change(where, "tool/word_count.py", "found = 1 / 0 or count(", "found =  count(")
    assert making.keep_current(None) == ["word-count"]
    now = store.keep_edited("word-count")
    store.checked("word-count", now, [])
    assert store.view("word-count").state == "ready" and registry.get(ID).digest == now != before


def test_it_asks_only_when_an_edit_can_access_more(home, asked):
    before = world.usable(origin="made").digest
    where = store.folder.of("word-count")
    world.change(where, "adapter/manifest.yaml", *HOSTS)
    v = store.view("word-count")
    assert (v.state, v.works) == ("changed", before)
    assert registry.why_not(registry.get(ID)) is None           # (The one from before goes on.)
    assert making.keep_current(None) == []
    # Approved with what it can access now. Taking it away again is no question.
    store.approve("word-count", v.digest)
    store.checked("word-count", v.digest, [])
    world.change(where, "adapter/manifest.yaml", *reversed(HOSTS))
    assert store.view("word-count").state == "edited"


def test_one_that_was_sent_waits_after_any_change(home, asked):
    world.usable(origin="file", sender="Sam")
    where = store.folder.of("word-count")
    with (where / "README.md").open("a", encoding="utf-8") as f:
        f.write("\nMore.\n")
    assert store.view("word-count").state == "changed"
    assert "changed since you approved it" in str(registry.why_not(registry.get(ID)))
    assert making.keep_current(None) == []


# The whole way, with the real checks: the edit is tried in the sandbox and then used.
@world.needs_sandbox
def test_an_edit_that_passes_its_checks_is_used(home, monkeypatch, capsys):
    world.with_uv(monkeypatch)
    before = world.usable(origin="made").digest
    where = store.folder.of("word-count")
    with (where / "README.md").open("a", encoding="utf-8") as f:
        f.write("\nMore.\n")
    new = store.keep_edited("word-count")
    wf = making.check_workflow("word-count", "Word count", new)
    assert world.host_run(home, wf)[0] == 0, capsys.readouterr()
    v = store.view("word-count")
    assert (v.state, v.digest) == ("ready", new) and new != before
    # One that breaks it is not, and what is wrong is kept to be said.
    world.change(where, "tool/word_count.py", "found = count(", "found = 1 / 0 or count(")
    bad = store.keep_edited("word-count")
    wf = making.check_workflow("word-count", "Word count", bad)
    assert world.host_run(home, wf, run_id="host-20260101-000001-abcdef")[0] == 1
    v = store.view("word-count")
    assert (v.state, v.works) == ("edited", new) and v.record["checks"][bad]["problems"]


CRM = {"accounts": [{"id": "my-crm", "name": "My CRM", "what": "Reads its contacts.",
                     "fields": [{"env": "CRM_TOKEN", "label": "API token"}]}],
       "account_use": {"my-crm": {"required": True, "why": "to read contacts"}}}


@world.needs_sandbox
def test_what_needs_an_account_is_tried_once_it_is_connected(home, asked, monkeypatch, capsys):
    world.with_uv(monkeypatch)
    world.write("crm", CRM, '["/bin/sh", ctx.entry.source_dir / "go.sh", '
                            'ctx.outputs_dir / "out.txt"]',
                {"tool/go.sh": 'test -n "$CRM_TOKEN" && echo ok > "$1"\n'})
    store.came_from("crm", "made")
    digest = store.approve("crm", store.view("crm").digest).digest
    wf = making.check_workflow("crm", "Crm", digest)
    assert world.host_run(home, wf)[0] == 0, capsys.readouterr()
    v = store.view("crm")
    assert v.state == "ready" and v.record["checks"][digest]["untried"]
    assert making.keep_current(None) == []
    time.sleep(0.05)
    accounts.save("custom-crm.my-crm", {"CRM_TOKEN": "crm-stand-in"})
    assert making.keep_current(None) == ["crm"]
    assert world.host_run(home, wf, run_id="host-20260101-000001-abcdef")[0] == 0
    assert not store.record("crm")["checks"][digest].get("untried")


def test_a_run_with_keys_saved_for_runs_takes_one_like_any_entry(home):
    from harness.ui import plan_runs

    world.usable()
    v = {"plan": [{"n": 1, "entry": ID}]}
    assert plan_runs.run_keys_refusal(v) == plan_runs.run_keys_refusal(
        {"plan": [{"n": 1, "entry": "ruff"}]})


# One the making agent finished without asking for packages needs no lock from it.
def test_a_python_entry_without_packages_gets_its_empty_lock(home):
    from harness.custom_entries import locks

    where = world.put()
    (where / "adapter" / "requirements.lock").unlink()
    assert locks.write(where) == ["adapter/requirements.lock"]
    assert store.view("word-count").problem is None


