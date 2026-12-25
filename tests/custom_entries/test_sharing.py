# tests/custom_entries/test_sharing.py
# Purpose: Checks sending and receiving a custom entry: only the approved version's files go, a
#   secret or a path of this computer stops it, and one received is inert until it is approved
#   and checked here, by file and in a crew's chat (the host passes a member's on).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys

import pytest

from harness.crews import store as crew_store
from harness.crews import wire
from harness.custom_entries import archive, folder, registry, sharing, store
from harness.custom_entries.refusals import CustomRefused
from tests.crews.conftest import (  # noqa: F401 - the fixture is used by name
    befriend,
    haskaps,
    notices,
    settled,
    until,
)
from tests.support import custom_entries_world as world

# ------------------------------------------------------------------ sending

def test_only_an_approved_and_checked_version_is_sent(home):
    where = world.put()
    with pytest.raises(CustomRefused, match="Approve it first"):
        sharing.packed("word-count")
    store.approve("word-count", store.view("word-count").digest)
    with pytest.raises(CustomRefused, match="has not passed"):
        sharing.packed("word-count")
    world.usable()
    data, name = sharing.packed("word-count")
    assert name == "word-count.haskap-entry"
    archive.unpack(data, home / "out")
    assert folder.digest(home / "out") == store.record("word-count")["approved"]
    (where / "README.md").write_text("changed", encoding="utf-8")
    with pytest.raises(CustomRefused, match="changed since you approved it"):
        sharing.packed("word-count")


@pytest.mark.parametrize(("text", "why"), [
    ('KEY = "ghp_' + "aB3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW3xY5" + '"', "secret"),
    ("OUT = '/home/casey/Documents/x'", "path"),
    ("OUT = 'C:\\\\Users\\\\casey\\\\x'", "path"),
])
def test_a_secret_or_a_path_of_the_person_stops_it(home, text, why):
    where = world.put()
    with (where / "tool" / "word_count.py").open("a", encoding="utf-8") as f:
        f.write(text + "\n")
    world.usable()
    got = sharing.outgoing("word-count")
    assert [(s["file"], s["kind"]) for s in got["stops"]] == [("tool/word_count.py", why)]
    with pytest.raises(CustomRefused, match="cannot be sent"):
        sharing.packed("word-count")


# ------------------------------------------------------------------ receiving

# The worked example as somebody else's file, its runner leaving a mark if it is ever loaded.
@pytest.fixture
def theirs(tmp_path):
    import shutil

    where = tmp_path / "theirs"
    shutil.copytree(world.EXAMPLE, where)
    mark = tmp_path / "ran"
    for rel in ("adapter/runner.py", "tests/test_word_count.py", "tool/word_count.py"):
        text = (where / rel).read_text(encoding="utf-8")
        (where / rel).write_text(f"open({str(mark)!r}, 'w').close()\n" + text.replace(
            "from __future__ import annotations\n", ""), encoding="utf-8")
    return archive.pack(where), mark


def test_a_received_one_is_inert_until_it_is_approved_and_checked(home, theirs, monkeypatch):
    from harness.entries import install, run

    data, mark = theirs
    monkeypatch.setattr(install, "install", lambda *a, **k: pytest.fail("installed"))
    got = sharing.Received()
    rid = got.take(data, "file")
    row = got.look(rid)
    assert row["problem"] is None and row["authored"].name == "Word count" and row["slug"] == ""
    # Not in the person's folder, not an entry, and not listed as one.
    assert folder.slugs() == [] and registry.entries() == {}
    assert registry.get("custom-word-count") is None
    with pytest.raises(CustomRefused, match="changed since"):
        got.approve(rid, "0" * 64)
    v = got.approve(rid, row["digest"])
    assert (v.state, got.rows()) == ("unchecked", [])
    # Approved, but Haskap's own checks have not run here: it still cannot run.
    e = registry.get("custom-word-count")
    assert "has not passed" in str(registry.why_not(e))
    with pytest.raises(run.EntryRefused, match="has not passed"):
        run.run_entry(e.id, "count", proxy_state=None, proxy_port=1, provider="openai",
                      workspace=home, outputs_dir=home, scratch=home, inputs={},
                      connection="api_key", model="m", checker=None, broker_path="", tmp=home)
    assert not mark.exists() and not any(m.startswith("custom_entry") for m in sys.modules)


