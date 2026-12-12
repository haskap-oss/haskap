# tests/ui/test_update_check.py
# Purpose: Checks harness.update_check: semver order with prereleases, the latest release picked
#   (drafts and odd tags ignored), the 12 h / 1 h memory and the once-a-minute force, the
#   disabled cases, the command only for a git checkout, and a release link outside Haskap's
#   releases dropped. GitHub is never contacted (urllib is replaced).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import json
import socket
import ssl
import urllib.error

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
    assert a["notes"].startswith("https://github.com/haskap-oss/Haskap/releases/tag/") and a["command"] == "git pull --ff-only && ./setup.sh"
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


def test_githubs_lowercase_release_link_is_kept(monkeypatch):
    url = "https://github.com/haskap-oss/haskap/releases/tag/v0.8.0"
    serve(monkeypatch, [rel("v0.8.0", url=url)])
    assert uc.check()["notes"] == url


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
    assert uc.latest_release(rel, prereleases=False)[:2] == ("0.8.0", "b")
    assert uc.latest_release(rel)[0] == "0.9.0-alpha.1"


@pytest.mark.parametrize("tag", ["v٣.0.0", "v01.0.0", "v1.02.0", "v1234567890.0.0", "v1.0.0+build.5",
                                 "v1.0.0-٣", " v1.0.0", "v1.0.0-" + "a" * 65, "v1.0.0\n"])
def test_version_rules_match_the_desktop_updater(tag):
    assert uc.version_key(tag) is None
    assert uc.latest_release([rel(tag)]) is None


def test_version_rules_accept_what_the_updater_accepts():
    assert uc.version_key("v0.0.0") and uc.version_key("999999999.0.0-a-1.b.2")
    assert uc.version_key("v1.0.0-" + "a" * 64)


@pytest.mark.parametrize("body", [{"message": "API rate limit exceeded"}, "x", None, 3])
def test_non_list_answer_is_an_error_not_up_to_date(monkeypatch, body):
    calls = serve(monkeypatch, body)
    a = uc.check()
    assert a["available"] is False and "error" in a and a["latest"] == ""
    uc.check()
    assert len(calls) == 1  # remembered as a failure (an hour), not as a success


@pytest.mark.parametrize("url", [
    "https://github.com/haskap-oss/Haskap/releases/../../evil/x",
    "https://github.com/haskap-oss/Haskap/releases/tag/..",
    "https://github.com/haskap-oss/Haskap/releases/tag/%2e%2e/x",
    "https://github.com/haskap-oss/Haskap/releases/tag/v1.0.0?x=1",
    "https://github.com/haskap-oss/Haskap/releases/tag/v1.0.0#a",
    "https://github.com.evil/haskap-oss/Haskap/releases/tag/v1.0.0"])
def test_notes_link_must_be_a_release_page(monkeypatch, url):
    serve(monkeypatch, [rel("v0.8.0", url=url)])
    assert uc.check()["notes"] == ""


def test_the_release_name_and_a_short_summary_are_kept(monkeypatch):
    notes = ("Fixed the sandbox.\n\n```\nnot shown\n```\n"
             "See [the guide](https://example.com/guide) for the rest. " + ("word " * 80))
    got = rel("v0.8.0")
    got["name"] = "Haskap 0.8.0"
    got["body"] = notes
    serve(monkeypatch, [got])
    a = uc.check()
    assert a["title"] == "Haskap 0.8.0"
    assert "sandbox" in a["summary"] and "not shown" not in a["summary"]
    assert "the guide" in a["summary"] and "example.com" not in a["summary"]
    assert len(a["summary"]) <= 321


def test_a_rate_limit_names_itself_and_the_wait(monkeypatch):
    def fake(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 403, "forbidden", None,
                                      io.BytesIO(b'{"message": "API rate limit exceeded"}'))

    monkeypatch.setattr(uc.urllib.request, "urlopen", fake)
    a = uc.check(force=True)
    assert a["error_kind"] == "rate_limit" and a["available"] is False
    assert a["retry_in"] == uc.FAIL_TTL and 0 < a["force_in"] <= uc.FORCE_GAP


def test_a_summary_keeps_a_word_that_fits_and_drops_markup():
    assert uc._plain("hello world", 11) == "hello world"
    assert uc._plain("hello world", 8) == "hello…"
    text = "See <b>the note</b> \u202eand <script>bad()</script> that."
    plain = uc._plain(text, 200)
    assert plain == "See the note and bad() that."
    assert "<" not in plain and "\u202e" not in plain


def test_a_timeout_is_named(monkeypatch):
    def slow(req, timeout=None):
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(uc.urllib.request, "urlopen", slow)
    a = uc.check()
    assert a["error_kind"] == "timeout" and a["error"] == "GitHub did not answer in time."


def test_http_429_is_a_rate_limit_even_with_an_empty_body(monkeypatch):
    def fake(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 429, "too many", None, io.BytesIO(b""))

    monkeypatch.setattr(uc.urllib.request, "urlopen", fake)
    assert uc.check()["error_kind"] == "rate_limit"


def test_a_certificate_failure_and_a_dns_failure_are_named(monkeypatch):
    def tls(req, timeout=None):
        raise urllib.error.URLError(ssl.SSLError("CERTIFICATE_VERIFY_FAILED"))

    monkeypatch.setattr(uc.urllib.request, "urlopen", tls)
    assert uc.check()["error_kind"] == "tls"
    uc.reset()

    def dns(req, timeout=None):
        raise urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided"))

    monkeypatch.setattr(uc.urllib.request, "urlopen", dns)
    assert uc.check()["error_kind"] == "dns"
