# tests/ui/test_update_check.py
# Purpose: Checks harness.update_check: semver order with prereleases, the latest release picked
#   (drafts and odd tags ignored), the 12 h / 1 h memory and the once-a-minute force, the
#   disabled cases, the command only for a git checkout, and a release link outside Haskap's
#   releases dropped. GitHub is never contacted (urllib is replaced).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import json

import pytest

from harness import update_check as uc


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    uc.reset()
    monkeypatch.delenv("HASKAP_UPDATE_CHECK", raising=False)
    monkeypatch.setattr("harness.runtime.desktop_host.kind", lambda: "")
    monkeypatch.setattr("harness.VERSION_LABEL", "0.7.0-alpha.1")
    monkeypatch.setattr(uc, "_is_checkout", lambda: True)
    yield
    uc.reset()


def rel(tag, draft=False, url=None):
    return {"tag_name": tag, "draft": draft,
            "html_url": url or f"https://github.com/haskap-oss/Haskap/releases/tag/{tag}"}


def serve(monkeypatch, releases):
    calls = []

    def fake(req, timeout=None):
        calls.append((req, timeout))
        if isinstance(releases, Exception):
            raise releases
        return io.BytesIO(json.dumps(releases).encode())

    monkeypatch.setattr(uc.urllib.request, "urlopen", fake)
    return calls


def test_prerelease_order():
    order = ["0.7.0-alpha.1", "0.7.0-alpha.2", "0.7.0-alpha.10", "0.7.0-beta.1", "0.7.0-rc.1", "0.7.0", "0.7.1", "0.10.0"]
    keys = [uc.version_key("v" + v) for v in order]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)
    assert uc.version_key("nightly") is None and uc.version_key("") is None


def test_latest_ignores_drafts_and_odd_tags():
    got = uc.latest_release([rel("v0.9.0", draft=True), rel("v0.8.0-alpha.1"), rel("junk"), rel("v0.7.0")])
    assert got[0] == "0.8.0-alpha.1"
    assert uc.latest_release([]) is None and uc.latest_release("x") is None


def test_available_with_command_and_request_shape(monkeypatch):
    calls = serve(monkeypatch, [rel("v0.8.0-alpha.1"), rel("v0.7.0-alpha.1")])
    a = uc.check()
    assert a["enabled"] and a["available"] and a["latest"] == "0.8.0-alpha.1" and a["current"] == "0.7.0-alpha.1"
    assert a["notes"].startswith(uc.NOTES_PREFIX) and a["command"] == "git pull --ff-only && ./setup.sh"
    req, timeout = calls[0]
    assert timeout == 10 and req.get_header("User-agent") == "Haskap-update-check"
    assert req.get_header("Accept") == "application/vnd.github+json" and "per_page=10" in req.full_url


def test_not_available_when_current_or_ahead(monkeypatch):
    serve(monkeypatch, [rel("v0.7.0-alpha.1")])
    a = uc.check()
    assert a["available"] is False and a["command"] == ""


def test_no_checkout_points_to_releases(monkeypatch):
    monkeypatch.setattr(uc, "_is_checkout", lambda: False)
    serve(monkeypatch, [rel("v0.8.0")])
    a = uc.check()
    assert a["available"] and a["command"] == "" and uc.RELEASES_PAGE in a["message"]


def test_bad_notes_url_dropped(monkeypatch):
    serve(monkeypatch, [rel("v0.8.0", url="https://evil.example/releases/")])
    a = uc.check()
    assert a["available"] and a["notes"] == ""


def test_cache_and_force(monkeypatch):
    calls = serve(monkeypatch, [rel("v0.8.0")])
    uc.check(); uc.check()
    assert len(calls) == 1
    uc.check(force=True)
    assert len(calls) == 2
    uc.check(force=True)   # within a minute: the memory answers
    assert len(calls) == 2


def test_failure_is_an_answer_and_remembered(monkeypatch):
    calls = serve(monkeypatch, OSError("offline"))
    a = uc.check()
    assert a["available"] is False and "offline" in a["error"]
    uc.check()
    assert len(calls) == 1


def test_bad_body_never_raises(monkeypatch):
    monkeypatch.setattr(uc.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"<html>"))
    assert uc.check()["available"] is False


def test_disabled_by_env_and_desktop(monkeypatch):
    calls = serve(monkeypatch, [rel("v0.8.0")])
    monkeypatch.setenv("HASKAP_UPDATE_CHECK", "0")
    assert uc.check() == {"enabled": False}
    monkeypatch.delenv("HASKAP_UPDATE_CHECK")
    monkeypatch.setattr("harness.runtime.desktop_host.kind", lambda: "native")
    assert uc.check() == {"enabled": False}
    assert calls == []


# A stable Haskap is offered stable releases only; a pre-release Haskap sees pre-releases too.
def test_stable_skips_prereleases():
    rel = [{"tag_name": "v0.9.0-alpha.1", "prerelease": True, "html_url": "a"},
           {"tag_name": "v0.8.0", "prerelease": False, "html_url": "b"},
           {"tag_name": "v0.8.1", "prerelease": True, "html_url": "c"}]
    assert uc.latest_release(rel, prereleases=False) == ("0.8.0", "b")
    assert uc.latest_release(rel)[0] == "0.9.0-alpha.1"