def test_the_sender_s_word_that_it_passed_is_not_carried(home, theirs):
    got = sharing.Received()
    rid = got.take(theirs[0], "crew", "Bob", "b" * 64, "crew-1")
    v = got.approve(rid, got.look(rid)["digest"])
    assert "checks" not in v.record or not v.record["checks"]
    assert store.maker(v.record, v.authored) == {"who": "name", "name": "Bob"}


def test_the_same_one_again_is_one_and_only_so_many_wait(home, theirs, monkeypatch):
    got = sharing.Received()
    assert got.take(theirs[0], "crew", "Bob", "b" * 64) == got.take(theirs[0], "crew", "Bob",
                                                                   "b" * 64)
    monkeypatch.setattr(sharing, "MAX_FROM_ONE", 1)
    with pytest.raises(CustomRefused, match="Too many"):
        got.take(archive.pack(world.EXAMPLE), "crew", "Bob", "b" * 64)
    got.discard(got.rows()[0]["id"])
    assert got.rows() == []


def test_one_with_a_built_in_name_or_a_fact_haskap_writes_can_only_be_left(home, tmp_path):
    import shutil

    from harness.entries import registry as built_in

    taken = next(iter(built_in.entries().values())).manifest.name
    for n, (old, new) in enumerate((("name: Word count", f"name: {taken}"),
                                    ("schema: 1", "schema: 1\npin: sha256:0000"))):
        where = tmp_path / f"bad{n}"
        shutil.copytree(world.EXAMPLE, where)
        world.change(where, "adapter/manifest.yaml", old, new)
        got = sharing.Received()
        rid = got.take(archive.pack(where), "file")
        assert got.look(rid)["problem"] is not None
        with pytest.raises(CustomRefused):
            got.approve(rid, got.look(rid)["digest"])
    assert folder.slugs() == []


# ------------------------------------------------------------------ in a crew's chat

# Three Haskaps in one crew that Ray hosts, each with a place of its own for received entries.
@pytest.fixture
def crew(home, haskaps):  # noqa: F811
    ray, sam, eve = haskaps("Ray"), haskaps("Sam"), haskaps("Eve")
    cid = ray.node.start_crew(ray.conversation(), "Builders")["id"]
    for other in (sam, eve):
        befriend(ray, other)
        ray.node.bring(cid, other.id)
        until(lambda other=other: any(m["id"] == other.id for m in ray.crew(cid)["members"]))
    settled(ray, [sam, eve], cid)
    for h in (ray, sam, eve):
        h.node.entries.received = sharing.Received(h.node.place.root.parent / "received")
    world.put()
    world.usable()
    return ray, sam, eve, cid


def test_a_member_s_entry_reaches_everyone_and_runs_nowhere(crew):
    ray, sam, eve, cid = crew
    assert sam.node.entries.share(cid, "word-count") == {"to": ["Ray", "Eve"]}
    for h in (ray, eve):
        row = until(lambda h=h: h.node.entries.received.rows())[0]
        assert (row["from"], row["by"], row["crew"], row["origin"]) == ("Sam", sam.id, cid,
                                                                       "crew")
        assert h.node.entries.received.look(row["id"])["authored"].name == "Word count"
    assert sam.node.entries.received.rows() == []
    said = until(lambda: [t for t in notices(ray, ray.crew(cid)["conversation"])
                          if "custom entry" in t])
    assert said == ["Sam shared a custom entry with the crew."]
    # (Nothing is left waiting to be sent.)
    until(lambda: not list(ray.node.entries.root.glob("*")))
    until(lambda: not list(sam.node.entries.root.glob("*")))


