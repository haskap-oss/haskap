# tests/loops/test_loop_state_recovery.py
# Purpose: Run state writes recover from a crash between the version file and its index line.
from __future__ import annotations

from harness.loop import state


def _first(tmp_path):
    doc = state.initial(run_id="r", root_run_id="r", goal={}, scope={}, constraints=[],
                        protected={}, permissions={}, workflow={}, ledger={}, bounds={})
    state.write(tmp_path, doc, "start")
    return state.latest(tmp_path)


def test_an_orphan_version_file_is_replaced_by_the_next_write(tmp_path):
    v1 = _first(tmp_path)
    nxt = state.advance(v1)
    (tmp_path / "state" / "v000002.json").write_bytes(
        state.canonical({**nxt, "reason": "x", "written_at": "t"}))
    assert [e["version"] for e in state.versions(tmp_path)] == [1]
    version, sha, _ = state.write(tmp_path, nxt, "retry")
    assert version == 2
    assert state.latest(tmp_path)["version"] == 2
    assert state.read(tmp_path, 2)["reason"] == "retry"
    assert state.versions(tmp_path)[-1]["sha256"] == sha


def test_a_torn_index_line_is_cut_off_and_later_writes_keep_working(tmp_path):
    v1 = _first(tmp_path)
    with open(tmp_path / "state" / "index.jsonl", "a") as fh:
        fh.write('{"version": 2, "sha')
    state.write(tmp_path, state.advance(v1), "w")
    state.write(tmp_path, state.advance(state.latest(tmp_path)), "w2")
    assert [e["version"] for e in state.versions(tmp_path)] == [1, 2, 3]
    lines = (tmp_path / "state" / "index.jsonl").read_text().splitlines()
    assert len(lines) == 3 and all(line.startswith("{") and line.endswith("}") for line in lines)


def test_a_whole_index_line_missing_only_its_newline_is_kept(tmp_path):
    v1 = _first(tmp_path)
    path = tmp_path / "state" / "index.jsonl"
    path.write_text(path.read_text().rstrip("\n"))
    state.write(tmp_path, state.advance(v1), "w")
    assert [e["version"] for e in state.versions(tmp_path)] == [1, 2]
