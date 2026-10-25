# tests/github/test_base_refresh.py
# Purpose: Checks that a run starts from the repository as GitHub has it now, without
#   overwriting anything local: starting a run fetches the managed clone and fast-forwards
#   it, and local changes stop the start with the reason.
# Used by: pytest (scripts/run_tests.py collects it).
# The managed clone is the origin of a run's working copy and was fetched when the
#   repository was chosen, possibly hours before. The tests use the GitHub stand-in
#   (tests/support/github_world.py).

from __future__ import annotations

from harness.github import auth
from tests.security.test_boundaries import _move_main
from tests.support.github_world import FULL, TOKEN, git


# Process stand-in returned by the stubbed spawn: pid 1, always running.
class _P:
    pid = 1

    # Returns: None (still running).
    def poll(self):
        return None


# Checks that after GitHub's main moves on, starting a run fast-forwards the clone to the
#   new head, reports the checked base and spawns the run.
def test_a_run_starts_from_what_github_has_now(ui):
    auth.save_token(TOKEN)
    state = ui["state"]
    assert state.github_select(FULL)["ok"]
    clone = state.target_override
    head = _move_main(ui["world"], n=2)          # GitHub moves after the choice
    assert git(clone, "rev-parse", "HEAD") != head
    spawned = []
    state.spawn = lambda argv, **kw: spawned.append(argv) or _P()
    out = state.start_run(objective="x", request_id="req-base0001")
    assert out["base"]["checked"] is True and out["base"]["sha"] == head
    assert git(clone, "rev-parse", "HEAD") == head and spawned


# Checks that a local edit in the clone stops the start (base_unchecked, "local changes")
#   without spawning or overwriting it, and that starting anyway with unchecked_base builds
#   on the named local head and spawns once.
def test_local_work_stops_the_start_and_is_never_overwritten(ui):
    auth.save_token(TOKEN)
    state = ui["state"]
    assert state.github_select(FULL)["ok"]
    clone = state.target_override
    (clone / "src" / "app.py").write_text("# someone's edit\n")
    before = git(clone, "rev-parse", "HEAD")
    _move_main(ui["world"], n=1)
    spawned = []
    state.spawn = lambda argv, **kw: spawned.append(argv) or _P()
    out = state.start_run(objective="x", request_id="req-base0002")
    assert out["kind"] == "base_unchecked" and "local changes" in out["error"] and not spawned
    assert (clone / "src" / "app.py").read_text() == "# someone's edit\n", "local work was overwritten"
    # Starting anyway names the base it builds on, and starts once.
    again = state.start_run(objective="x", request_id="req-base0003",
                            unchecked_base=out["base"]["sha"])
    assert again["run_id"] and out["base"]["sha"] == before and len(spawned) == 1


# Checks that an unexpected error while bringing the clone up to date (here the GitHub client
#   raising something other than a GitHubError) is said as an unchecked base with its reason,
#   nothing is spawned, and starting anyway on the named head works: the request is never
#   dropped without an answer.
def test_an_unexpected_refresh_error_is_an_unchecked_base(ui, monkeypatch):
    auth.save_token(TOKEN)
    state = ui["state"]
    assert state.github_select(FULL)["ok"]

    # Stands in for a client whose lookup fails in an unexpected way.
    class _Broken:
        # Raises: IndexError, as a transport answering another address did.
        def repo(self, full_name):
            raise IndexError("list index out of range")

    monkeypatch.setattr(state, "_client", lambda: _Broken())
    spawned = []
    state.spawn = lambda argv, **kw: spawned.append(argv) or _P()
    out = state.start_run(objective="x", request_id="req-base0004")
    assert out["kind"] == "base_unchecked" and "IndexError" in out["error"] and not spawned
    again = state.start_run(objective="x", request_id="req-base0005",
                            unchecked_base=out["base"]["sha"])
    assert again["run_id"] and len(spawned) == 1