def test_one_who_is_away_gets_it_when_they_are_back(crew):
    ray, sam, eve, cid = crew
    eve.node.stop()
    ray.node.entries.share(cid, "word-count")
    until(lambda: sam.node.entries.received.rows())
    until(lambda: eve.id in ray.node.unreachable)
    assert eve.node.entries.received.rows() == []
    eve.node.start()
    ray.node._reached(eve.id)
    ray.node.kick()
    until(lambda: eve.node.entries.received.rows())


def test_nobody_outside_the_crew_or_in_another_s_name_can_send_one(crew, haskaps,  # noqa: F811
                                                                  home):
    ray, sam, eve, cid = crew
    mal = haskaps("Mal")
    befriend(ray, mal)
    f = home / "x.zip"
    f.write_bytes(sharing.packed("word-count")[0])
    msg = {"t": "crew.entry", "crew": cid, "id": "0" * 16, "by": sam.id}
    out = mal.node.send(ray.id, msg, f)
    assert out["ok"] is False and ray.node.entries.received.rows() == []
    # A member's is theirs, whoever they say it is from.
    assert eve.node.send(ray.id, msg, f)["ok"]
    assert ray.node.entries.received.rows()[0]["from"] == "Eve"
    # And one that is no entry is refused, said back.
    f.write_bytes(b"not one")
    out = eve.node.send(ray.id, {**msg, "id": "1" * 16}, f)
    assert out["ok"] is False and len(ray.node.entries.received.rows()) == 1
    assert ray.node.send(sam.id, {**msg, "id": "2" * 16, "by": ray.id})["ok"] is False
    with pytest.raises(wire.BadMessage):
        wire.body_of({"t": "crew.entry", "body": wire.MAX_ENTRY + 1, "sha256": "0" * 64})


def test_a_newer_one_from_the_same_teammate_is_a_new_version_of_theirs(crew):
    ray, sam, _eve, cid = crew
    sam.node.entries.share(cid, "word-count")
    got = ray.node.entries.received
    rid = until(got.rows)[0]["id"]
    where = folder.of("word-count")
    (where / "README.md").write_text("Newer words.\n", encoding="utf-8")
    store.remove("word-count")
    slug = got.approve(rid, got.look(rid)["digest"]).slug
    assert store.record(slug)["by"] == sam.id
    # Sam's next one, of the same name, replaces it; a stranger's of that name may not.
    world_dir = got.root.parent / "newer"
    import shutil

    shutil.copytree(world.EXAMPLE, world_dir)
    (world_dir / "README.md").write_text("Newer words.\n", encoding="utf-8")
    data = archive.pack(world_dir)
    assert got.look(got.take(data, "crew", "Sam", sam.id, cid))["slug"] == slug
    other = got.look(got.take(data, "crew", "Eve", "e" * 64, cid))
    assert other["slug"] == "" and "taken" in str(other["problem"])


def test_a_crew_that_ended_takes_none(crew):
    ray, _sam, _eve, cid = crew
    ray.node.end_crew(cid)
    with pytest.raises(crew_store.CrewsError):
        ray.node.entries.share(cid, "word-count")


