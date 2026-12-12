# tests/entries/test_upstream_restore_target.py
# Purpose: Checks that scripts/upstream_restore.py fetches into $HASKAP_UPSTREAM_ROOT when it
#   is set (the native Mac app: its checkout is inside the signed bundle and must not be
#   written), and into the checkout when it is not.
# Used by: pytest (scripts/run_tests.py collects it).
# upstream.restore is a stand-in here; nothing is downloaded.

from __future__ import annotations

import importlib.util
from pathlib import Path

from harness.entries import upstream

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "upstream_restore.py"


def _script():
    spec = importlib.util.spec_from_file_location("upstream_restore_script", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_restores_into_the_data_folder_and_never_the_checkout(tmp_path, monkeypatch):
    mod = _script()
    checkout = tmp_path / "bundle"
    rec = checkout / upstream.CATALOG / "premortem" / upstream.RECORD
    rec.parent.mkdir(parents=True)
    rec.write_text('{"commit": "c43a"}', encoding="utf-8")
    data = tmp_path / "data"
    seen = []
    monkeypatch.setattr(mod, "ROOT", checkout)
    monkeypatch.setattr(upstream, "restore", lambda root: seen.append(Path(root)) or "ok")
    monkeypatch.setenv("HASKAP_UPSTREAM_ROOT", str(data))
    assert mod.main(["premortem"]) == 0
    alt = data / upstream.CATALOG / "premortem"
    assert seen == [alt]
    assert (alt / upstream.RECORD).read_text(encoding="utf-8") == '{"commit": "c43a"}'
    assert sorted(p.name for p in rec.parent.iterdir()) == [upstream.RECORD]

    seen.clear()
    monkeypatch.delenv("HASKAP_UPSTREAM_ROOT")
    assert mod.main(["premortem"]) == 0
    assert seen == [rec.parent]
