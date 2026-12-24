# tests/review_gate/test_packages.py
# Purpose: Checks the dependency check (harness.checks.packages): what a change's packages are looked up
#   as, what refuses one, what cannot be told and what passes, for each registry; that a package from
#   another place is never taken for the public one of its name; what the person may allow; and which
#   release a version rule allows (harness.checks.version_ranges).
# Used by: pytest (scripts/run_tests.py collects it). Offline: a stand-in answers for the registries and
#   the scanners (tests/host/test_host_packages.py checks how those are run and read).

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from harness.checks import dependency_status, deps, packages, version_ranges

NOW = datetime(2026, 12, 24, tzinfo=UTC).timestamp()
OLD, NEW = "2020-01-01T00:00:00+00:00", "2026-12-20T00:00:00+00:00"


# Stands in for the registries and the scanners: ``pages`` {address: answer (data, text, or an
# Unreachable)}, ``vulns`` {(name, version): [advisory]} and ``scanned``, what else the scanners say; keeps
# what a registry was asked in ``asked`` and what was scanned in ``seen``.
class Web:
    def __init__(self, pages=None, vulns=None):
        self.pages, self.vulns, self.asked, self.seen = pages or {}, vulns or {}, [], []
        self.more = lambda releases, out: None

    def __call__(self, url, *, accept="*/*"):
        self.asked.append(url)
        got = self.pages.get(url)
        if isinstance(got, Exception):
            raise got
        return None if got is None else (got if isinstance(got, str) else json.dumps(got)).encode()

    def scan(self, releases):
        self.seen += [(r.name, r.version) for r in releases]
        out = packages.Scanned(advisories={r: self.vulns.get((r.name, r.version), []) for r in releases})
        self.more(releases, out)
        return out


# Returns: PyPI's page of a package with ``versions``, first uploaded ``at``; those in ``yanked`` withdrawn.
def _pypi(*versions, at=OLD, yanked=()):
    return {"releases": {v: [{"upload_time_iso_8601": at, "yanked": v in yanked}] for v in versions}}


FLASK = "https://pypi.org/pypi/flask/json"


# Returns: The answer for packages [(manifest, name, rule)] added.
def _assess(web, *rows, read=None, **more):
    return packages.assess([deps.DependencyChange(m, n, s, True) for m, n, s in rows], read, get=web,
                           scan=web.scan, now=NOW, **more)


# Returns: An advisory ``i`` on ``system`` with GitHub's rating ``level`` ("" for none), fixed in ``fixed``.
def _advisory(i, level="HIGH", fixed="", system="PyPI", **more):
    return {"id": i, "database_specific": {"severity": level} if level else {}, "affected": [{
        "package": {"ecosystem": system}, "ranges": [{"type": "ECOSYSTEM", "events": [
            {"introduced": "0"}, *([{"fixed": fixed}] if fixed else [])]}]}], **more}


def test_a_known_package_with_no_vulnerability_passes_and_says_what_was_looked_up():
    web = Web({FLASK: _pypi("2.2.0", "3.1.0", "4.0.0rc1")})
    got = _assess(web, ("requirements.txt", "Flask", ">=2.2"))
    assert got.outcome == "approved"
    ok, words = dependency_status.gate_entry(got)
    assert ok is True and "flask 3.1.0 (PyPI)" in words
    assert web.seen == [("flask", "3.1.0")]


def test_a_name_no_registry_has_is_refused_and_never_given_to_a_scanner():
    web = Web()
    got = _assess(web, ("requirements.txt", "flask-super-login", ""), ("package.json", "@acme/inner", "^1.0.0"))
    assert got.outcome == "refused" and dependency_status.gate_entry(got)[0] is False
    assert "PyPI has no such package" in got.findings[0] and "npm has no such package" in got.findings[1]
    assert web.seen == [], "no scanner is told a name that is not public"


def test_a_release_that_does_not_exist_or_was_withdrawn_is_refused():
    web = Web({FLASK: _pypi("2.2.0", "3.0.0", yanked=("3.0.0",))})
    assert "no release that it allows" in _assess(web, ("requirements.txt", "flask", "==9.9")).findings[0]
    assert "withdrawn" in _assess(web, ("requirements.txt", "flask", "==3.0.0")).findings[0]


def test_a_vulnerable_release_is_refused_with_the_release_that_fixes_all_of_it():
    web = Web({FLASK: _pypi("1.0", "3.0")}, {("flask", "1.0"): [
        _advisory("GHSA-a", "HIGH", "1.2", aliases=["CVE-1"]), _advisory("PYSEC-1", "", "1.2", aliases=["CVE-1"]),
        _advisory("PYSEC-2", "", "1.10")]})
    (said,) = _assess(web, ("requirements.txt", "flask", "==1.0")).findings
    assert "GHSA-a (high), PYSEC-2" in said and "PYSEC-1" not in said and said.endswith("fixed in 1.10")
    web.vulns[("flask", "1.0")].append(_advisory("GHSA-b", "CRITICAL"))
    assert "use another package" in _assess(web, ("requirements.txt", "flask", "==1.0")).findings[0]


