# tests/context/test_project_index_scale.py
# Purpose: Measures the project context index at scale: 1000 conversations with long histories (60 messages and 2 runs each), searched as projects of 1, 10, 100, 500 and 1000 conversations; bounded results, the 2 relevant conversations found among hundreds, incremental rescans and a restart.
# Used by: pytest (scripts/run_tests.py collects it).
# The world is synthetic and isolated (tests/support/project_index_world.py), its words drawn
# from a fixed vocabulary with a fixed seed. Timings (world, first build, rescans, restart,
# search per project size) are printed to the test output for the report; the assertions are
# about behaviour (what is read, what is found), with generous time ceilings only to catch a
# full reload. No model, provider, network or git.

from __future__ import annotations

import random
import time

from harness.context import project_index as pi
from harness.decide import spec_session
from tests.support import project_index_world as pw

CONVERSATIONS = 1000
TURNS = 60
SIZES = (1, 10, 100, 500, 1000)
_VOCAB = ("invoice", "report", "export", "import", "parser", "cache", "queue", "worker", "schema",
          "migration", "endpoint", "client", "server", "token", "latency", "throughput",
          "benchmark", "fixture", "regression", "review", "candidate", "branch", "commit",
          "merge", "deploy", "config", "logging", "metrics", "dashboard", "billing", "customer",
          "order", "payment", "refund", "shipping", "address", "checkout", "session", "retry",
          "timeout", "database", "index", "query", "table", "column", "filter", "sort", "page",
          "layout", "button", "form", "field")


# Returns: a sentence of n words from the vocabulary.
def _words(rng: random.Random, n: int) -> str:
    return " ".join(rng.choice(_VOCAB) for _ in range(n)).capitalize() + "."


# Prints one timing line to the test output.
def _say(capsys, text: str) -> None:
    with capsys.disabled():
        print(f"[project index scale] {text}")


# H and P10: 1000 long conversations with 2 runs each; the index builds in bounded steps, a
# rescan reads only what changed, a restart keeps everything, and every project size's search
# is bounded and finds the 2 relevant conversations first.
def test_scale_build_rescan_restart_and_search(tmp_path, capsys):
    rng = random.Random(38)
    t, r = tmp_path / "tickets", tmp_path / "runs"
    t.mkdir()
    r.mkdir()
    roots = [("live", r)]
    t0 = time.monotonic()
    sids: list[str] = []
    relevant: list[str] = []
    for i in range(CONVERSATIONS):
        turns = []
        for j in range(TURNS // 2 - 1):
            turns.append(("spec", _words(rng, 25)))
            turns.append(("human", _words(rng, 18)))
        turns.append(("spec", _words(rng, 25)))
        # Two conversations, far apart, hold the one fact the query is about.
        if i in (137, 862):
            turns.append(("human", ("The quaternion interpolation must use the zanzibar "
                                    "normalisation rather than the default one.")))
            relevant.append(f"spec-scale{i:07d}")
        s = pw.session(t, _words(rng, 12), turns, sid=f"spec-scale{i:07d}")
        sids.append(s.session_id)
        for k in (1, 2):
            pw.run(r, f"run-sc{i:06d}{k:02d}", sid=s.session_id, objective=_words(rng, 8),
                   evs=[pw.completeness("cand-a", [
                       {"id": f"AC{n}", "text": _words(rng, 10), "status": "covered",
                        "basis": "test", "state": "verified_by_check"} for n in (1, 2, 3)]),
                       pw.outcome()])
    _say(capsys, f"world: {CONVERSATIONS} conversations x {TURNS} messages + "
                 f"{2 * CONVERSATIONS} runs written in {time.monotonic() - t0:.1f} s")

    # First build: bounded steps (as the background indexer runs them) until nothing is left.
    idx = pi.Index.open(t)
    t0 = time.monotonic()
    steps = 0
    while True:
        out = idx.scan(t, roots, budget_s=2.0)
        steps += 1
        assert out["seconds"] < 30, out
        if out["pending"] == 0:
            break
    build = time.monotonic() - t0
    st = idx.state()
    assert st["ready"] and st["known"] == st["indexed"] == 3 * CONVERSATIONS
    items = idx._db.execute("SELECT count(*) FROM items").fetchone()[0]
    assert items <= CONVERSATIONS * 80 + 2 * CONVERSATIONS * 40
    size = pi.path_of(t).stat().st_size
    _say(capsys, f"first build: {build:.1f} s in {steps} bounded steps; {items} items; "
                 f"{size / 1e6:.1f} MB; fts={idx.fts}")

    # A rescan with nothing changed reads no record again.
    t0 = time.monotonic()
    out = idx.scan(t, roots)
    rescan = time.monotonic() - t0
    assert out["changed"] == 0 and out["removed"] == 0
    _say(capsys, f"rescan, nothing changed: {rescan * 1000:.0f} ms")
    assert rescan < 15

    # Three conversations change: exactly their sources are extracted again.
    for sid in sids[10:13]:
        s = spec_session.load(t, sid)
        spec_session.append(s, "human", "One more requirement about refunds.", request_id="x" + sid)
        spec_session.save(s, t)
    t0 = time.monotonic()
    out = idx.scan(t, roots)
    _say(capsys, f"rescan, 3 conversations changed: {(time.monotonic() - t0) * 1000:.0f} ms, "
                 f"changed={out['changed']}")
    assert out["changed"] == 3

    # The supervisor's freshness check for one project: only its conversations are looked at.
    t0 = time.monotonic()
    out = idx.scan(t, roots, only=set(sids[:100]), budget_s=1.5)
    _say(capsys, f"scoped freshness check (100 conversations): "
                 f"{(time.monotonic() - t0) * 1000:.0f} ms, changed={out['changed']}")
    assert out["changed"] == 0

    # Search per project size: bounded, eligible only; the 2 relevant first wherever present.
    terms = ["quaternion", "interpolation", "zanzibar", "normalisation", "default", "export"]
    for n in SIZES:
        members = set(sids[:n]) | (set(relevant) if n >= 100 else set())
        t0 = time.monotonic()
        got = idx.candidates(terms, members, limit=200)
        ms = (time.monotonic() - t0) * 1000
        assert len(got) <= 200
        assert {g["conversation_id"] for g in got} <= members
        if n >= 100:
            top = {g["conversation_id"] for g in got[:2]}
            assert top == set(relevant), [g["key"] for g in got[:4]]
        _say(capsys, f"search, project of {len(members)} conversations: {ms:.1f} ms, "
                     f"{len(got)} candidates")
        assert ms < 2000

    # Restart: a new process opens the same file; items stay, nothing is extracted again.
    keys = idx._db.execute("SELECT count(*) FROM items").fetchone()[0]
    idx.close()
    t0 = time.monotonic()
    again = pi.Index.open(t)
    out = again.scan(t, roots)
    _say(capsys, f"restart: open + rescan {(time.monotonic() - t0) * 1000:.0f} ms, "
                 f"changed={out['changed']}")
    assert out["changed"] == 0
    assert again._db.execute("SELECT count(*) FROM items").fetchone()[0] == keys
    again.close()