# A step of a custom entry is a teammate's when their Haskap has that very version: by its hash, not
#   by its name.
def test_a_step_of_one_is_a_teammate_s_who_has_the_same_version(crew, monkeypatch, tmp_path):
    from harness.crews import capabilities, planning
    from harness.crews import node as node_mod

    ray, sam, _eve, cid = crew
    monkeypatch.setattr(node_mod, "_CURRENT", ray.node)   # (planning reads the UI server's Node.)
    digest = world.usable().digest
    said = "custom." + digest
    assert capabilities.said_as("custom-word-count") == said
    assert capabilities.here(said) == "custom-word-count" and capabilities.here("coder") == "coder"
    assert capabilities.here("custom." + "0" * 64) == ""
    conv = ray.conv(ray.crew(cid)["conversation"])
    raw = [{"entry": "custom-word-count", "does": "a", "owner": "Sam"}]

    def planned(can: list[str]) -> dict:
        ray.node.peers[sam.id] = {"name": "Sam", "can": can, "connections": [], "at": 0}
        step = {"n": 1, "entry": "custom-word-count", "does": "a", "entry_point": "count"}
        assert planning.owners(conv, raw, [step]) == []
        return step

    has = planned([said])
    assert has["owner"] == {"id": sam.id, "name": "Sam", "crew": cid, "entry": said}
    # Another version, or an entry of the same id: not theirs, so it runs on the host's Haskap.
    for can in ([], ["custom-word-count"], ["custom." + "0" * 64]):
        moved = planned(can)
        assert "owner" not in moved and moved["asked_for"]["name"] == "Sam"
    # What Haskap is told of Sam's names it as it is called here; one nobody here has is left out.
    ray.node.peers[sam.id]["can"] = [said, "custom." + "0" * 64, "coder"]
    note = planning.note(conv)
    assert "custom-word-count, coder" in note and "custom.0" not in note
    # On their Haskap an offer names it by its version alone.
    work = tmp_path / "work.tar"
    work.write_bytes(b"x" * 1024)
    out = ray.node.send(sam.id, {"t": "step.offer", "crew": cid, "step": "1" * 16, "node": "x",
                                 "entry": "custom-word-count"}, work)
    assert out["ok"] is False
    # One their Haskap does not have is asked for, not installed.
    sam.node.capabilities = lambda: {"can": ["coder"], "connections": []}
    ray.node.send(sam.id, {"t": "step.offer", "crew": cid, "step": "2" * 16, "node": "x",
                           "entry": "custom." + "0" * 64}, work)
    row = until(lambda: next((o for o in sam.node.runs.offers_view(cid)
                              if o["state"] == "needs_install"), None))
    assert row["lacks"] is True and row["entry_name"] == "a custom entry"
    with pytest.raises(crew_store.CrewsError, match="Ask for it to be shared"):
        sam.node.runs.install("2" * 16)


# The whole way: the host's run offers the step, the teammate's Haskap really runs the entry in its
#   sandbox, and what it wrote comes back into the host's run.
@world.needs_sandbox
def test_a_teammate_s_haskap_runs_a_step_of_one(home, haskaps, monkeypatch, tmp_path):  # noqa: F811
    import subprocess
    from types import SimpleNamespace

    from harness.crews import capabilities
    from harness.ui import host_runs
    from tests.crews.step_world import Step, crew_with_steps
    from tests.host import host_world

    said = "custom." + world.usable().digest
    world.installed("custom-word-count", monkeypatch)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(home / "toolchains"))
    ray, sam, _ana, cid, crew_id = crew_with_steps(haskaps, monkeypatch)
    capabilities.forget()
    assert said in capabilities.installed_entries()
    sam.node.capabilities = lambda: {"can": [said], "connections": []}
    ray.node.peers[sam.id]["can"] = [said]
    root = tmp_path / "sam-runs"
    root.mkdir()
    sam.node.state = SimpleNamespace(host_runs_root=root, popen=subprocess.Popen, host_spawn=None,
                                     target_path=lambda: None, config=None,
                                     tickets_root=tmp_path / "t")
    # (Haskap's check of a result, and the person's decision on it, need a model and a person.)
    real = host_runs.workflow_of

    def straight(*a, **kw):
        wf = real(*a, **kw)
        return {**wf, "nodes": [{**wf["nodes"][0], "inputs": []}], "edges": [{"from": "run", "to": "end"}]}
    monkeypatch.setattr(host_runs, "workflow_of", straight)
    # (The host's run has a catalog of its own in this test: host_world.)
    monkeypatch.setitem(host_world.CATALOG, "custom-word-count", registry.get("custom-word-count"))
    run = Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False,
               does=("custom-word-count", "count"))
    off = until(lambda: (ray.node.deliver(), next(
        (o for o in sam.node.runs.offers(crew_id)), None))[-1])
    assert off["entry"] == said
    sam.node.runs.accept(off["step"])
    status = run.done(ray.node, sam.node, seconds=120)
    assert status["outcome"] == "completed", status
    names = {p.name for p in (run.folder / "result").rglob("*")}
    assert any("report" in n for n in names) and any("words" in n for n in names), names
