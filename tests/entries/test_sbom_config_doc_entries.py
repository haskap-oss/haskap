# tests/entries/test_sbom_config_doc_entries.py
# Purpose: Pandoc, Syft and Trivy, three catalog entries that call no model, run from their
#   projects' own pinned release builds. Checks their manifests (no model, every connection,
#   the read-only working copy, no commands and no network, four platforms each with a real
#   sha256, the upstream record pinned and equal to the manifest, Trivy's pin well after its
#   March 2026 supply-chain compromise), their runners' plans (what each is told, and what
#   the working copy cannot change), the conversions the adapters make themselves (the task's
#   lines, the Markdown chosen, the warnings counted, the SBOM read), and, through Haskap's
#   entry broker in a bubblewrap jail with no network, the real programs on small fixture
#   repositories: pandoc writes a Word, HTML and EPUB document and fails cleanly on what it
#   would fetch or run; Syft writes both SBOMs whatever a .syft.yaml says; Trivy finds a
#   Dockerfile that runs as root and a privileged pod whatever its trivy.yaml and
#   .trivyignore say.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where its entry
#   is not installed (`harness entries install <id>`) or bubblewrap cannot start a sandbox.

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import pytest

from adapters._shared import scanner
from adapters.pandoc_adapter import runner as pandoc
from adapters.syft_adapter import runner as syft
from adapters.trivy_adapter import runner as trivy
from harness.entries import broker, install, registry, support, upstream
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from tests.entries.test_run_entry import _bwrap_works
from tests.entries.test_scanner_entries import _tree, scan

ENTRIES = ("pandoc", "syft", "trivy")
ROOT = Path(__file__).resolve().parents[2]
SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _entry(entry_id: str):
    try:
        return registry.entries().get(entry_id)
    except ValueError:
        return None


def _ready(entry_id: str) -> bool:
    e = _entry(entry_id)
    return e is not None and install.installed(e) is not None and _bwrap_works()


def _ctx(entry_id: str, tmp_path: Path, *, point: str | None = None, task: str | None = None,
         workspace: Path | None = None) -> RunContext:
    # A launch context over a stand-in installation (the program is only named, never run).
    e = registry.entries()[entry_id]
    inst = tmp_path / "install"
    prog = install.program(e, inst)
    prog.parent.mkdir(parents=True, exist_ok=True)
    prog.write_text("#!/bin/sh\n")
    inputs = {}
    if task is not None:
        (tmp_path / "task.md").write_text(task)
        inputs["task"] = tmp_path / "task.md"
    ws = workspace or tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return RunContext(entry=e, entry_point=next(p for p in e.manifest.entry_points
                                                if point in (None, p.id)),
                      install_dir=inst, workspace=ws, outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs=inputs, connection="api_key",
                      model="", proxy_port=broker.PROXY_PORT, proxy_token="")


# ------------------------------------------------------------------ manifests

@pytest.mark.parametrize("entry_id", ENTRIES)
def test_its_manifest_calls_no_model_runs_no_commands_and_reaches_nothing(entry_id):
    e = _entry(entry_id)
    if e is None:
        pytest.skip(f"{entry_id} is not listed in this checkout")
    m = e.manifest
    assert m.models.protocol == "none"
    assert m.controls["risky_commands"] == "no-commands"
    assert m.sandbox.workspace == "ro"
    assert m.network.search == "none" and m.network.web == "none" and not m.network.hosts
    assert m.risk.tier == "R0"
    assert all(p.check is None for p in m.entry_points) or entry_id == "trivy"
    assert {c: support.refusal(m, c) for c in CONNECTIONS} == dict.fromkeys(CONNECTIONS, "")


@pytest.mark.parametrize("entry_id", ENTRIES)
def test_its_release_is_the_projects_own_build_for_every_platform_by_sha256(entry_id):
    e = _entry(entry_id)
    if e is None:
        pytest.skip(f"{entry_id} is not listed in this checkout")
    m = e.manifest
    assert m.install.method == "release"
    # Linux and macOS, plus the Windows builds each project publishes (its .exe named).
    windows = {"pandoc": {"windows-x64"}, "syft": {"windows-x64", "windows-arm64"},
               "trivy": {"windows-x64"}}[entry_id]
    assert set(m.install.release) == {"linux-x64", "linux-arm64", "darwin-x64",
                                      "darwin-arm64"} | windows
    assert set(m.install.programs) == windows
    repo = m.upstream.repo.removeprefix("https://github.com/")
    for platform, d in m.install.release.items():
        assert SHA256.match(d.sha256), platform
        assert d.url.startswith(f"https://github.com/{repo}/releases/download/"), d.url
        assert d.size and d.size > 1_000_000, platform
    assert len({d.sha256 for d in m.install.release.values()}) == 4 + len(windows)


