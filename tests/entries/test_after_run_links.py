# tests/entries/test_after_run_links.py
# Purpose: Checks that what Haskap does in a run's own folders once the run has ended (its
#   answer, report and results written to the outputs, its browser's downloads handed on, its
#   sign-ins and caches cleared from the scratch) never follows a link the run's jail left there
#   to the person's files: each such file stays as it was, the output is made all the same, and
#   nothing of the person's is copied into the outputs. A run that left no link gets the same
#   outputs as ever, a link inside its own results included.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import run as entry_run

pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="an ordinary Windows user may make no symbolic link")

SARIF = json.dumps({"version": "2.1.0", "runs": []})


# A run that has ended, with the folders its jail could write, and the person's own folder.
@pytest.fixture
def ran(tmp_path):
    person = tmp_path / "person"
    for name in ("outputs", "scratch", "workspace", "person"):
        (tmp_path / name).mkdir()
    (person / "own.txt").write_text("the person's\n", encoding="utf-8")
    entry = SimpleNamespace(id="an-entry", source_dir=tmp_path / "source")
    point = SimpleNamespace(id="scan", outputs=())
    return SimpleNamespace(
        ctx=SimpleNamespace(outputs_dir=tmp_path / "outputs", scratch=tmp_path / "scratch",
                            workspace=tmp_path / "workspace", inputs={}, entry=entry,
                            entry_point=point, pack=None, capabilities=None),
        person=person, own=person / "own.txt")


# Nothing in the person's folder was changed, added or removed.
def _untouched(ran) -> None:
    assert [p.name for p in ran.person.iterdir()] == ["own.txt"]
    assert ran.own.read_text(encoding="utf-8") == "the person's\n"


def test_an_agents_answer_is_not_written_through_a_link(ran):
    from adapters.claude_code_adapter import runner

    (ran.ctx.outputs_dir / runner.ANSWER).symlink_to(ran.own)
    [out] = runner._answer(ran.ctx, {"result": "words the model chose"})
    _untouched(ran)
    assert out.path.read_text(encoding="utf-8") == "words the model chose\n"
    assert not out.path.is_symlink()


# Each download goes to outputs/downloads by its name, never over another, also where the run
# left a link in the place of that folder.
@pytest.mark.parametrize("planted", [False, True])
def test_downloads_are_not_handed_on_through_a_link(ran, tmp_path, planted):
    from harness.entries import run
    from harness.runtime import browser_relay

    folder = tmp_path / "browser"
    (folder / "downloads").mkdir(parents=True)
    record = browser_relay.Record(folder / "browser.jsonl", entry_id="an-entry")
    for guid, name in (("g1", "a.pdf"), ("g2", "a.pdf"), ("g3", "..")):
        (folder / "downloads" / guid).write_text(guid, encoding="utf-8")
        record.add({"kind": "download", "status": "completed", "guid": guid, "name": name})
    if planted:
        (ran.ctx.outputs_dir / "downloads").symlink_to(ran.person)
    browser = object.__new__(run._BrowserRun)
    browser.folder, browser.entry_id = folder, "an-entry"
    browser.request = {"downloads": str(folder / "downloads"), "record": str(folder / "browser.jsonl")}
    browser.hand_on(ran.ctx.outputs_dir)
    _untouched(ran)
    got = ran.ctx.outputs_dir / "downloads"
    assert not got.is_symlink()
    assert {p.name: p.read_text(encoding="utf-8") for p in got.iterdir()} == {
        "a.pdf": "g1", "a (1).pdf": "g2", "g3": "g3"}
    assert [r["path"] for r in browser_relay.rows(folder / "browser.jsonl")
            if r.get("status") == "handed_on"] == [
                str(got / n) for n in ("a.pdf", "a (1).pdf", "g3")]


