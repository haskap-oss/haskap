# tests/ui/test_ui_reader_robustness.py
# Purpose: Checks the UI's readers and routes on records and requests that are damaged
#   or unusual.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A recovery submission when harness.access.owner.load finds no record is a 409, whether
# or not Python runs with -O.

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


# setup_routes.submit in recovery mode answers 409 with reason "mode" when no account
# record is left, in this process and in one that runs with -O (assertions compiled out).
def test_recovery_with_no_owner_left_is_a_conflict(monkeypatch):
    from harness.access import owner
    from harness.access import setup as access_setup
    from harness.ui import setup_routes

    monkeypatch.setattr(owner, "load", lambda: None)
    code, body = setup_routes.submit(access_setup.RECOVER, "token", {"password": "x" * 20},
                                     client="127.0.0.1", origin="http://127.0.0.1")
    assert code == 409
    assert body["reason"] == "mode"
    script = ("from harness.access import owner, setup\n"
              "from harness.ui import setup_routes\n"
              "owner.load = lambda: None\n"
              "code, body = setup_routes.submit(setup.RECOVER, \"token\", {\"password\": \"x\" * 20},"
              " client=\"127.0.0.1\", origin=\"http://127.0.0.1\")\n"
              "print(code, body[\"reason\"])\n")
    out = subprocess.run([sys.executable, "-O", "-c", script], cwd=ROOT, capture_output=True,
                         text=True, timeout=120, check=False)
    assert out.stdout.split()[-2:] == ["409", "mode"], (out.stdout[-500:], out.stderr[-2000:])