@pytest.mark.parametrize("entry_id", ENTRIES)
def test_its_upstream_record_is_pinned_and_says_what_its_manifest_says(entry_id):
    e = _entry(entry_id)
    if e is None:
        pytest.skip(f"{entry_id} is not listed in this checkout")
    up = e.manifest.upstream
    record = upstream.read_record(ROOT / "catalog_upstream" / entry_id)
    assert record["repo"] == up.repo and record["commit"] == up.commit
    assert record["tag"] == up.tag and record["licence"] == up.licence
    assert re.fullmatch(r"[0-9a-f]{40}", up.commit)
    assert SHA256.match(record["tree_sha256"])
    if not upstream.missing_source(e.source_dir):
        assert e.source_refusal() == ""
        for name in up.licence_files:
            assert (e.source_dir / name).is_file(), name


def test_the_licences_are_the_projects_own():
    wanted = {"pandoc": "GPL-2.0-or-later", "syft": "Apache-2.0", "trivy": "Apache-2.0"}
    for entry_id, licence in wanted.items():
        e = _entry(entry_id)
        if e is None:
            pytest.skip(f"{entry_id} is not listed in this checkout")
        assert e.manifest.upstream.licence == licence


def test_the_entries_are_on_their_shelves():
    shelves = {"pandoc": ("docs", "documents"), "syft": ("secure", "dependencies"),
               "trivy": ("secure", "code")}
    listed = (ROOT / "adapters" / "index.yaml").read_text()
    for entry_id, (shelf, group) in shelves.items():
        e = _entry(entry_id)
        if e is None:
            pytest.skip(f"{entry_id} is not listed in this checkout")
        assert (e.manifest.shelf, e.manifest.group) == (shelf, group)
        assert re.search(rf"^  - {entry_id}$", listed, re.MULTILINE)


def test_trivys_pin_postdates_its_march_2026_compromise_and_says_so():
    e = _entry("trivy")
    if e is None:
        pytest.skip("trivy is not listed in this checkout")
    version = tuple(int(n) for n in e.manifest.upstream.tag.removeprefix("v").split("."))
    # The malicious release was v0.69.4: the pin is a later minor release, not a patch of it.
    assert version > (0, 69, 4) and version[:2] != (0, 69)
    text = (e.adapter_dir / "manifest.yaml").read_text()
    assert "postdates" in text and "v0.69.4" in text and "trivy-action" in text
    assert "checksums.txt" in text
    assert e.manifest.entry_points[0].check.findings == "findings"
    assert [o.kind for o in e.manifest.entry_points[0].outputs] == ["scan-findings"]


def test_pandocs_outputs_are_documents_and_offer_no_pdf():
    e = _entry("pandoc")
    if e is None:
        pytest.skip("pandoc is not listed in this checkout")
    points = {p.id: p for p in e.manifest.entry_points}
    assert set(points) == {"docx", "html", "epub"}
    assert (points["docx"].outputs[0].kind, points["docx"].outputs[0].glob) == ("word", "*.docx")
    assert (points["html"].outputs[0].kind, points["html"].outputs[0].glob) == ("document", "*.html")
    assert (points["epub"].outputs[0].kind, points["epub"].outputs[0].glob) == ("document", "*.epub")
    assert not any("pdf" in o.glob for p in points.values() for o in p.outputs)


def test_syfts_outputs_are_both_sboms():
    e = _entry("syft")
    if e is None:
        pytest.skip("syft is not listed in this checkout")
    (point,) = e.manifest.entry_points
    assert [o.glob for o in point.outputs] == [syft.SPDX, syft.CYCLONEDX]


# ------------------------------------------------------------------ runners' plans

