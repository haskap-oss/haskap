# tests/host/test_host_packages.py
# Purpose: Checks how a host run has the packages of a change scanned (harness.host.packages): what
#   OSV-Scanner and GuardDog are given, how their own reports are read, and that a scan that did not
#   finish or leaves a package out holds it; and how the person is asked to allow one: once a run, not
#   while a step is to fix it first, and never taken as a yes when no answer comes.
# Used by: pytest (scripts/run_tests.py collects it). Offline: the entries' runs are stand-ins that write
#   reports as the pinned releases do.

from __future__ import annotations

import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

from harness.checks.packages import Held, Release
from harness.entries import ask_person
from harness.host import graph, packages
from harness.host import workflow as hw

FLASK = Release("PyPI", "flask", "3.1.0", "flask >=3")
TEXT = Release("Go", "golang.org/x/text", "v0.21.0", "golang.org/x/text v0.21.0")
LOG4J = Release("Maven", "org.x:core", "1.0", "org.x:core 1.0")


# Returns: A stand-in for running an entry: it writes ``osv`` ({(name, version): [advisory]}) and ``dog``
#   ({uri: result}) as the scanners' reports, and keeps what it was given in ``given``.
def _runner(tmp_path, given: dict, *, osv=None, dog=None, status="completed"):
    def run_entry(entry, task, files):
        given[entry] = (task, files)
        out = tmp_path / entry
        (out / "reports").mkdir(parents=True, exist_ok=True)
        if osv is not None:
            (out / "reports" / "osv-scanner.json").write_text(json.dumps({"results": [{"packages": [
                {"package": {"name": n, "version": v, "ecosystem": e}, "vulnerabilities": found}
                for (e, n, v), found in osv.items()]}]}))
        if dog is not None:
            (out / "guarddog.json").write_text(json.dumps({"packages": [
                {"uri": u, "result": x} for u, x in dog.items()]}))
        return {"status": status, "detail": "it stopped"}, out
    return run_entry


# Returns: GuardDog's result of a package rated ``label``.
def _rated(label, *kinds):
    return {"risk_score": {"label": label}, "risks": [{"category": k} for k in kinds], "errors": {}}


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    from harness.entries import install

    monkeypatch.setattr(install, "installed", lambda entry: "here")


def test_the_scanners_are_given_the_exact_releases_and_their_reports_are_read(tmp_path):
    given = {}
    got = packages.scan([FLASK, TEXT, LOG4J], _runner(
        tmp_path, given,
        osv={("PyPI", "flask", "3.1.0"): [{"id": "GHSA-a"}], ("Go", "golang.org/x/text", "0.21.0"): [],
             ("Maven", "org.x:core", "1.0"): []},
        dog={"pypi:flask@3.1.0": _rated("high_risk", "network", "process"),
             "go:golang.org/x/text@v0.21.0": _rated("suspicious")}))
    listed = json.loads(given["osv-scanner"][1]["packages.json"])["results"][0]["packages"]
    assert [p["package"]["version"] for p in listed] == ["3.1.0", "0.21.0", "1.0"]
    assert "--lockfile osv-scanner:packages.json" in given["osv-scanner"][0]
    assert "package: pypi flask 3.1.0\npackage: go golang.org/x/text v0.21.0\n" in given["guarddog"][0]
    assert got.advisories == {FLASK: [{"id": "GHSA-a"}], TEXT: [], LOG4J: []}
    assert got.risky == {FLASK: "GuardDog rates it high risk (network, process)"} and got.unscanned == {}
    assert any("org.x:core" in n for n in got.notes) and any("suspicious" in n for n in got.notes)


