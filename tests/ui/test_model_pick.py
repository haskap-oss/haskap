# tests/ui/test_model_pick.py
# Purpose: Checks Preview surface picks resolve only through the recorded candidate's CAD worker.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from harness.ui import cad_model


def test_model_pick_uses_recorded_candidate_ray_and_visibility(tmp_path, monkeypatch):
    monkeypatch.setattr(cad_model, "records", lambda _run_dir: (
        [{"key": "model-key", "record": {"candidate": {"commit": "c" * 40}}, "dir": tmp_path}], []))
    calls = []
    review = SimpleNamespace(
        ask=lambda request: calls.append(request) or {"ok": True, "hit": True, "part": "lid",
                                                      "point": [1, 2, 3], "normal": [0, 0, 1]},
        close=lambda: calls.append("closed"))
    from harness.specialists import cad_viewer
    monkeypatch.setattr(cad_viewer, "open_bound", lambda *_args: (review, ""))
    ray = {"origin": [0, 0, 10], "direction": [0, 0, -1]}
    state = {"shown": {"base": True, "lid": False}, "section": {"normal": [0, 0, 1], "at": 2}}
    code, out = cad_model.pick(tmp_path, "model-key", ray, state)
    assert code == 200 and out["part"] == "lid"
    assert calls[0]["op"] == "raycast" and calls[0]["origin"] == ray["origin"]
    assert calls[0]["direction"] == ray["direction"]
    assert calls[0]["parts"] == ["base"]
    assert calls[0]["clip"] == [state["section"]]
    assert calls[-1] == "closed"


def test_model_pick_rejects_an_unknown_record_or_bad_ray(tmp_path, monkeypatch):
    monkeypatch.setattr(cad_model, "records", lambda _run_dir: ([], []))
    code, _out = cad_model.pick(tmp_path, "missing", {}, {})
    assert code == 404
    monkeypatch.setattr(cad_model, "records", lambda _run_dir: (
        [{"key": "model-key", "record": {"candidate": {}}, "dir": tmp_path}], []))
    code, _out = cad_model.pick(tmp_path, "model-key", {"origin": [0]}, {})
    assert code == 422
