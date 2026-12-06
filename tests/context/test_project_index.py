# tests/context/test_project_index.py
# Purpose: Checks the derived project context index (harness.context.project_index) and its background indexer: schema and file modes, upsert by key, re-extraction only on a changed fingerprint, restart, rebuild of a damaged file, the search without FTS5, forgetting a deleted conversation, no resurrection of deleted owners, search limited to the named conversations, supersession links, concurrent writers and search in other languages.
# Used by: pytest (scripts/run_tests.py collects it).
# Worlds are synthetic and isolated (tests/support/project_index_world.py). No model,
# provider, network or git.

from __future__ import annotations

import sqlite3
import stat
import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from harness.context import project_index as pi
from harness.context import project_indexer
from harness.context import project_sources as ps
from harness.decide import conversation_trash, spec_session
from harness.record import events
from tests.support import project_index_world as pw


# A world: tickets root, runs root, two conversations with runs and the roots list.
@pytest.fixture
def world(tmp_path):
    t, r = tmp_path / "tickets", tmp_path / "runs"
    t.mkdir()
    r.mkdir()
    a = pw.session(t, "Build the CSV export endpoint for invoices.",
                   [("spec", "Which delimiter?"), ("human", "Use semicolons for the export.")])
    b = pw.session(t, "Speed up the parser of the invoice importer.",
                   [("spec", "Profiling first.")])
    run_a = pw.run(r, "run-1a0000000001", sid=a.session_id, objective="CSV export",
                   evs=[pw.outcome()])
    return SimpleNamespace(t=t, r=r, a=a.session_id, b=b.session_id, run_a=run_a,
                           roots=[("live", r)])


# Returns: Every item key of the index.
def _keys(idx) -> set[str]:
    return {r[0] for r in idx._db.execute("SELECT key FROM items")}


