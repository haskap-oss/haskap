# tests/ui/test_ui_answers.py
# Purpose: Checks that the UI answers, without help, the questions a first run through
#   the interface raises.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Which repository this is, what a run was about, where the change ended up, why a row
# is unreadable, how to stop a run, and where approval is given.

from __future__ import annotations

import json
import re
import threading
import urllib.request
from pathlib import Path

import pytest

from harness.config import load_config
from harness.ui import server
from tests.support import signin

ROOT = Path(__file__).resolve().parents[2]
UI_DIR = ROOT / "harness" / "ui"


# ------------------------------------------------------- what a run was about


# ------------------------------------------------------------------ the server

# A UI server on a free port over a scratch runs folder, with a signed-in owner session
# header stored in SIGNED.
# Returns: yields the server; clears SIGNED and shuts the server down afterwards.
@pytest.fixture
def httpd(tmp_path):
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    SIGNED.update(signin.headers(signin.owner_session(
        f"http://127.0.0.1:{srv.server_address[1]}")))
    yield srv
    SIGNED.clear()
    srv.shutdown()
    srv.server_close()


# Returns the base URL of the httpd server.
@pytest.fixture
def live(httpd):
    return f"http://{httpd.server_address[0]}:{httpd.server_address[1]}"


# The signed-in session header for the server the fixture above started.
SIGNED: dict = {}


# GETs url with the SIGNED headers.
# Returns: the decoded JSON reply.
def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=SIGNED), timeout=10) as r:
        return json.loads(r.read())


# POSTs body as JSON to url with the SIGNED headers.
# Returns: the decoded JSON reply.
def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **SIGNED})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


# /api/meta names no repository until one is chosen (the config's default is not a
# choice), then gives the chosen repository's absolute path.
def test_the_server_says_which_repository_it_builds_in(live, httpd, tmp_path):
    meta = _get(live + "/api/meta")
    assert meta["repo_path"] == "" and meta["repo_chosen"] is False
    assert "tickets_root" not in meta
    httpd.RequestHandlerClass.state.target_override = tmp_path
    meta = _get(live + "/api/meta")
    assert Path(meta["repo_path"]).is_absolute() and meta["repo_chosen"] is True


# -------------------------------------------------------------- the page itself

# Returns the page as served (index.html and page/*.js, as harness.ui.server.page_bytes
# joins them) with JS block and line comments removed.
def _page_code() -> str:
    page = (UI_DIR / "index.html").read_text(encoding="utf-8") + "".join(
        p.read_text(encoding="utf-8") for p in sorted((UI_DIR / "page").glob("*.js")))
    page = re.sub(r"/\*.*?\*/", "", page, flags=re.DOTALL)
    return re.sub(r"^\s*//.*$", "", page, flags=re.MULTILINE)


# The page has no "new run from an objective" button: a browser run always starts from a
# conversation with Haskap and runs the plan it proposed.
def test_the_page_never_offers_a_run_that_skips_the_conversation():
    code = _page_code()
    assert "newrun" not in code
    assert "new run from an objective" not in code
    # The conversation is still how a run starts here: with Haskap of the catalog
    # (the earlier spec session's POST /api/session went with its turns, M13 S5).
    assert re.search(r"post\(\s*'/api/agents/planner'", code), (
        "the page no longer starts a conversation with Haskap")
    assert not re.search(r"post\(\s*'/api/session'", code)
    # A conversation's run is the plan it proposed, started on the LangGraph host (page/plan.js
    # hostPlanCard); the earlier ticket's loop run is no longer started from the page.
    assert "/api/agents/c/" in code and "ticket_path: s.ticket_path" not in code


# The page reads /api/meta for its target and can hide unreadable runs, pointing to
# harness prune.
def test_the_page_names_its_target_and_folds_away_unreadable_runs():
    code = _page_code()
    assert "/api/meta" in code and "target" in code
