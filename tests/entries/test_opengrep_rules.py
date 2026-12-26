# tests/entries/test_opengrep_rules.py
# Purpose: Checks opengrep-rules (adapters/opengrep_rules_adapter): a non-free entry of its own
#   (the Commons Clause on the LGPL 2.1, its LICENSE accepted in its Setup before its rules are
#   fetched), its source record keeping only LICENSE and README.md, its rules pinned as GitHub's
#   archive of the pinned commit and opengrep as the opengrep entry pins it; and the opengrep
#   entry's runs given its rule folders for the languages the bundled set lacks only where it is
#   installed and accepted. Jailed, where both are installed: a Go file (a language only
#   opengrep-rules covers) is found by the opengrep entry once the licence is accepted and not
#   before, and by opengrep-rules' own run.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where an entry is
#   not installed or bubblewrap cannot start a sandbox; the acceptance is the person's, so the
#   tests stand it in for themselves (licence_accept.record), never write it.

from __future__ import annotations

import dataclasses
import importlib.util
import os
from pathlib import Path

import pytest

from adapters._shared import said
from harness.entries import areas, install, licence_accept, registry, stars
from harness.entries.contract import RunContext

ID = "opengrep-rules"
COMMIT = "f1d2b562b414783763fd02a6ed2736eaed622efa"


def _e(entry_id: str = ID):
    e = registry.get(entry_id)
    assert e is not None, f"{entry_id} is not listed in adapters/index.yaml"
    return e


def _runner(entry_id: str):
    e = _e(entry_id)
    spec = importlib.util.spec_from_file_location(f"_{entry_id}_runner", e.adapter_dir / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The person's acceptance of opengrep-rules' licence, as its Setup records it (``ok``), or none.
def _accepted(monkeypatch, ok: bool = True) -> None:
    sha = _e().manifest.install.accept.sha256
    real = licence_accept.record
    monkeypatch.setattr(licence_accept, "record", lambda e: (
        ({"sha256": sha} if ok else None) if licence_accept.holder(e).id == ID else real(e)))


def test_it_is_a_non_free_entry_of_its_own_on_its_licence():
    e = _e()
    m = e.manifest
    assert m.upstream.licence == "LicenseRef-Commons-Clause-LGPL-2.1"
    assert m.upstream.repo == "https://github.com/opengrep/opengrep-rules"
    assert m.upstream.commit == COMMIT and m.upstream.kind == "git"
    assert areas.area(m) == areas.NON_FREE and areas.question(m) == ""
    assert areas.licence_line(m) == "LGPL 2.1 with the Commons Clause · non-free"
    assert e.source_dir.parent.name == "nonfree_upstream" and e.source_dir.name == ID
    # Only its LICENSE and README of the repository are fetched before it is accepted.
    from harness.entries import upstream

    assert upstream.read_record(e.source_dir).get("paths") == ["LICENSE", "README.md"]
    assert m.install.accept.file == "LICENSE"
    text = licence_accept.text(e)
    assert text.startswith("“Commons Clause” License Condition v1.0")
    assert "the right to Sell the Software" in text and "LGPL 2.1" in text
    # The opengrep entry itself stays free and needs nothing non-free.
    assert areas.area(_e("opengrep").manifest) == areas.MAIN
    # Waiting for the person's acceptance, it is never installed by default.
    assert ID not in stars.defaults(registry.entries())


def test_it_pins_opengrep_as_the_opengrep_entry_and_its_rules_by_the_commits_archive():
    mine, theirs = _e().manifest.install, _e("opengrep").manifest.install
    assert mine.release == theirs.release and mine.program == theirs.program
    assert mine.programs == theirs.programs
    (rules,) = mine.data
    assert rules.url == f"https://codeload.github.com/opengrep/opengrep-rules/tar.gz/{COMMIT}"
    assert rules.sha256 == "9a5f1cd5c625418cc1c776120123e2d4371df9bb66e099426b17c3488e13619d"
    assert rules.size == 1144289 and rules.to == "rules" and rules.strip == 1
    top = f"opengrep-rules-{COMMIT}/"
    folders = {o.removeprefix(top) for o in rules.only}
    assert folders == {"LICENSE", *_runner(ID).FOLDERS}
    # The opengrep entry's other-language folders are all among them.
    others = _runner("opengrep").OTHER_LANGUAGES
    assert all(o.split("/")[0] in folders for o in others)
    assert not {"python", "javascript", "typescript"} & set(others)


def _ctx(entry_id: str, tmp_path: Path, install_dir: Path | None = None) -> RunContext:
    from harness.entries import broker

    e = _e(entry_id)
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=install_dir or tmp_path / "inst", workspace=tmp_path / "ws",
                      outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={},
                      connection="api_key", model="", proxy_port=broker.PROXY_PORT,
                      proxy_token="")


