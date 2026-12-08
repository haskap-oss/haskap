# tests/ui/test_target_restore.py
# Purpose: Checks that the repository chosen on the start page is chosen again after a
#   UI restart, with the same test command.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Restoring is done by harness.ui.server.UIState.restore_target.
# Chosen once, it is the target of the next start too, with the same test command; the
# kept file is mode 600 and holds no token.
# Gone (deleted, or no longer a repository with a commit), it is not chosen again, and
# the start page says which one and why.
# A repository chosen from GitHub is chosen again only while a GitHub token is kept; a
# window started with --repo keeps its own.
# Real UI servers run in this process on port 0; no provider and no GitHub is asked.

from __future__ import annotations

import json
import shutil
import stat
import subprocess
import threading
from pathlib import Path

import pytest

from tests.support import signin

ROOT = Path(__file__).resolve().parents[2]


# Makes a git repository at root/repo holding files (path: text) in one commit on main.
# Returns: the repository's path.
def make_repo(root: Path, files: dict[str, str]) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True)

    # Runs git in the repository with a fixed identity.
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                        *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    return repo


# Starts a UI server on a free port with runs and tickets under tmp_path, serving on a
# daemon thread.
# Inputs: target_args are the command-line target arguments (for example ("--repo",
# path)).
# Returns: the server and its base URL.
def _serve(tmp_path: Path, target_args=()):
    from harness.config import load_config
    from harness.ui import server

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0, target_args=target_args)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


# Shuts the server down and closes its socket.
def _stop(srv) -> None:
    srv.shutdown()
    srv.server_close()


# Sends a signed-in GET, or a POST of `body` when given, to the UI server.
# Returns: the HTTP status and the decoded JSON answer, also for an HTTP error.
def _call(base: str, session: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 method="POST" if body is not None else "GET",
                                 headers={**signin.headers(session), "Content-Type": "application/json",
                                          "Origin": base})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


# Returns the path of the kept target file (ui-target.json in Haskap's state folder).
def _kept() -> Path:
    from harness import paths

    return paths.state_dir() / "ui-target.json"


# A chosen repository and test command are kept (mode 600, known keys only) and chosen
# again at the next start; a window started with --repo uses its own.
def test_the_repository_chosen_last_is_chosen_again_at_the_next_start(tmp_path):
    repo = make_repo(tmp_path / "work", {"app.py": "x = 1\n"})
    srv, base = _serve(tmp_path)
    try:
        session = signin.owner_session(base)
        _, meta = _call(base, session, "/api/meta")
        assert meta["repo_chosen"] is False and meta["repo_not_restored"] is None
        code, found = _call(base, session, "/api/target", {"path": str(repo), "test_command": "make check"})
        assert code == 200 and found["ok"], found
    finally:
        _stop(srv)
    kept = json.loads(_kept().read_text())
    assert (kept["path"], kept["test_command"]) == (str(repo.resolve()), "make check")
    assert stat.S_IMODE(_kept().stat().st_mode) == 0o600
    assert set(kept) <= {"path", "test_command", "github", "chosen_at"}, kept

    srv, base = _serve(tmp_path)
    try:
        session = signin.owner_session(base)
        _, meta = _call(base, session, "/api/meta")
        assert meta["repo_chosen"] is True and meta["repo_path"] == str(repo.resolve())
        assert meta["repo_not_restored"] is None and "test_command" not in meta
    finally:
        _stop(srv)

    # A window started with its own repository keeps it.
    other = make_repo(tmp_path / "other", {"b.py": "y = 2\n"})
    srv, base = _serve(tmp_path, target_args=("--repo", str(other)))
    try:
        session = signin.owner_session(base)
        _, meta = _call(base, session, "/api/meta")
        assert meta["repo_path"] == str(other)
    finally:
        _stop(srv)


# A kept GitHub repository is not restored without a kept token ("GitHub is not
# connected") and is restored with one; the token is never written to the kept file.
def test_a_repository_chosen_from_github_needs_a_kept_token_to_be_chosen_again(tmp_path, monkeypatch):
    from harness.github import auth

    repo = make_repo(tmp_path / "work", {"app.py": "x = 1\n"})
    from harness.runtime import private_json

    private_json.write_json(_kept(), {"path": str(repo.resolve()), "test_command": "",
                                      "github": {"full_name": "octo/app", "branch": "main"}})
    monkeypatch.setattr(auth, "load_token", lambda: (None, "none"))
    srv, base = _serve(tmp_path)
    try:
        session = signin.owner_session(base)
        _, meta = _call(base, session, "/api/meta")
        assert meta["repo_chosen"] is False
        assert meta["repo_not_restored"] == {"path": str(repo.resolve()), "why": "GitHub is not connected"}
    finally:
        _stop(srv)
    monkeypatch.setattr(auth, "load_token", lambda: ("ghp_" + "x" * 36, "file"))
    srv, base = _serve(tmp_path)
    try:
        session = signin.owner_session(base)
        _, meta = _call(base, session, "/api/meta")
        assert meta["repo_chosen"] is True and meta["repo_path"] == str(repo.resolve())
    finally:
        _stop(srv)
    assert "ghp_" not in _kept().read_text()


SIZES = {"desktop": (1440, 900), "phone": (390, 844)}


# A deleted repository is not chosen again; the start page's repository step names it
# and says "no such directory", inside the page width.
# In Chrome, desktop 1440x900 and phone 390x844; screenshots when HASKAP_TEST_SHOTS is
# set.
@pytest.mark.browser
@pytest.mark.parametrize("size", list(SIZES))
def test_a_repository_that_is_gone_is_not_chosen_again_and_the_start_page_says_why(tmp_path, size):
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    repo = make_repo(tmp_path / "work", {"app.py": "x = 1\n"})
    srv, base = _serve(tmp_path)
    try:
        session = signin.owner_session(base)
        assert _call(base, session, "/api/target", {"path": str(repo)})[1]["ok"]
    finally:
        _stop(srv)
    shutil.rmtree(repo)
    srv, base = _serve(tmp_path)
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        session = signin.owner_session(base)
        _, meta = _call(base, session, "/api/meta")
        assert meta["repo_chosen"] is False and meta["repo_not_restored"]["path"] == str(repo.resolve())
        assert meta["repo_not_restored"]["why"] == "no such directory"
        signin.open_signed_in(page, base, "/", session=session)
        step = page.js("await until(() => document.querySelector('[data-part=first-run-step][data-key=\"2\"]'), 20000);"
                       " await new Promise(r => setTimeout(r, 300));"
                       " const s = document.querySelector('[data-part=first-run-step][data-key=\"2\"]');"
                       " const d = s.querySelector('.what .dim'), r = d.getBoundingClientRect();"
                       " return {text: d.textContent, shown: !d.hidden && r.width > 0, right: r.right,"
                       " width: document.documentElement.clientWidth, button: !!s.querySelector('button')}")
        assert step["text"] == "The repository chosen last (repo) could not be chosen again: no such directory.", step
        assert step["shown"] and step["button"] and step["right"] <= step["width"] + 0.5, step
        shots = Path(__import__("os").environ.get("HASKAP_TEST_SHOTS", "") or "")
        if shots.parts:
            shots.mkdir(parents=True, exist_ok=True)
            page.shot(shots / f"O3-not-restored-{size}.png")
    finally:
        page.close()
        _stop(srv)