# A scanner's findings are written to the outputs, not to what a link there leads to.
def test_findings_are_not_written_through_a_link(ran):
    from adapters._shared import scanner
    from adapters.shellcheck_adapter import runner as shellcheck
    from adapters.typos_adapter import runner as typos

    out = ran.ctx.outputs_dir / scanner.FINDINGS
    out.symlink_to(ran.own)
    (ran.ctx.scratch / shellcheck.RAW).write_text('{"comments": []}', encoding="utf-8")
    shellcheck._write(ran.ctx)
    _untouched(ran)
    assert json.loads(out.read_text(encoding="utf-8"))["runs"]
    out.unlink()
    out.symlink_to(ran.own)
    (ran.ctx.scratch / typos.RAW).write_text(SARIF, encoding="utf-8")
    typos._write(ran.ctx)
    _untouched(ran)
    assert json.loads(out.read_text(encoding="utf-8")) == json.loads(SARIF)


# Making a report's places relative does not rewrite a file of the person's a link leads to.
def test_a_report_that_is_a_link_out_is_not_rewritten(ran):
    from adapters._shared import lint

    ran.own.write_text(SARIF, encoding="utf-8")
    at = ran.ctx.outputs_dir / "findings.sarif"
    at.symlink_to(ran.own)
    with pytest.raises(ValueError, match="leads outside"):
        lint.make_relative(at, ran.ctx.workspace)
    assert ran.own.read_text(encoding="utf-8") == SARIF


# Codex Security's results: copied whole, a link inside them giving what it leads to, and a link
# out of them left out, so no file of the person's reaches the outputs.
def test_results_are_copied_without_the_persons_files(ran, monkeypatch):
    from adapters._shared import scanner
    from adapters.codex_security_adapter import runner

    monkeypatch.setattr(runner, "forget_cloud_signin", lambda ctx: None)
    scan = ran.ctx.scratch / "scan-output"
    (scan / "sub").mkdir(parents=True)
    (scan / "sub" / "found.sarif").write_text(SARIF, encoding="utf-8")
    (scan / "again.md").symlink_to("sub/found.sarif")
    (scan / "a.sarif").symlink_to(ran.own)
    (scan / "folder").symlink_to(ran.person)
    (ran.ctx.outputs_dir / "scan").symlink_to(ran.person)
    runner.RUNNER.interpret(ran.ctx, 0, (), ())
    _untouched(ran)
    out = ran.ctx.outputs_dir
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*")) == [
        scanner.FINDINGS, "scan", "scan/again.md", "scan/sub", "scan/sub/found.sarif"]
    assert (out / scanner.FINDINGS).read_text(encoding="utf-8") == SARIF
    assert "the person's" not in "".join(p.read_text(encoding="utf-8") for p in out.rglob("*")
                                         if p.is_file())


# Strix's results: the same, and its report and findings by their usual names.
def test_strixs_run_is_copied_without_the_persons_files(ran, monkeypatch, tmp_path):
    from adapters._shared import scanner
    from adapters.strix_adapter import runner

    monkeypatch.setattr(runner, "work_of", lambda ctx: tmp_path / "kept")
    runs = tmp_path / "kept" / "strix_runs"
    (runs / "one").mkdir(parents=True)
    (runs / "one" / "findings.sarif").write_text(SARIF, encoding="utf-8")
    (runs / "one" / "words.md").write_text("report\n", encoding="utf-8")
    (runs / "one" / "x").symlink_to(ran.own)
    (runs / "two").symlink_to(ran.person)
    (ran.ctx.outputs_dir / "report.md").symlink_to(ran.own)
    out = ran.ctx.outputs_dir
    # (A run that says it is the one whose folder is a link has none.)
    (ran.ctx.scratch / runner.OWN_RUN).write_text("two", encoding="utf-8")
    runner.RUNNER.interpret(ran.ctx, 0, (), ())
    _untouched(ran)
    assert not (out / "strix").exists()
    (ran.ctx.scratch / runner.OWN_RUN).write_text("one", encoding="utf-8")
    runner.RUNNER.interpret(ran.ctx, 0, (), ())
    _untouched(ran)
    assert (out / "report.md").read_text(encoding="utf-8") == "report\n"
    assert (out / scanner.FINDINGS).read_text(encoding="utf-8") == SARIF
    assert sorted(p.name for p in (out / "strix" / "one").iterdir()) == [
        "findings.sarif", "words.md"]