def test_what_is_low_informational_or_taken_back_does_not_refuse():
    maintained = _advisory("RUSTSEC-1", "")
    maintained["affected"][0]["database_specific"] = {"informational": "unmaintained"}
    web = Web({FLASK: _pypi("1.0")}, {("flask", "1.0"): [
        _advisory("GHSA-low", "LOW"), maintained, _advisory("GHSA-gone", "CRITICAL", withdrawn=OLD)]})
    got = _assess(web, ("requirements.txt", "flask", "==1.0"))
    assert got.outcome == "approved" and len(got.notes) == 3
    assert "GHSA-low (low)" in got.notes[1] and "unmaintained" in got.notes[2]


def test_malware_is_refused_and_so_is_a_package_that_just_appeared():
    web = Web({FLASK: _pypi("1.0", at=NEW)}, {("flask", "1.0"): [_advisory("MAL-2026-1", "")]})
    (new,) = _assess(web, ("requirements.txt", "flask", "")).findings
    assert "first appeared on PyPI 4 days ago" in new
    web.pages[FLASK] = _pypi("1.0")
    (bad,) = _assess(web, ("requirements.txt", "flask", "")).findings
    assert bad == "flask 1.0: known malware (MAL-2026-1)"


def test_what_a_scanner_rates_high_risk_or_did_not_scan_is_held():
    web = Web({FLASK: _pypi("1.0")})
    web.more = lambda releases, out: out.risky.update({releases[0]: "rated high risk"})
    assert _assess(web, ("requirements.txt", "flask", "")).findings == ("flask 1.0: rated high risk",)
    web.more = lambda releases, out: out.unscanned.update({releases[0]: "the scanner did not finish"})
    got = _assess(web, ("requirements.txt", "flask", ""))
    assert got.outcome == "incomplete" and got.unknown_packages == ("flask 1.0: the scanner did not finish",)


def test_the_person_can_allow_what_is_held_but_not_known_malware():
    web, asked = Web({FLASK: _pypi("1.0")}, {("flask", "1.0"): [_advisory("GHSA-a", "HIGH", "1.2")]}), []
    allow = lambda held: asked.append([h.package for h in held]) or held
    rows = (("requirements.txt", "flask", "==1.0"), ("package.json", "ui", "git+https://me:pw@example.org/ui.git"))
    got = _assess(web, *rows, allow=allow)
    assert got.approved and asked == [["ui git+https://example.org/ui.git", "flask 1.0"]], "no password is shown"
    assert sum(n.startswith("allowed by you: ") for n in got.notes) == 2
    # Allowed in part: what is left still holds the change.
    got = _assess(web, *rows, allow=lambda held: [h for h in held if h.refused])
    assert got.outcome == "incomplete" and len(got.unknown_packages) == 1
    web.vulns[("flask", "1.0")].append(_advisory("MAL-1", ""))
    asked.clear()
    assert _assess(web, *rows, allow=allow).outcome == "refused" and asked == []

def test_a_registry_that_does_not_answer_leaves_it_undecided():
    web = Web({FLASK: packages.Unreachable("pypi.org answered 503")})
    got = _assess(web, ("requirements.txt", "flask", ""))
    assert got.outcome == "incomplete" and dependency_status.gate_entry(got)[0] is None
    assert "pypi.org answered 503" in got.unknown_packages[0]
    assert _assess(Web({FLASK: "<html>"}), ("requirements.txt", "flask", "")).outcome == "incomplete"
    assert packages.assess([deps.DependencyChange("requirements.txt", "flask", "", True)],
                           scan=web.scan).outcome == "incomplete", "a local-only process reaches no registry"


def test_what_is_removed_or_is_the_projects_own_is_not_looked_up():
    web = Web()
    gone = packages.assess([deps.DependencyChange("requirements.txt", "flask", "", False)], get=web,
                           scan=web.scan, now=NOW)
    own = _assess(web, ("rust/Cargo.toml", "core", '{"path": "../core"}'),
                  ("rust/Cargo.toml", "serde", '{"workspace": true}'), ("web/package.json", "ui", "file:../ui"))
    assert gone.approved and own.approved and web.asked == []


@pytest.mark.parametrize("row", [
    ("requirements.txt", "flask", "@ https://example.org/flask.whl"),
    ("pyproject.toml", "flask", "git https://example.org/flask.git"),
    ("package.json", "flask", "github:someone/flask"), ("package.json", "flask", "someone/flask"),
    ("package.json", "flask", "https://example.org/flask.tgz"),
    ("Cargo.toml", "flask", '{"git": "https://example.org/flask.git", "version": "1.0"}'),
    ("Cargo.toml", "flask", '{"registry": "mine", "version": "1.0"}'),
    ("Cargo.toml", "flask", '{"path": "../../flask"}'), ("package.json", "flask", "file:/tmp/flask"),
    ("Gemfile", "flask", "git: 'https://example.org/flask.git'"),
    ("pom.xml", "flask", "1.0"), ("requirements.txt", "../flask", "")])
def test_a_package_from_another_place_is_never_taken_for_the_public_one(row):
    web = Web()
    assert _assess(web, row).outcome == "incomplete" and web.asked == []