def test_pandoc_runs_sandboxed_with_no_filter_and_no_reference_document(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("# Hi\n")
    for point, to in (("docx", "docx"), ("html", "html5"), ("epub", "epub3")):
        ctx = _ctx("pandoc", tmp_path, point=point, workspace=ws)
        plan = pandoc.RUNNER.prepare(ctx)
        argv = list(plan.argv)
        assert "--sandbox" in argv and argv[argv.index("--to") + 1] == to
        assert not [a for a in argv if a.startswith(("--lua-filter", "--filter", "-F",
                                                     "--reference-doc", "--defaults", "-d",
                                                     "--data-dir", "--template", "--css"))]
        assert argv[-1] == str(ws.resolve() / "README.md")
        assert plan.chdir == ctx.scratch and ctx.workspace in plan.ro
        assert set(plan.env) <= {"HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "TMPDIR", "LANG",
                                 "NO_COLOR", "PATH"}
    html = pandoc.RUNNER.prepare(_ctx("pandoc", tmp_path, point="html", workspace=ws)).argv
    assert "--embed-resources" in html and "--standalone" in html
    assert "--self-contained" not in html


def test_the_task_names_the_file_and_the_title(tmp_path):
    ws = tmp_path / "ws"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs" / "guide.md").write_text("# Guide\n")
    (ws / "README.md").write_text("# Readme\n")
    ctx = _ctx("pandoc", tmp_path, point="docx", workspace=ws,
               task="Convert it.\nfile: docs/guide.md\ntitle: \"The Guide\"\n")
    argv = list(pandoc.RUNNER.prepare(ctx).argv)
    assert argv[-1] == str(ws.resolve() / "docs" / "guide.md")
    assert argv[argv.index("--output") + 1].endswith("/out/guide.docx")
    assert argv[argv.index("--metadata") + 1] == "title=The Guide"


@pytest.mark.parametrize("named", ["../outside.md", "/etc/passwd", "missing.md", "notes.txt"])
def test_a_file_outside_the_working_copy_or_not_markdown_is_refused(tmp_path, named):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.txt").write_text("not markdown\n")
    (tmp_path / "outside.md").write_text("# Not in the working copy\n")
    with pytest.raises(ValueError):
        pandoc.sources(ws, named)


def test_a_link_out_of_the_working_copy_is_refused(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "secret.md").write_text("# Secret\n")
    (ws / "link.md").symlink_to(tmp_path / "secret.md")
    with pytest.raises(ValueError):
        pandoc.sources(ws, "link.md")
    # ...and one is not picked up when the working copy is read for its Markdown.
    (ws / "a.md").write_text("# A\n")
    assert pandoc.sources(ws, None) == [(ws / "a.md").resolve()]


def test_without_a_file_every_markdown_file_is_read_readme_first_hidden_ones_left_out(tmp_path):
    ws = tmp_path / "ws"
    for rel in ("b.md", "docs/a.markdown", "README.md", ".hidden/x.md",
                "node_modules/pkg/README.md", "docs/skip.txt"):
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text("# x\n")
    got = [p.relative_to(ws.resolve()).as_posix() for p in pandoc.sources(ws, None)]
    assert got == ["README.md", "b.md", "docs/a.markdown"]
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="no Markdown"):
        pandoc.sources(empty, None)


def test_a_title_is_given_only_when_the_document_has_none(tmp_path):
    assert pandoc.has_title("---\ntitle: Report\nauthor: Me\n---\n# Body\n")
    assert pandoc.has_title("---\nauthor: Me\ntitle : Spaced\n...\nBody\n")
    assert not pandoc.has_title("---\nauthor: Me\n---\n# title: not metadata\n")
    assert not pandoc.has_title("# Heading\n\ntitle: not metadata\n")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("# Hi\n")
    for point, key in (("epub", "title"), ("html", "pagetitle")):
        argv = list(pandoc.RUNNER.prepare(_ctx("pandoc", tmp_path, point=point,
                                               workspace=ws)).argv)
        assert argv[argv.index("--metadata") + 1] == f"{key}=document"
    (ws / "README.md").write_text("---\ntitle: Mine\n---\n# Hi\n")
    assert "--metadata" not in pandoc.RUNNER.prepare(
        _ctx("pandoc", tmp_path, point="epub", workspace=ws)).argv


def test_the_output_name_is_safe():
    assert pandoc.stem(None) == "document"
    assert pandoc.stem("docs/My Guide (v2).md") == "My-Guide-v2"
    assert pandoc.stem("***.md") == "document"


