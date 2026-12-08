# tests/ui/test_conversation_state.py
# Purpose: Checks the state the UI keeps across a restart: a signed-in browser stays signed in,
#   and the settings folder is out of the sandbox's sight.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path

from harness.config import load_config
from harness.ui import server

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# ----------------------------------------------------- signed-in browsers

# The signed-in session is kept by the access module, not the server: a new server (a
# restart) accepts it and refuses anything else.
def test_a_signed_in_browser_stays_signed_in_across_a_restart(tmp_path):
    from tests.support import signin

    a = server.UIState(load_config(CONFIG), CONFIG, tmp_path / "t")
    sid = signin.owner_session()
    assert a.authorised(sid)
    b = server.UIState(load_config(CONFIG), CONFIG, tmp_path / "t")
    assert b.authorised(sid) and not b.authorised("someone-else")


# The folder holding the token file is one of the sandbox's secret paths.
def test_the_settings_folder_is_where_the_sandbox_cannot_see(monkeypatch, tmp_path):
    from harness.paths import token_path
    from harness.runtime.sandbox import secret_paths

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert token_path().parent in secret_paths()
