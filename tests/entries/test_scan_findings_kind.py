# tests/entries/test_scan_findings_kind.py
# Purpose: Checks the scan-findings output kind: a pinned scanner's SARIF 2.1.0 log is
#   accepted, anything else (other JSON, another SARIF version, not JSON) is refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.entries import kinds as artifacts


@pytest.mark.parametrize("doc,ok", [
    ({"version": "2.1.0", "runs": []}, True),
    ({"version": "2.0.0", "runs": []}, False),
    ({"version": "2.1.0"}, False),
    ([1, 2], False),
])
def test_only_a_sarif_2_1_0_log_is_scan_findings(tmp_path, doc, ok):
    f = tmp_path / "findings.sarif.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    assert (artifacts.check_file("scan-findings", f) == "") is ok


def test_scan_findings_must_be_json(tmp_path):
    f = tmp_path / "findings.sarif.json"
    f.write_text("not json", encoding="utf-8")
    assert "not valid JSON" in artifacts.check_file("scan-findings", f)