def _configs(argv) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == "--config"]


# A stand-in installation of opengrep-rules: a rule file and a test target in each folder.
def _fake_rules(tmp_path: Path) -> Path:
    inst = tmp_path / "companion"
    for f in (*_runner(ID).FOLDERS, *_runner("opengrep").OTHER_LANGUAGES, "ai/python",
              "problem-based-packs/insecure-transport/js-node"):
        d = inst / "rules" / f
        d.mkdir(parents=True, exist_ok=True)
        (d / "r.yaml").write_text("rules: []\n", encoding="utf-8")
        (d / "r.test.yaml").write_text("a: b\n", encoding="utf-8")
        (d / "r.go").write_text("package main\n", encoding="utf-8")
    (inst / "opengrep").write_text("", encoding="utf-8")
    return inst


def test_the_opengrep_entry_uses_its_rules_only_installed_and_accepted(tmp_path, monkeypatch):
    mod = _runner("opengrep")
    inst = _fake_rules(tmp_path)
    monkeypatch.setattr(install, "program", lambda e, d: inst / "opengrep")
    real = install.installed
    here = {"yes": True}
    monkeypatch.setattr(install, "installed", lambda e: (
        (inst if here["yes"] else None) if e.id == ID else real(e)))
    monkeypatch.setattr(type(_e()), "source_refusal", lambda self: "")
    # Not accepted: the bundled set alone, as without it.
    _accepted(monkeypatch, ok=False)
    plan = mod.RUNNER.prepare(_ctx("opengrep", tmp_path))
    assert _configs(plan.argv) == [str(mod.RULE_SET)]
    # Accepted but not installed: the same.
    _accepted(monkeypatch)
    here["yes"] = False
    plan = mod.RUNNER.prepare(_ctx("opengrep", tmp_path))
    assert _configs(plan.argv) == [str(mod.RULE_SET)]
    # Installed and accepted: its folders for the other languages, their rule files copied into
    # the run's scratch (its jail reads that, not another entry's installation).
    here["yes"] = True
    plan = mod.RUNNER.prepare(_ctx("opengrep", tmp_path))
    got = _configs(plan.argv)
    copied = tmp_path / "scratch" / ID
    assert got == [str(mod.RULE_SET), *(str(copied / f) for f in mod.OTHER_LANGUAGES)]
    assert not (copied / "python").exists() and not (copied / "ai" / "python").exists()
    assert sorted(p.name for p in (copied / "go").iterdir()) == ["r.yaml"]
    assert all(Path(p) not in plan.ro for p in (inst, inst / "rules"))
    # The person's own rules replace them, as they replace the bundled set.
    task = tmp_path / "task.md"
    task.write_text("opengrep: --config rules/\n", encoding="utf-8")
    ctx = _ctx("opengrep", tmp_path)
    ctx = dataclasses.replace(ctx, inputs={"task": task})
    assert _configs(mod.RUNNER.prepare(ctx).argv) == ["rules/"]