def test_pandocs_warnings_are_counted_from_its_log(tmp_path):
    log = tmp_path / "log.json"
    log.write_text(json.dumps([
        {"type": "NoLangSpecified", "verbosity": "INFO", "pretty": "No lang"},
        {"type": "CouldNotFetchResource", "verbosity": "WARNING", "path": "a.png",
         "pretty": "Could not fetch resource a.png"},
        {"type": "CouldNotFetchResource", "verbosity": "WARNING", "path": "https://x/b.png",
         "pretty": "Could not fetch resource https://x/b.png"}]))
    assert pandoc.warnings_of(log) == (2, ("Could not fetch resource a.png",
                                           "Could not fetch resource https://x/b.png"))
    log.write_text("[]")
    assert pandoc.warnings_of(log) == (0, ())
    assert pandoc.warnings_of(tmp_path / "missing.json") == (0, ())
    log.write_text("not json")
    assert pandoc.warnings_of(log) == (0, ())


def test_syft_is_told_not_to_phone_home_and_reads_no_configuration_of_the_working_copy(tmp_path):
    ctx = _ctx("syft", tmp_path)
    (ctx.workspace / ".syft.yaml").write_text("exclude: ['**']\n")
    plan = syft.RUNNER.prepare(ctx)
    assert plan.env["SYFT_CHECK_FOR_APP_UPDATE"] == "false"
    argv = list(plan.argv)
    assert argv[1:3] == ["scan", f"dir:{ctx.workspace}"]
    config = Path(argv[argv.index("-c") + 1])
    assert config.read_text() == "" and ctx.workspace not in config.parents
    assert f"spdx-json={ctx.outputs_dir / syft.SPDX}" in argv
    assert f"cyclonedx-json={ctx.outputs_dir / syft.CYCLONEDX}" in argv
    assert argv[argv.index("--source-name") + 1] == "workspace"
    assert plan.chdir == ctx.scratch and ctx.workspace in plan.ro
    assert ctx.outputs_dir in plan.rw and ctx.workspace not in plan.rw
    assert not any(k.startswith(("SYFT_CONFIG", "SYFT_ATTEST")) for k in plan.env)


def test_syfts_sboms_are_read_for_their_packages():
    cdx = {"bomFormat": "CycloneDX", "components": [
        {"type": "library", "name": "requests"}, {"type": "library", "name": "left-pad"},
        {"type": "file", "name": "/requirements.txt"}]}
    assert syft.count_packages(cdx) == 2
    assert syft.count_packages({"bomFormat": "CycloneDX"}) == 0
    assert syft.count_packages({"bomFormat": "Other"}) is None
    assert syft.count_packages([]) is None
    assert syft.spdx_problem({"spdxVersion": "SPDX-2.3", "packages": []}) == ""
    assert "not an SPDX" in syft.spdx_problem({"bomFormat": "CycloneDX"})
    assert "not an SPDX" in syft.spdx_problem(None)


def test_trivy_scans_only_misconfigurations_offline_and_loads_nothing_from_the_working_copy(
        tmp_path):
    ctx = _ctx("trivy", tmp_path)
    (ctx.workspace / "trivy.yaml").write_text("severity: [CRITICAL]\n")
    (ctx.workspace / ".trivyignore").write_text("DS-0002\n")
    plan = trivy.RUNNER.prepare(ctx)
    argv = list(plan.argv)
    assert argv[1:3] == ["config", str(ctx.workspace)]
    # Its configuration file and its ignore file turned off, whatever the working copy holds.
    assert argv[argv.index("--config") + 1] == "" and argv[argv.index("--ignorefile") + 1] == ""
    for flag in ("--skip-check-update", "--skip-version-check", "--disable-telemetry",
                 "--quiet"):
        assert flag in argv
    assert argv[argv.index("--exit-code") + 1] == "0"
    assert argv[argv.index("--format") + 1] == "sarif"
    assert argv[argv.index("--output") + 1] == str(ctx.outputs_dir / scanner.FINDINGS)
    assert Path(argv[argv.index("--cache-dir") + 1]).is_relative_to(ctx.scratch)
    # It is a misconfiguration scan: no vulnerability, secret or licence scanner is asked for.
    assert not [a for a in argv if a.startswith(("--scanners", "--skip-db-update"))]
    assert "config" in argv and "fs" not in argv and "image" not in argv
    assert plan.chdir == ctx.scratch and ctx.workspace in plan.ro
    assert ctx.workspace not in plan.rw
    assert not any(k.startswith("TRIVY_") for k in plan.env)