@pytest.mark.parametrize(("manifest", "path", "text"), [
    ("api/requirements.txt", "api/requirements.txt", "--extra-index-url https://u:pw@pypi.example.org/simple\nflask\n"),
    ("api/pyproject.toml", "pyproject.toml", "[[tool.uv.index]]\nurl = 'https://pypi.example.org'\n"),
    ("web/package.json", ".npmrc", "@acme:registry=https://npm.example.org/\n"),
    ("Cargo.toml", ".cargo/config.toml", '[source.crates-io]\nreplace-with = "mine"\n'),
    ("go.mod", "go.mod", "replace example.org/a => example.org/b v1.0.0\n"),
    ("Gemfile", "Gemfile", "source 'https://gems.example.org'\n")])
def test_a_project_that_takes_packages_from_elsewhere_is_said_and_nothing_is_asked(manifest, path, text):
    web = Web()
    got = _assess(web, (manifest, "flask", "1.0"), read={path: text}.get)
    assert got.outcome == "incomplete" and web.asked == [] and got.unknown_packages[0].startswith("flask: ")
    assert path in got.unknown_packages[0] and "pw" not in got.unknown_packages[0]


def test_the_public_registries_named_in_a_projects_files_are_not_elsewhere():
    files = {"Gemfile": "source 'https://rubygems.org'\n", ".npmrc": "registry=https://registry.npmjs.org/\n",
             "requirements.txt": "--index-url https://pypi.org/simple\n", "go.mod": "replace a.org/b => ../b\n"}
    for manifest in ("Gemfile", "package.json", "requirements.txt", "go.mod"):
        assert packages._elsewhere(manifest, files.get) == ""


def test_each_registry_is_asked_as_it_answers():
    web = Web({
        "https://registry.npmjs.org/@acme%2Fui": {"versions": {"1.0.0": {}, "1.4.0": {}, "2.0.0": {}},
                                                "time": {"created": OLD}},
        "https://index.crates.io/se/rd/serde": '{"vers":"1.0.1","yanked":false}\n{"vers":"1.0.2","yanked":true}\n',
        "https://crates.io/api/v1/crates/serde?include=": {"crate": {"created_at": OLD}},
        "https://proxy.golang.org/github.com/%21burnt/toml/@v/v1.4.0.info": {"Version": "v1.4.0"},
        "https://rubygems.org/api/v1/versions/rake.json": [{"number": "13.2.1", "created_at": OLD}],
        "https://repo1.maven.org/maven2/org/x/core/maven-metadata.xml": "<version>1.0</version>"})
    got = _assess(web, ("package.json", "ui", "npm:@acme/ui@^1.0.0"), ("Cargo.toml", "serde", "1"),
                  ("go.mod", "github.com/Burnt/toml", "v1.4.0"), ("Gemfile", "rake", "~> 13.0"),
                  ("build.gradle", "org.x:core", "1.0"))
    assert got.approved, got
    for one in ("@acme/ui 1.4.0 (npm)", "serde 1.0.1 (crates.io)", "github.com/Burnt/toml v1.4.0", "rake 13.2.1",
                "org.x:core 1.0 (Maven Central)"):
        assert one in got.notes[0], got.notes
    assert _assess(web, ("build.gradle", "org.x:core", "1.+")).outcome == "incomplete"


@pytest.mark.parametrize(("rule", "style", "want"), [
    ("", "", "2.1.0"), ("*", "npm", "2.1.0"), ("^1.2", "npm", "1.10.0"), ("~1.2.0", "npm", "1.2.3"),
    ("1.2", "npm", "1.2.3"), ("1.2", "cargo", "1.10.0"), ("=1.2.3", "cargo", "1.2.3"), ("1.x", "npm", "1.10.0"),
    ("<=1.2", "npm", "1.2.3"), (">1.2 <2", "npm", "1.10.0"), ("^0.3 || ^1.2", "npm", "1.10.0"),
    ("1.2.0 - 1.2.9", "npm", "1.2.3"), (">=1.2,<2,!=1.10.0", "", "1.2.3"), ("~=1.2.0", "", "1.2.3"),
    ("~=1.2", "", "1.10.0"), ("==1.2.*", "", "1.2.3"), ("~> 1.2.0", "", "1.2.3"), ("^0.3.1", "cargo", "0.3.4"),
    (">=3.0.0rc1", "", "3.0.0rc1"), (">=9", "", ""), ("==1.2.3.post1", "", "")])
def test_a_rule_allows_the_newest_release_it_should(rule, style, want):
    have = ["0.3.1", "0.3.4", "0.4.0", "1.2.0", "1.2.3", "1.10.0", "2.0.0", "2.1.0", "3.0.0rc1", "junk"]
    assert version_ranges.newest(have, rule, style=style) == want


def test_a_rule_that_is_not_understood_is_said():
    for rule in ("next", "!=1.*", ">="):
        with pytest.raises(version_ranges.Unread):
            version_ranges.newest(["1.0.0"], rule)
    assert _assess(Web({FLASK: _pypi("1.0")}), ("requirements.txt", "flask", "next")).outcome == "incomplete"