def test_a_scan_that_did_not_finish_or_leaves_a_package_out_holds_it(tmp_path):
    clean = {"pypi:flask@3.1.0": _rated("low")}
    got = packages.scan([FLASK], _runner(tmp_path / "a", {}, osv={}, dog=clean))
    assert got.unscanned == {FLASK: "OSV-Scanner's report leaves it out"}
    known = {("PyPI", "flask", "3.1.0"): []}
    got = packages.scan([FLASK], _runner(tmp_path / "b", {}, osv=known, dog={}))
    assert "GuardDog did not scan it" in got.unscanned[FLASK]
    got = packages.scan([FLASK], _runner(tmp_path / "c", {}, osv=known, dog=clean, status="failed"))
    assert "OSV-Scanner did not finish: it stopped" in got.unscanned[FLASK] and got.advisories == {}


# A scanner looks at packages nobody knows, in its jail: what is in its report's place is not waited for, nor a link followed.
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes among the files here")
def test_a_report_that_is_no_file_holds_the_package_and_not_the_run(tmp_path):
    known, clean = {("PyPI", "flask", "3.1.0"): []}, {"pypi:flask@3.1.0": _rated("low")}
    for n, (entry, rel, put) in enumerate([
            (e, rel, put) for e, rel in (("osv-scanner", "reports/osv-scanner.json"), ("guarddog", "guarddog.json"))
            for put in (os.mkfifo, lambda p: p.symlink_to(p.with_name("moved")))]):
        inner = _runner(tmp_path / str(n), {}, osv=known, dog=clean)

        def run_entry(asked, task, files, inner=inner, entry=entry, rel=rel, put=put):
            res, out = inner(asked, task, files)
            if asked == entry:
                (out / rel).rename((out / rel).with_name("moved"))
                put(out / rel)
            return res, out

        got = []
        t = threading.Thread(target=lambda got=got, run=run_entry: got.append(packages.scan([FLASK], run)), daemon=True)
        t.start()
        t.join(20)
        assert got, f"it waits for {rel}"
        assert "could not be read" in got[0].unscanned[FLASK]


def test_a_scanner_that_cannot_be_installed_holds_it(tmp_path, monkeypatch):
    from harness.entries import install

    def fails(entry):
        raise install.InstallError("no network")
    monkeypatch.setattr(install, "installed", lambda entry: None)
    monkeypatch.setattr(install, "install", fails)
    given = {}
    got = packages.scan([FLASK], _runner(tmp_path, given))
    assert given == {} and "could not be installed" in got.unscanned[FLASK]


# Checks that Haskap knows where the pinned scanners themselves run.
def test_the_scanners_run_where_their_manifests_say(monkeypatch):
    from harness.entries import registry

    for entry, here in (("osv-scanner", {"linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64", "windows-x64"}),
                        ("guarddog", {"linux-x64", "linux-arm64", "darwin-arm64", "windows-x64"})):
        assert here <= set(registry.get(entry).manifest.platforms)


def test_where_guarddog_does_not_run_that_is_said_and_osv_scanner_decides(tmp_path, monkeypatch):
    from harness.entries import install

    monkeypatch.setattr(install, "platform_key", lambda: "darwin-x64")
    given = {}
    got = packages.scan([FLASK], _runner(tmp_path, given, osv={("PyPI", "flask", "3.1.0"): []}))
    assert list(given) == ["osv-scanner"] and got.unscanned == {}
    assert "GuardDog does not run on this computer" in got.notes[0]


GIT = Held("ui git+https://example.org/ui.git", "it does not come from npm")
OLD = Held("flask 1.0", "known vulnerabilities GHSA-a (high); fixed in 1.2", refused=True)


# Returns: A run in ``tmp_path`` that keeps its events in ``.events``.
def _run(tmp_path):
    (tmp_path / "host").mkdir(exist_ok=True)
    seen = []
    return SimpleNamespace(run_dir=tmp_path, host_dir=tmp_path / "host", run_id="r", record=seen.append,
                           stopped=lambda: False, safe=lambda: None, events=seen)


