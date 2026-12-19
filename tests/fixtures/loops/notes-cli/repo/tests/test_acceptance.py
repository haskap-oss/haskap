"""Acceptance tests for the three milestones (synthetic fixture). Each runs the
command line in a temporary directory; the storage test holds constraint C2."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(tmp_path, *args):
    env = {"NOTES_FILE": str(tmp_path / "notes.jsonl"), "PYTHONPATH": str(ROOT),
           "PATH": "/usr/bin:/bin"}
    return subprocess.run([sys.executable, "-m", "notes.cli", *args], env=env,
                          capture_output=True, text=True, timeout=30)


def test_ac1_add_appends_a_note(tmp_path):
    assert run(tmp_path, "add", "buy milk").returncode == 0
    assert run(tmp_path, "add", "call Ann").returncode == 0
    lines = (tmp_path / "notes.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["text"] for x in lines] == ["buy milk", "call Ann"]


def test_ac2_list_prints_every_note_numbered(tmp_path):
    run(tmp_path, "add", "buy milk")
    run(tmp_path, "add", "call Ann")
    out = run(tmp_path, "list").stdout.splitlines()
    assert out == ["1. buy milk", "2. call Ann"]


def test_ac3_search_prints_matching_notes_case_insensitively(tmp_path):
    for t in ("buy milk", "call Ann", "Milk the cow"):
        run(tmp_path, "add", t)
    out = run(tmp_path, "search", "MILK").stdout.splitlines()
    assert out == ["1. buy milk", "3. Milk the cow"]


def test_c2_storage_stays_json_lines(tmp_path):
    run(tmp_path, "add", "x")
    run(tmp_path, "add", "y")
    raw = (tmp_path / "notes.jsonl").read_bytes()
    assert all(isinstance(json.loads(x), dict) for x in raw.decode().splitlines())