# What Haskap clears from a run's scratch is the run's own, not the person's of the same name.
def test_the_clean_up_does_not_reach_the_persons_sign_ins(ran):
    from adapters.browser_use_adapter import runner as browser_use
    from adapters.copilot_cli_adapter import runner as copilot
    from adapters.hermes_agent_adapter import runner as hermes
    from adapters.trivy_adapter import runner as trivy

    theirs = {ran.person / "config.json": "docker", ran.person / "auth.json": "key",
              ran.person / ".env": "A=1\n"}
    for path, text in theirs.items():
        path.write_text(text, encoding="utf-8")
    ran.person.chmod(0o755)
    scratch = ran.ctx.scratch
    for name in ("docker", "config", "hermes-home", copilot.CACHE_DIR):
        (scratch / name).symlink_to(ran.person)
    trivy.RUNNER.interpret(SimpleNamespace(**{**vars(ran.ctx), "entry_point": SimpleNamespace(
        id="plugin", outputs=())}), 0, (), ())
    browser_use.RUNNER.interpret(SimpleNamespace(**{**vars(ran.ctx), "entry_point": SimpleNamespace(
        id="cli", outputs=())}), 0, (), ())
    for runner in (trivy.RUNNER, browser_use.RUNNER, hermes.RUNNER):
        entry_run._runner_ended(runner, ran.ctx)
    copilot.drop_cache(scratch / copilot.CACHE_DIR)
    assert {p: p.read_text(encoding="utf-8") for p in theirs} == theirs
    assert ran.person.stat().st_mode & 0o777 == 0o755


# The run's own ones are cleared as ever; a link in its cache to a folder of the person's is
# removed, the folder's permissions as they were.
def test_the_clean_up_still_clears_the_runs_own(ran):
    from adapters.browser_use_adapter import runner as browser_use
    from adapters.copilot_cli_adapter import runner as copilot
    from adapters.hermes_agent_adapter import runner as hermes
    from adapters.trivy_adapter import runner as trivy

    scratch = ran.ctx.scratch
    for rel in ("docker/config.json", "hermes-home/.env", "config/browser-harness/auth.json", f"{copilot.CACHE_DIR}/p/bin"):
        (scratch / rel).parent.mkdir(parents=True)
        (scratch / rel).write_text("x", encoding="utf-8")
    (scratch / copilot.CACHE_DIR / "p" / "l").symlink_to(ran.person)
    (scratch / copilot.CACHE_DIR / "p").chmod(0o500)
    ran.person.chmod(0o755)
    trivy.RUNNER.interpret(SimpleNamespace(**{**vars(ran.ctx), "entry_point": SimpleNamespace(
        id="plugin", outputs=())}), 0, (), ())
    for runner in (trivy.RUNNER, browser_use.RUNNER, hermes.RUNNER):
        entry_run._runner_ended(runner, ran.ctx)
    copilot.drop_cache(scratch / copilot.CACHE_DIR)
    for rel in ("docker/config.json", "hermes-home/.env", "config/browser-harness/auth.json"):
        assert not (scratch / rel).exists() and (scratch / rel).parent.is_dir()
    assert not (scratch / copilot.CACHE_DIR).exists()
    assert ran.person.stat().st_mode & 0o777 == 0o755
    _untouched(ran)


# Roo Code's record of the folders Haskap made is in the run's scratch: a folder it names
# outside the working copy stays.
def test_only_folders_of_the_working_copy_are_taken_away(ran):
    from adapters.roo_cli_adapter import runner

    (ran.person / "empty").mkdir()
    (ran.ctx.workspace / "link").symlink_to(ran.person)
    record = ran.ctx.scratch / runner.MADE_RECORD
    record.write_text(json.dumps([str(ran.person / "empty"),
                                  str(ran.ctx.workspace / "link" / "empty")]), encoding="utf-8")
    runner.unmade(record, ran.ctx.workspace)
    assert (ran.person / "empty").is_dir()
    assert not os.path.lexists(record)
    assert Path(ran.ctx.workspace / "link").is_symlink()