# Answers the run's next question with ``choice`` once it is asked. Returns: where its text is kept.
def _answer(run, choice):
    said = []

    def wait():
        for _ in range(200):
            if q := next(iter(ask_person.pending(run.run_dir)), None):
                said.append(q)
                ask_person.answer(run.run_dir, q["id"], choice=choice)
                return
            time.sleep(0.02)
    threading.Thread(target=wait, daemon=True).start()
    return said


@pytest.mark.parametrize("choice", [0, 1])
def test_the_person_is_asked_once_a_run(tmp_path, monkeypatch, choice):
    monkeypatch.setattr(packages, "_POLL", 0.02)
    run = _run(tmp_path)
    said = _answer(run, choice)
    want = [GIT, OLD] if choice == 0 else []
    assert packages.allowed(run, "check", [GIT, OLD], fixed_first=False) == want
    assert GIT.words in said[0]["question"] and OLD.words in said[0]["question"] and said[0]["step"] == "check"
    assert [e.status for e in run.events] == ["asked", "answered"] and ask_person.pending(tmp_path) == []
    # The same package later in the run: as they answered, not asked again.
    assert packages.allowed(run, "check", [GIT], fixed_first=False) == want[:1] and len(run.events) == 2


def test_a_refusal_a_step_can_fix_is_not_asked_about_but_what_could_not_be_told_is(tmp_path, monkeypatch):
    monkeypatch.setattr(packages, "_POLL", 0.02)
    run = _run(tmp_path)
    assert packages.allowed(run, "check", [GIT, OLD], fixed_first=True) == [] and run.events == []
    _answer(run, 0)
    assert packages.allowed(run, "check", [GIT], fixed_first=True) == [GIT]


# A scan that runs again after it was cut off is given its files anew, never through a link the first one left.
def test_a_link_a_scan_leaves_is_not_followed(tmp_path, monkeypatch):
    theirs, ran = tmp_path / "theirs.txt", []
    theirs.write_text("private", encoding="utf-8")

    def entry(run, journal, node, visit, results):
        ws = tmp_path / "nodes" / f"{node.id}-{visit}" / "workspace"
        ran.append((ws / "lock").read_text(encoding="utf-8"))
        (ws / "lock").unlink()
        (ws / "lock").symlink_to(theirs)

    monkeypatch.setattr(graph, "_run_entry", entry)
    for _ in range(2):
        graph._scan(SimpleNamespace(host_dir=tmp_path), None, SimpleNamespace(id="check"), 1, {}, "guarddog", "Scan.",
                    {"lock": "packages"})
    assert ran == ["packages"] * 2 and theirs.read_text(encoding="utf-8") == "private"


def test_no_answer_is_not_a_yes(tmp_path, monkeypatch):
    monkeypatch.setattr(packages, "_POLL", 0.02)
    monkeypatch.setenv("HASKAP_ENTRY_QUESTION_MAX_S", "1")
    run = _run(tmp_path)
    assert packages.allowed(run, "check", [GIT], fixed_first=False) == []
    assert [e.status for e in run.events] == ["asked", "unanswered"] and ask_person.pending(tmp_path) == []


def test_whether_a_step_works_again_follows_the_workflow():
    def wf(edges):
        return hw.HostWorkflow.model_validate({
            "format": hw.FORMAT, "name": "w", "start": "code",
            "nodes": [{"id": "code", "type": "agent", "agent": "claude-code", "task": "x"},
                      {"id": "check", "type": "check", "of": ["code"], "kinds": ["files"]},
                      {"id": "no", "type": "end", "outcome": "external_blocker"}],
            "edges": [{"from": "code", "to": "check"}, {"from": "check", "to": "end", "when": ["passed"]}, *edges]})
    back = wf([{"from": "check", "to": "code", "when": ["failed"], "max": 2}, {"from": "check", "to": "no"}])
    assert [graph._goes_back(back, "check", n) for n in (1, 2, 3)] == [True, True, False]
    assert not graph._goes_back(wf([{"from": "check", "to": "no"}]), "check", 1)