def test_its_own_run_gives_each_of_its_rule_folders(tmp_path, monkeypatch):
    mod = _runner(ID)
    inst = _fake_rules(tmp_path)
    monkeypatch.setattr(install, "program", lambda e, d: inst / "opengrep")
    plan = mod.RUNNER.prepare(_ctx(ID, tmp_path, inst))
    assert _configs(plan.argv) == [str(inst / "rules" / f) for f in mod.FOLDERS]
    assert inst in plan.ro


# ------------------------------------------------------------------ the opengrep entry's gaps

def _og_ctx(tmp_path: Path, task: str = "", point: str = "scan") -> RunContext:
    from harness.entries import install

    e = _e("opengrep")
    inst = tmp_path / "inst"
    prog = install.program(e, inst)
    prog.parent.mkdir(parents=True, exist_ok=True)
    prog.write_text("#!/bin/sh\n")
    ctx = _ctx("opengrep", tmp_path, inst)
    pt = next(p for p in e.manifest.entry_points if p.id == point)
    inputs: dict = {}
    if task:
        (tmp_path / "task.md").write_text(task)
        inputs["task"] = tmp_path / "task.md"
    return dataclasses.replace(ctx, entry_point=pt, inputs=inputs)


def test_a_config_url_is_allowed_and_its_host_added_but_a_registry_pack_is_refused(tmp_path):
    mod = _runner("opengrep")
    ctx = _og_ctx(tmp_path, "opengrep: --config https://example.com/rules.yaml\n")
    plan = mod.RUNNER.prepare(ctx)
    assert plan.hosts == ("example.com",)
    assert "--config" in plan.argv and "https://example.com/rules.yaml" in plan.argv
    # Its manifest lets the way out reach the hosts its run names.
    assert _e("opengrep").manifest.network.input_hosts is True
    # A registry pack (semgrep.dev, non-free) and an http:// URL stay refused.
    for bad in ("opengrep: --config p/python\n", "opengrep: --config auto\n",
                "opengrep: --config http://example.com/r.yaml\n",
                "opengrep: --config https://user@example.com/r.yaml\n"):
        with pytest.raises(ValueError):
            mod.RUNNER.prepare(_og_ctx(tmp_path, bad))


def test_the_test_entry_point_keeps_opengreps_rule_tests_as_a_report(tmp_path):
    mod = _runner("opengrep")
    plan = mod.RUNNER.prepare(_og_ctx(tmp_path, "opengrep: --config myrules\n", point="test"))
    argv = list(said.command(plan.argv))
    # It captures opengrep's own output (no SARIF findings file) to the report.
    report = str(tmp_path / "out" / "reports" / mod.TEST_REPORT)
    assert argv[:3] == ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_OPENGREP_TEST"']
    assert plan.env["HASKAP_OPENGREP_TEST"] == report
    assert "--test" in argv and "--sarif-output" not in argv
    assert (tmp_path / "out" / "reports").is_dir()
    # --validate validates the rule files instead, with no scan target.
    v = list(mod.RUNNER.prepare(_og_ctx(tmp_path, "opengrep: --validate --config r\n",
                                        point="test")).argv)
    assert "--validate" in v and "--test" not in v and v[-1] != "."
    # Its outcome: a report kept means it ran (failing tests are still a completed run).
    (tmp_path / "out" / "reports").mkdir(parents=True, exist_ok=True)
    (tmp_path / "out" / "reports" / mod.TEST_REPORT).write_text("1/1 passed\n")
    ctx = _og_ctx(tmp_path, point="test")
    assert mod.RUNNER.interpret(ctx, 0, (), ()).status == "completed"
    assert mod.RUNNER.interpret(ctx, 1, (), ()).status == "completed"
    assert mod.RUNNER.interpret(ctx, 2, (), ()).status == "failed"