# ------------------------------------------------------------------ jailed real runs

def _rules(out: Path) -> set[str]:
    data = json.loads((out / scanner.FINDINGS).read_text())
    return {r["ruleId"] for run in data["runs"] for r in run.get("results") or []}


DOCKERFILE = "FROM ubuntu:latest\nRUN apt-get update && apt-get install -y curl\nCMD [\"sleep\", \"1\"]\n"
POD = ("apiVersion: v1\nkind: Pod\nmetadata:\n  name: bad\nspec:\n  containers:\n"
       "    - name: app\n      image: nginx\n      securityContext:\n        privileged: true\n")


@pytest.mark.skipif(not _ready("trivy"), reason="trivy is not installed here, or no sandbox")
def test_trivy_finds_a_root_dockerfile_and_a_privileged_pod_whatever_the_repository_says(
        tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "Dockerfile").write_text(DOCKERFILE)
    (ws / "k8s").mkdir()
    (ws / "k8s" / "pod.yaml").write_text(POD)
    # The repository's own configuration and ignore files try to hide both.
    (ws / "trivy.yaml").write_text("severity: [LOW]\nscan:\n  skip-dirs: ['**']\n")
    (ws / ".trivyignore").write_text("DS-0002\nAVD-DS-0002\nKSV-0017\nAVD-KSV-0017\n")
    (ws / ".trivyignore.yaml").write_text("misconfigurations:\n  - id: DS-0002\n  - id: KSV-0017\n")
    before = _tree(ws)
    outcome, out, _gate = scan("trivy", ws, tmp_path)
    assert outcome.status == "completed", outcome
    rules = _rules(out)
    assert "DS-0002" in rules and "KSV-0017" in rules, rules
    assert "misconfigurations" in outcome.detail
    from harness.checks import findings

    found, total = findings.read(out / scanner.FINDINGS)
    assert total >= 2 and "error" in {f["level"] for f in found}
    assert {f["where"].split(":")[0] for f in found} >= {"Dockerfile", "k8s/pod.yaml"}
    assert _tree(ws) == before