# The schema, its version and full-text search are recorded; the folder is 0700 and the
# file 0600.
def test_schema_and_modes(world):
    idx = pi.Index.open(world.t)
    names = {r[0] for r in idx._db.execute("SELECT name FROM sqlite_master")}
    assert {"meta", "sources", "runs", "items", "supersessions", "forgotten"} <= names
    assert ("items_fts" in names) == idx.fts
    meta = dict(idx._db.execute("SELECT k, v FROM meta").fetchall())
    assert meta["schema"] == pi.SCHEMA and meta["fts"] == ("1" if idx.fts else "0")
    assert stat.S_IMODE(idx.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(idx.path.parent.stat().st_mode) == 0o700
    assert idx.path == world.t / "context" / "index.sqlite3"
    st = idx.state()
    assert st["ready"] is False and st["known"] == 0
    idx.close()


# A first scan extracts every source; the next extracts nothing; a changed conversation is
# extracted again alone, its unchanged items keep their keys.
def test_fingerprint_reextracts_only_changed(world):
    idx = pi.Index.open(world.t)
    first = idx.scan(world.t, world.roots)
    assert first["changed"] == 3 and first["pending"] == 0
    st = idx.state()
    assert st["ready"] and st["indexed"] == st["known"] == 3
    keys = _keys(idx)
    assert f"s:{world.a}:goal" in keys and "r:run-1a0000000001:summary" in keys
    assert idx.scan(world.t, world.roots)["changed"] == 0
    s = spec_session.load(world.t, world.a)
    spec_session.append(s, "human", "Add a total row too.", request_id="r-more")
    spec_session.save(s, world.t)
    again = idx.scan(world.t, world.roots)
    assert again["changed"] == 1
    rows = idx._db.execute("SELECT source, indexed_at FROM sources").fetchall()
    assert len(rows) == 3
    after = _keys(idx)
    assert keys < after
    assert any(k.startswith(f"s:{world.a}:m:") and "r-more" in k for k in after)
    idx.close()


# Items, keys and fingerprints survive a restart: the reopened index scans nothing again.
def test_restart_keeps_items(world):
    idx = pi.Index.open(world.t)
    idx.scan(world.t, world.roots)
    keys = _keys(idx)
    idx.close()
    again = pi.Index.open(world.t)
    assert _keys(again) == keys
    assert again.scan(world.t, world.roots)["changed"] == 0
    assert again.item(f"s:{world.a}:goal")["text"].startswith("Build the CSV export")
    again.close()


# A file that is not an index, or another schema, is moved aside and rebuilt from the records.
@pytest.mark.parametrize("damage", ["garbage", "schema"])
def test_damaged_index_rebuilt(world, damage):
    idx = pi.Index.open(world.t)
    idx.scan(world.t, world.roots)
    keys = _keys(idx)
    idx.close()
    path = pi.path_of(world.t)
    if damage == "garbage":
        for suffix in ("-wal", "-shm"):
            (path.parent / (path.name + suffix)).unlink(missing_ok=True)
        path.write_bytes(b"this is not a database" * 100)
    else:
        db = sqlite3.connect(path)
        db.execute("UPDATE meta SET v = '0' WHERE k = 'schema'")
        db.commit()
        db.close()
    idx = pi.Index.open(world.t)
    assert list(path.parent.glob("index.sqlite3.damaged-*"))
    assert idx.state()["known"] == 0
    assert idx.scan(world.t, world.roots)["changed"] == 3
    assert _keys(idx) == keys
    idx.close()


# Damage found while the index is in use: the query answers empty and the file is rebuilt.
def test_damage_during_use_rebuilds(world, monkeypatch):
    idx = pi.Index.open(world.t)
    idx.scan(world.t, world.roots)

    # A connection whose queries fail as a damaged file's do.
    class Broken:
        in_transaction = False

        def execute(self, *a, **kw):
            raise sqlite3.DatabaseError("database disk image is malformed")

        def close(self):
            pass
    idx._db = Broken()
    assert idx.items_of({world.a}) == []
    assert list(pi.path_of(world.t).parent.glob("index.sqlite3.damaged-*"))
    assert idx.scan(world.t, world.roots)["changed"] == 3
    assert idx.items_of({world.a})
    idx.close()


# Without FTS5 the index keeps a term table and ranks by its own BM25: the same API; an index
# made with FTS5 is rebuilt when FTS5 is gone.
def test_fallback_without_fts5(world, monkeypatch):
    idx = pi.Index.open(world.t)
    idx.scan(world.t, world.roots)
    idx.close()
    monkeypatch.setitem(pi._FTS, "ok", False)
    idx = pi.Index.open(world.t)
    assert idx.fts is False
    names = {r[0] for r in idx._db.execute("SELECT name FROM sqlite_master")}
    assert "terms" in names and "items_fts" not in names
    idx.scan(world.t, world.roots)
    got = idx.candidates(["semicolons", "export"], {world.a, world.b})
    assert got and got[0]["conversation_id"] == world.a
    assert "semicolons" in got[0]["matched"]
    assert all(g["bm25"] <= 0 for g in got)
    assert [g["bm25"] for g in got] == sorted(g["bm25"] for g in got)
    assert idx.candidates(["parser"], {world.a}) == []
    assert idx.candidates(["parser"], {world.b})[0]["conversation_id"] == world.b
    idx.close()


# The search reads only the conversations named: identical words elsewhere are never found,
# and search syntax in a query is only words.
def test_candidates_limited_to_named_conversations(world):
    other = pw.session(world.t, "Build the CSV export endpoint for invoices.")
    idx = pi.Index.open(world.t)
    idx.scan(world.t, world.roots)
    got = idx.candidates(["csv", "export", "invoices"], {world.a})
    assert got and {g["conversation_id"] for g in got} == {world.a}
    assert all(other.session_id not in g["key"] for g in got)
    assert idx.candidates(['csv" OR text:*', "NEAR(", "-"], {world.a})
    assert idx.candidates(["csv"], set()) == []
    assert idx.titles({world.a, "run-1a0000000001"})[world.a].startswith("Build the CSV")
    assert idx.runs_of(world.a) == ["run-1a0000000001"]
    assert idx.source_states({world.a, world.b}) == {world.a: "ok", world.b: "ok"}
    idx.close()


# Forgetting a deleted conversation drops its session's and its runs' items, and a later scan
# does not index them again although the run folder stays.
def test_forget_conversation(world):
    idx = pi.Index.open(world.t)
    idx.scan(world.t, world.roots)
    n = idx.forget_conversation(world.a)
    assert n > 0
    assert not [k for k in _keys(idx) if world.a in k or "run-1a0000000001" in k]
    idx.scan(world.t, world.roots)
    assert not [k for k in _keys(idx) if world.a in k or "run-1a0000000001" in k]
    assert world.run_a.is_dir()
    assert idx.items_of({world.b})
    idx.close()


# A conversation deleted permanently (journal) is never indexed: its kept runs are not
# resurrected, and indexed items of it are dropped at the next scan.
def test_scan_never_resurrects_deleted_owner(world):
    idx = pi.Index.open(world.t)
    idx.scan(world.t, world.roots)
    conversation_trash.record(world.t, "deleted", world.a, at=datetime.now(UTC), by="you")
    conversation_trash.remove_files(world.t, world.a)
    out = idx.scan(world.t, world.roots)
    assert out["removed"] > 0
    assert not [k for k in _keys(idx) if "run-1a0000000001" in k or world.a in k]
    idx.close()
    fresh_root = world.t
    pi.path_of(fresh_root).unlink()
    for suffix in ("-wal", "-shm"):
        (pi.path_of(fresh_root).parent / ("index.sqlite3" + suffix)).unlink(missing_ok=True)
    idx = pi.Index.open(fresh_root)
    idx.scan(fresh_root, world.roots)
    assert not [k for k in _keys(idx) if "run-1a0000000001" in k]
    idx.close()


# Only the conversations in scope are extracted; the budget bounds a scan to what it has time
# for (at least one source) and the rest is pending.
def test_only_and_budget(world):
    idx = pi.Index.open(world.t)
    out = idx.scan(world.t, world.roots, only={world.b})
    assert out["changed"] == 1 and out["pending"] == 0
    assert {r[0] for r in idx._db.execute("SELECT DISTINCT conversation_id FROM items")} == {world.b}
    assert idx.state()["ready"] is False
    out = idx.scan(world.t, world.roots, budget_s=0.0)
    assert out["changed"] == 1 and out["pending"] == 1
    idx.close()


# A newer source's supersedes fill superseded_by on the older items in another source, and
# removing the newer source clears it.
def test_supersession_across_sources(world):
    row = {"id": "AC1", "text": "x", "status": "failing", "basis": "test"}
    pw.more(world.run_a, pw.completeness("cand-a", [row]))
    idx = pi.Index.open(world.t)
    child = pw.run(world.r, "run-1a0000000002", evs=[
        events.RevisionStarted(parent_run_id="run-1a0000000001", revision=2, request_id="q",
                               feedback="f", baseline={}),
        pw.completeness("cand-b", [{**row, "status": "covered", "state": "verified_by_check"}])])
    idx.scan(world.t, world.roots)
    old = idx.item("r:run-1a0000000001:cmp:cand-a:AC1")
    assert old["superseded_by"] == "r:run-1a0000000002:cmp:cand-b:AC1"
    assert idx.item("r:run-1a0000000002:cmp:cand-b:AC1")["supersedes"] == [
        "r:run-1a0000000001:cmp:cand-a:AC1"]
    import shutil

    shutil.rmtree(child)
    idx.scan(world.t, world.roots)
    assert idx.item("r:run-1a0000000001:cmp:cand-a:AC1")["superseded_by"] == ""
    idx.close()


# A run whose conversation changes (its session appears later) moves its items with it.
def test_owner_change_moves_items(world):
    pw.run(world.r, "run-1a0000000003", sid="spec-late00000001", objective="late")
    idx = pi.Index.open(world.t)
    idx.scan(world.t, world.roots)
    assert idx.item("r:run-1a0000000003:summary")["conversation_id"] == "run-1a0000000003"
    pw.session(world.t, "Late conversation", sid="spec-late00000001")
    idx.scan(world.t, world.roots)
    assert idx.item("r:run-1a0000000003:summary")["conversation_id"] == "spec-late00000001"
    idx.close()


# Two writers at once (each its own connection, as two processes would be) leave one
# consistent index: no error, each key once.
def test_concurrent_writers(world):
    for i in range(30):
        pw.session(world.t, f"Conversation {i} about invoices", [("human", f"detail {i}")])
    errors: list[BaseException] = []
    outs: list[dict] = []

    # Scans with its own index connection.
    def scan():
        try:
            idx = pi.Index.open(world.t)
            outs.append(idx.scan(world.t, world.roots, budget_s=30))
            idx.close()
        except BaseException as exc:  # noqa: BLE001 - reported by the test
            errors.append(exc)
    threads = [threading.Thread(target=scan) for _ in range(3)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(60)
    assert not errors
    idx = pi.Index.open(world.t)
    assert idx.state()["ready"]
    n = idx._db.execute("SELECT count(*), count(DISTINCT key) FROM items").fetchone()
    assert n[0] == n[1] > 0
    if idx.fts:
        hits = idx._db.execute("SELECT count(*) FROM items_fts WHERE items_fts MATCH 'invoices'"
                               ).fetchone()[0]
        assert hits == idx._db.execute(
            "SELECT count(*) FROM items WHERE text LIKE '%invoice%' OR title LIKE '%invoice%'"
        ).fetchone()[0]
    idx.close()


# The background indexer builds after start, passes again soon after a wake, and stops.
def test_indexer_start_wake_stop(world):
    state = SimpleNamespace(tickets_root=world.t, roots=world.roots)
    ix = project_indexer.Indexer(state, every=30.0, debounce=0.05)
    ix.start()
    try:
        _until(lambda: ix.status()["ready"])
        before = ix.passes
        pw.session(world.t, "A new conversation about refunds")
        ix.wake()
        _until(lambda: ix.passes > before)
        idx = pi.Index.open(world.t)
        assert any("refunds" in d["text"] for d in idx.candidates(
            ["refunds"], set(idx.titles(set(_all_cids(idx))))))
        idx.close()
    finally:
        ix.stop(wait=5)
    assert not ix._thread.is_alive()
    assert project_indexer.roots_of(SimpleNamespace(runs_root=world.r,
                                                    resolved_archive_root=world.r / "a")) == [
        ("live", world.r), ("archive", world.r / "a")]


# Returns: every conversation id the index knows.
def _all_cids(idx) -> list[str]:
    return [r[0] for r in idx._db.execute("SELECT DISTINCT conversation_id FROM sources")]


# Waits up to 20 s for cond().
def _until(cond) -> None:
    end = time.monotonic() + 20
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached")


# The extractor version is part of freshness: a new version extracts everything again.
def test_extractor_version_bump(world, monkeypatch):
    idx = pi.Index.open(world.t)
    idx.scan(world.t, world.roots)
    monkeypatch.setattr(ps, "EXTRACTOR", ps.EXTRACTOR + 1)
    assert idx.state()["ready"] is False
    assert idx.scan(world.t, world.roots)["changed"] == 3
    idx.close()


# A search in another language finds its conversation, with full-text search and without:
# Chinese and Japanese by part of a run of characters (indexed as pairs of characters), Spanish
# with or without its accents; an English search finds what it found before.
@pytest.mark.parametrize("fts", [True, False])
def test_search_in_other_languages(world, monkeypatch, fts):
    if not fts:
        monkeypatch.setitem(pi._FTS, "ok", False)
    zh = pw.session(world.t, "构建发票数据仪表板。")
    ja = pw.session(world.t, "請求書のエクスポートを高速化する。")
    es = pw.session(world.t, "Cambiar la configuración del servidor de facturas.")
    every = {world.a, world.b, zh.session_id, ja.session_id, es.session_id}
    idx = pi.Index.open(world.t)
    if fts and not idx.fts:
        pytest.skip("this SQLite has no FTS5")
    idx.scan(world.t, world.roots)
    assert idx.candidates(["数据"], every)[0]["conversation_id"] == zh.session_id
    assert idx.candidates(["エクスポート"], every)[0]["conversation_id"] == ja.session_id
    for said in ("configuración", "configuracion"):
        assert idx.candidates([said], every)[0]["conversation_id"] == es.session_id
    got = idx.candidates(["semicolons", "export"], every)
    assert got[0]["conversation_id"] == world.a and "semicolons" in got[0]["matched"]
    idx.close()


# Haskap's short acknowledgement or stated intention is conversation in any language it answers
# in, never a project item; a reply with substance is one, in English as before.
@pytest.mark.parametrize("text,kept", [
    ("Alles klar, ich werde das in den Tests prüfen und dann melden.", False),
    ("了解しました。テストを確認してから報告します。お待ちください。", False),
    ("好的，我会先检查测试然后再告诉你结果。", False),
    ("D'accord, je vais regarder les tests et vous dire ce que je trouve.", False),
    ("The parser drops trailing whitespace in quoted CSV fields since version 2.", True),
    ("Noted, I will look at it.", False),
])
def test_chatter_is_not_an_item_in_any_language(text, kept):
    from harness.context import project_sources

    assert project_sources.substantive(text) is kept