def test_baseline_commit_runs_on_a_writable_copy_with_its_git(tmp_path, monkeypatch):
    from harness.runtime import host_git, own_git

    mod = _runner("opengrep")
    monkeypatch.setattr(host_git, "git_binary", lambda: "/usr/bin/git")
    monkeypatch.setattr(own_git, "read_roots", list)
    ws = tmp_path / "ws"
    (ws / ".git").mkdir(parents=True)
    (ws / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (ws / "app.py").write_text("x = 1\n")
    plan = mod.RUNNER.prepare(_og_ctx(tmp_path, "opengrep: --config r --baseline-commit HEAD~1\n"))
    copy = tmp_path / "scratch" / mod.BASELINE_COPY
    # The scan runs in the copy (its .git is writable there for `git worktree add`), not the
    # read-only working copy; git is on its PATH.
    assert plan.chdir == copy and (copy / ".git" / "HEAD").is_file()
    assert (copy / "app.py").is_file() and plan.argv[-1] == "."
    assert plan.env["PATH"].split(os.pathsep)[0] == str(Path("/usr/bin"))
    # A working copy without git is told so.
    (tmp_path / "ws2").mkdir()
    bad = dataclasses.replace(_og_ctx(tmp_path, "opengrep: --baseline-commit HEAD~1\n"),
                              workspace=tmp_path / "ws2")
    with pytest.raises(ValueError, match="git repository"):
        mod.RUNNER.prepare(bad)


# ------------------------------------------------------------------ jailed

def _ready() -> bool:
    from tests.entries.test_scanner_entries import _ready as ready

    return ready("opengrep") and ready(ID)


GO = '''package main

import (
	"crypto/md5"
	"fmt"
)

func main() {
	fmt.Println(md5.Sum([]byte("x")))
}
'''
PY = 'def run(user):\n    eval(user)\n'


def _sample(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    (ws / "main.go").write_text(GO, encoding="utf-8")
    (ws / "app.py").write_text(PY, encoding="utf-8")
    return ws


# The opengrep entry, acting as a check: the bundled rule on app.py either way; on main.go
# (Go, which only opengrep-rules covers) nothing until its licence is accepted, then its
# use-of-md5 rule.
@pytest.mark.skipif(not _ready(), reason="opengrep or opengrep-rules is not installed, or no sandbox")
def test_opengrep_finds_go_with_opengrep_rules_once_accepted(tmp_path, monkeypatch):
    from tests.entries.test_scanner_entries import _results, _where, scan

    _accepted(monkeypatch, ok=False)
    outcome, out, _gate = scan("opengrep", _sample(tmp_path / "a"), tmp_path / "a",
                               as_check=True)
    assert outcome.status == "completed", outcome
    got = {(_where(r), r["ruleId"].rsplit(".", 1)[-1]) for r in _results(out)}
    assert got == {(("app.py", 2), "python-eval-of-non-literal")}
    _accepted(monkeypatch)
    outcome, out, _gate = scan("opengrep", _sample(tmp_path / "b"), tmp_path / "b",
                               as_check=True)
    assert outcome.status == "completed", outcome
    got = {(_where(r), r["ruleId"].rsplit(".", 1)[-1]) for r in _results(out)}
    assert (("main.go", 9), "use-of-md5") in got, got
    assert {g for g in got if g[0][0] == "app.py"} == {
        (("app.py", 2), "python-eval-of-non-literal")}


# Its own run: opengrep-rules' whole set, its Go and Python rules alike.
@pytest.mark.skipif(not _ready(), reason="opengrep or opengrep-rules is not installed, or no sandbox")
def test_its_own_run_finds_with_its_whole_set(tmp_path):
    from tests.entries.test_scanner_entries import _results, _where, scan

    ws = _sample(tmp_path)
    outcome, out, _gate = scan(ID, ws, tmp_path)
    assert outcome.status == "completed", outcome
    got = {(_where(r), r["ruleId"].rsplit(".", 1)[-1]) for r in _results(out)}
    assert (("main.go", 9), "use-of-md5") in got, got
    assert any(w[0] == "app.py" and w[1] == 2 for w, _rule in got), got
    assert "opengrep-rules found" in outcome.detail