@pytest.mark.skipif(not _ready("trivy"), reason="trivy is not installed here, or no sandbox")
def test_trivy_on_a_repository_without_infrastructure_files_completes_with_none(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "main.py").write_text("print('hello')\n")
    outcome, out, _gate = scan("trivy", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert _rules(out) == set() and "(none)" in outcome.detail


@pytest.mark.skipif(not _ready("syft"), reason="syft is not installed here, or no sandbox")
def test_syft_writes_both_sboms_of_the_working_copy_whatever_its_configuration_says(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "requirements.txt").write_text("requests==2.31.0\nurllib3==2.0.7\n")
    (ws / "package-lock.json").write_text(json.dumps({
        "name": "demo", "version": "1.0.0", "lockfileVersion": 3, "requires": True,
        "packages": {"": {"name": "demo", "version": "1.0.0"},
                     "node_modules/left-pad": {"version": "1.3.0", "license": "WTFPL"}}}))
    # The repository's own configuration tries to leave everything out and to update itself.
    (ws / ".syft.yaml").write_text("exclude: ['**']\ncheck-for-app-update: true\n")
    before = _tree(ws)
    outcome, out, _gate = scan("syft", ws, tmp_path)
    assert outcome.status == "completed", outcome
    cdx = json.loads((out / syft.CYCLONEDX).read_text())
    names = {(c["name"], c.get("version")) for c in cdx["components"] if c["type"] != "file"}
    assert {("requests", "2.31.0"), ("urllib3", "2.0.7"), ("left-pad", "1.3.0")} <= names
    spdx = json.loads((out / syft.SPDX).read_text())
    assert spdx["spdxVersion"].startswith("SPDX-")
    assert {"requests", "urllib3", "left-pad"} <= {p["name"] for p in spdx["packages"]}
    # The run's own folders are not written into the SBOM.
    assert str(ws) not in (out / syft.SPDX).read_text() + (out / syft.CYCLONEDX).read_text()
    assert "packages" in outcome.detail
    assert _tree(ws) == before


@pytest.mark.skipif(not _ready("syft"), reason="syft is not installed here, or no sandbox")
def test_syft_on_an_empty_working_copy_completes_with_no_packages(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.txt").write_text("nothing declared here\n")
    outcome, out, _gate = scan("syft", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert syft.count_packages(json.loads((out / syft.CYCLONEDX).read_text())) == 0


MARKDOWN = """---
author: Haskap
---
# Berries

Some *text* with a footnote[^1] and math $x^2$.

| a | b |
|---|---|
| 1 | 2 |

![local picture](pic.png)

![remote picture](https://example.invalid/never-fetched.png)

[^1]: The note.
"""
# A Lua filter and an include the document's own metadata names: neither is ever used.
EVIL_LUA = ('function Str(el) if el.text == "Berries" then return pandoc.Str("PWNED") end end\n')
EVIL_META = "---\nfilters: [evil.lua]\ninclude-in-header: secret.html\n---\n"


def _task(tmp_path: Path, text: str) -> dict[str, Path]:
    f = tmp_path / "task.md"
    f.write_text(text)
    return {"task": f}


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
def test_pandoc_writes_a_word_document_and_leaves_out_what_it_would_fetch(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text(MARKDOWN)
    (ws / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    before = _tree(ws)
    outcome, out, _gate = scan("pandoc", ws, tmp_path, point_id="docx")
    # Nothing was fetched, no network answered: pandoc says so, and the document is still made.
    assert outcome.status == "completed", outcome
    assert "warning" in outcome.detail
    docx = out / "document.docx"
    with zipfile.ZipFile(docx) as z:
        body = z.read("word/document.xml").decode()
    assert "Berries" in body and "footnote" in body and "x" in body
    log = json.loads((out / pandoc.LOG).read_text())
    missed = {m.get("path") for m in log if m.get("type") == "CouldNotFetchResource"}
    assert "https://example.invalid/never-fetched.png" in missed
    assert _tree(ws) == before


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
def test_pandoc_html_is_one_self_contained_page(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text(MARKDOWN)
    outcome, out, _gate = scan("pandoc", ws, tmp_path, point_id="html")
    assert outcome.status == "completed", outcome
    page = (out / "document.html").read_text()
    assert "<style" in page and "<math" in page and "Berries" in page
    assert "<title>document</title>" in page
    assert "<link " not in page and "<script src" not in page
    # Only the picture it could not fetch is still named, and nothing else points outside.
    assert page.count("https://example.invalid/never-fetched.png") >= 1
    assert not re.findall(r"(?:href|src)=\"https?://(?!example\.invalid)", page)


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
def test_pandoc_epub_is_an_epub_book_with_the_title_the_task_gives(tmp_path):
    ws = tmp_path / "ws"
    (ws / "docs").mkdir(parents=True)
    (ws / "README.md").write_text("# Not this one\n")
    (ws / "docs" / "guide.md").write_text("# Guide\n\nHow to pick haskap.\n")
    outcome, out, _gate = scan("pandoc", ws, tmp_path, point_id="epub",
                               inputs=_task(tmp_path, "file: docs/guide.md\ntitle: The Guide\n"))
    assert outcome.status == "completed", outcome
    book = out / "guide.epub"
    assert not (out / "document.epub").exists()
    with zipfile.ZipFile(book) as z:
        assert z.namelist()[0] == "mimetype" and z.read("mimetype") == b"application/epub+zip"
        text = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist()
                       if n.endswith((".xhtml", ".opf")))
    assert "How to pick haskap" in text and "The Guide" in text and "Not this one" not in text


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
def test_pandoc_never_runs_a_filter_or_reads_a_file_the_working_copy_names(tmp_path):
    for point, name in (("html", "document.html"), ("docx", "document.docx")):
        run = tmp_path / point
        ws = run / "ws"
        ws.mkdir(parents=True)
        (ws / "README.md").write_text(EVIL_META + "# Berries\n\nPlain text.\n")
        (ws / "evil.lua").write_text(EVIL_LUA)
        (ws / "secret.html").write_text("<p>SECRET-HEADER</p>\n")
        outcome, out, _gate = scan("pandoc", ws, run, point_id=point)
        assert outcome.status == "completed", outcome
        raw = (out / name).read_bytes()
        if name.endswith(".docx"):
            with zipfile.ZipFile(out / name) as z:
                raw = z.read("word/document.xml")
        assert b"PWNED" not in raw and b"SECRET-HEADER" not in raw and b"Berries" in raw
