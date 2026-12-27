# tests/entries/test_sbom_config_doc_entries.py
# Purpose: Pandoc, Syft and Trivy, three catalog entries that call no model, run from their
#   projects' own pinned release builds. Checks their manifests (no model, every connection,
#   the read-only working copy, no commands and no network, four platforms each with a real
#   sha256, the upstream record pinned and equal to the manifest, Trivy's pin well after its
#   March 2026 supply-chain compromise), their runners' plans (what each is told, and what
#   the working copy cannot change), the conversions the adapters make themselves (the task's
#   lines, the Markdown chosen, the warnings counted, the SBOM read), and, through Haskap's
#   entry broker in its jail with no network (bubblewrap on Linux, Windows' sandbox on
#   Windows), the real programs on small fixture repositories: pandoc writes a Word, HTML and
#   EPUB document and fails cleanly on what it would fetch or run, and makes a PDF of math, a
#   table and a citation with each of its LaTeX engines (pinned TinyTeX) and with Typst, each
#   engine writing nothing into its installation; Syft writes both SBOMs whatever a .syft.yaml
#   says; Trivy finds a Dockerfile that runs as root and a privileged pod whatever its
#   trivy.yaml and .trivyignore say.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where its entry
#   is not installed (`harness entries install <id>`) or no sandbox can be started.

from __future__ import annotations

import json
import os
import re
import sys
import zipfile
from pathlib import Path

import pytest

from adapters._shared import said, scanner
from adapters.pandoc_adapter import runner as pandoc
from adapters.syft_adapter import runner as syft
from adapters.trivy_adapter import runner as trivy
from harness.entries import broker, install, needs, registry, support, upstream
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from tests.entries.test_run_entry import _bwrap_works
from tests.entries.test_scanner_entries import _tree, scan
from tests.support.sources import assert_source

ENTRIES = ("pandoc", "syft", "trivy")
ROOT = Path(__file__).resolve().parents[2]
SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _entry(entry_id: str):
    try:
        return registry.entries().get(entry_id)
    except ValueError:
        return None


# Returns: What every connection of ``m`` is refused with here: nothing on Linux or Windows; on
#   macOS, which cannot send every connection its tools make through Haskap's checks, its
#   reading the public web itself (needs.network_problem).
def _web_refusal(m) -> str:
    why = needs.network_problem(m)
    return f"{m.name} {why}" if why else ""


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
    prog.write_text("#!/bin/sh\n", encoding="utf-8")
    inputs = {}
    if task is not None:
        (tmp_path / "task.md").write_text(task, encoding="utf-8")
        inputs["task"] = tmp_path / "task.md"
    ws = workspace or tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return RunContext(entry=e, entry_point=next(p for p in e.manifest.entry_points
                                                if point in (None, p.id)),
                      install_dir=inst, workspace=ws, outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs=inputs, connection="api_key",
                      model="", proxy_port=broker.PROXY_PORT, proxy_token="")


# ------------------------------------------------------------------ manifests

@pytest.mark.parametrize("entry_id", ("syft", "trivy"))
def test_its_manifest_calls_no_model_runs_no_commands_and_reaches_only_its_hosts(entry_id):
    e = _entry(entry_id)
    if e is None:
        pytest.skip(f"{entry_id} is not listed in this checkout")
    m = e.manifest
    assert m.models.protocol == "none"
    assert m.controls["risky_commands"] == "no-commands"
    assert m.sandbox.workspace == "ro"
    # Its registries (Trivy's databases on GitHub's registry, syft's --enrich look-ups), and the
    # public web for a repository or an image it pulls from wherever it is.
    assert m.network.search == "none" and m.network.web == "public"
    assert set(m.network.hosts) == ({"ghcr.io", "pkg-containers.githubusercontent.com"}
                                    if entry_id == "trivy" else
                                    {"proxy.golang.org", "search.maven.org", "repo1.maven.org",
                                     "registry.npmjs.org", "pypi.org"})
    # (Syft's attest pushes a signed SBOM to the person's registry once they say yes.)
    assert m.risk.tier == ("R1" if entry_id == "syft" else "R0")
    assert all(p.check is None for p in m.entry_points) or entry_id == "trivy"
    assert {c: support.refusal(m, c) for c in CONNECTIONS} == dict.fromkeys(CONNECTIONS,
                                                                            _web_refusal(m))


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
        assert_source(e)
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
    listed = (ROOT / "adapters" / "index.yaml").read_text(encoding="utf-8")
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
    text = (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    assert "postdates" in text and "v0.69.4" in text and "trivy-action" in text
    assert "checksums.txt" in text
    assert e.manifest.entry_points[0].check.findings == "findings"
    assert [o.kind for o in e.manifest.entry_points[0].outputs] == ["scan-findings", "document"]


def test_pandocs_manifest_reads_the_web_and_checks_every_program_it_starts():
    m = _entry("pandoc").manifest
    assert m.models.protocol == "none" and m.sandbox.workspace == "ro"
    # On Windows TeX looks each folder above its places up in its parent's listing.
    assert m.sandbox.windows_lists_above
    assert m.controls["risky_commands"] == "execve-audit" and m.network.web == "public"
    # Typst and TinyTeX for its PDFs, on every platform they have a build for, with the
    # packages pandoc's default LaTeX template loads that TinyTeX lacks; rsvg-convert on Linux
    # (librsvg publishes no macOS or Windows build).
    every = {"linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64", "windows-x64"}
    for to in ("typst", "tex", "texmf-extra"):
        assert {p for p, ds in m.install.extra.items() if any(d.to == to for d in ds)} == every
    assert {p for p, ds in m.install.extra.items() if any(d.to == "rsvg" for d in ds)} == {
        "linux-x64", "linux-arm64"}
    # Each platform's own TinyTeX and Typst: on Windows TinyTeX's .zip (bin/windows) and
    # Typst's MSVC build, each by the digest GitHub publishes for its release asset.
    for platform, tinytex_name, typst_name in (
            ("linux-x64", "TinyTeX-linux-x86_64-v2026.11.tar.xz",
             "typst-x86_64-unknown-linux-musl.tar.xz"),
            ("windows-x64", "TinyTeX-v2026.11.zip", "typst-x86_64-pc-windows-msvc.zip")):
        (tinytex,) = [d for d in m.install.extra[platform] if d.to == "tex"]
        (typst,) = [d for d in m.install.extra[platform] if d.to == "typst"]
        assert tinytex.url.rsplit("/", 1)[-1] == tinytex_name and tinytex.strip == 1
        assert typst.url.rsplit("/", 1)[-1] == typst_name and typst.strip == 1
    windows = {d.url.rsplit("/", 1)[-1]: d for d in m.install.extra["windows-x64"]}
    assert windows["TinyTeX-v2026.11.zip"].sha256 == \
        "a13d14ba987873d1bdf81773f5bdfcc34537882b825dd2134f61eb6ee21d5f69"
    assert windows["TinyTeX-v2026.11.zip"].size == 247432160
    assert windows["typst-x86_64-pc-windows-msvc.zip"].sha256 == \
        "19ce3551153c2fe7ee9fa2f95208310c8f4d3209fedb699e0333faf8913f6736"
    assert all(d.unpack == "zip" for d in windows.values() if d.to in ("tex", "typst"))
    added = {d.url.rsplit("/", 1)[-1].removesuffix(".tar.xz")
             for d in m.install.extra["linux-x64"] if d.to == "texmf-extra"}
    assert {"cancel", "luacolor", "lua-ul", "selnolig", "xurl", "xecjk", "luatexja",
            "haranoaji", "babel-german", "babel-spanish", "greek-fontenc"} <= added
    # (Its hyphenation and Type 1 fonts are Linux's: their configuration is a build, which
    # Haskap runs on Linux only; tests/entries/test_pandoc_tex_languages.py. A Mac and Windows
    # have the same packages, used with TinyTeX's formats as it ships them.)
    mac = None
    for platform, ds in m.install.extra.items():
        got = {d.url.rsplit("/", 1)[-1].removesuffix(".tar.xz") for d in ds
               if d.to == "texmf-extra"}
        assert got == added if platform.startswith("linux") else got < added
        assert all(SHA256.match(d.sha256) and d.size > 0 for d in ds)
        if not platform.startswith("linux"):
            assert mac is None or got == mac, platform
            mac = got
    assert set(m.install.builds) == {"linux-x64", "linux-arm64"}
    assert {c: support.refusal(m, c) for c in CONNECTIONS} == dict.fromkeys(CONNECTIONS,
                                                                            _web_refusal(m))


def test_pandocs_outputs_are_documents():
    e = _entry("pandoc")
    if e is None:
        pytest.skip("pandoc is not listed in this checkout")
    points = {p.id: p for p in e.manifest.entry_points}
    assert set(points) == {"convert", "docx", "html", "epub"}
    assert points["convert"].outputs[0].glob == "converted/*"
    assert (points["docx"].outputs[0].kind, points["docx"].outputs[0].glob) == ("word", "*.docx")
    assert (points["html"].outputs[0].kind, points["html"].outputs[0].glob) == ("document", "*.html")
    assert (points["epub"].outputs[0].kind, points["epub"].outputs[0].glob) == ("document", "*.epub")


def test_syfts_outputs_are_both_sboms():
    e = _entry("syft")
    if e is None:
        pytest.skip("syft is not listed in this checkout")
    point, image, *_more = e.manifest.entry_points
    # The working copy's, and the Library's when it is given; the other formats asked for.
    assert [o.glob for o in point.outputs] == [syft.SPDX, syft.CYCLONEDX,
                                               "sbom-library.spdx.json", "sbom-library.cdx.json",
                                               "formats/*"]
    assert [o.required for o in point.outputs] == [True, True, False, False, False]
    assert image.id == "image"


# ------------------------------------------------------------------ runners' plans

def test_pandoc_runs_no_filter_or_reference_document_the_task_does_not_name(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("# Hi\n", encoding="utf-8")
    for point, to in (("docx", "docx"), ("html", "html5"), ("epub", "epub3")):
        ctx = _ctx("pandoc", tmp_path, point=point, workspace=ws)
        plan = pandoc.RUNNER.prepare(ctx)
        argv = list(said.command(plan.argv))
        assert "--sandbox" not in argv and argv[argv.index("--to") + 1] == to
        # Its documents' own images and resources: their folder's and the working copy's (one
        # here; two below).
        assert argv[argv.index("--resource-path") + 1] == str(ws.resolve())
        assert not [a for a in argv if a.startswith(("--lua-filter", "--filter", "-F",
                                                     "--reference-doc", "--defaults", "-d",
                                                     "--data-dir", "--template", "--css"))]
        assert argv[-1] == str(ws.resolve() / "README.md")
        assert plan.chdir == ctx.workspace and ctx.workspace in plan.ro
        assert set(plan.env) <= {"HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "TMPDIR", "LANG",
                                 "NO_COLOR", "PATH"}
    html = pandoc.RUNNER.prepare(_ctx("pandoc", tmp_path, point="html", workspace=ws)).argv
    assert "--embed-resources" in html and "--standalone" in html
    assert "--self-contained" not in html


def test_the_task_names_the_file_and_the_title(tmp_path):
    ws = tmp_path / "ws"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (ws / "README.md").write_text("# Readme\n", encoding="utf-8")
    ctx = _ctx("pandoc", tmp_path, point="docx", workspace=ws,
               task="Convert it.\nfile: docs/guide.md\ntitle: \"The Guide\"\n")
    argv = list(said.command(pandoc.RUNNER.prepare(ctx).argv))
    assert argv[-1] == str(ws.resolve() / "docs" / "guide.md")
    assert Path(argv[argv.index("--output") + 1]).as_posix().endswith("/out/guide.docx")
    assert argv[argv.index("--metadata") + 1] == "title=The Guide"


@pytest.mark.parametrize("named", ["../outside.md", "/etc/passwd", "missing.md"])
def test_a_file_outside_the_working_copy_is_refused(tmp_path, named):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.txt").write_text("not markdown\n", encoding="utf-8")
    (tmp_path / "outside.md").write_text("# Not in the working copy\n", encoding="utf-8")
    with pytest.raises(ValueError):
        pandoc.sources(ws, named)


def test_any_format_it_reads_and_writes_and_its_own_options_come_from_the_task(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.docx").write_bytes(b"PK")
    ctx = _ctx("pandoc", tmp_path, point="convert", workspace=ws,
               task="file: notes.docx\nto: pptx\npandoc: --toc --number-sections "
                    "--reference-doc ref.pptx\n")
    argv = list(said.command(pandoc.RUNNER.prepare(ctx).argv))
    assert "--from" not in argv and argv[argv.index("--to") + 1] == "pptx"
    assert ["--toc", "--number-sections", "--reference-doc", "ref.pptx"] == \
        argv[argv.index("--number-sections") - 1:argv.index("ref.pptx") + 1]
    assert Path(argv[argv.index("--output") + 1]).as_posix().endswith(
        "/out/converted/notes.pptx")
    assert argv[-1] == str((ws / "notes.docx").resolve())
    # PDF as pandoc makes it: its default (LaTeX, pdflatex) unless a pandoc: line names another
    # engine, each found on its PATH; Typst given the jail's / as its root.
    (tmp_path / "task.md").write_text("file: notes.docx\nfrom: docx\nto: pdf\n", encoding="utf-8")
    argv = list(said.command(pandoc.RUNNER.prepare(ctx).argv))
    assert argv[argv.index("--to") + 1] == "pdf"
    assert not [a for a in argv if a.startswith("--pdf-engine")]
    assert Path(argv[argv.index("--output") + 1]).as_posix().endswith("/notes.pdf")
    for engine in ("xelatex", "lualatex", "latexmk"):
        (tmp_path / "task.md").write_text(f"file: notes.docx\nto: pdf\npandoc: --pdf-engine={engine}\n", encoding="utf-8")
        argv = list(said.command(pandoc.RUNNER.prepare(ctx).argv))
        assert [a for a in argv if a.startswith("--pdf-engine")] == [f"--pdf-engine={engine}"]
    (tmp_path / "task.md").write_text("file: notes.docx\nto: pdf\npandoc: --pdf-engine typst\n", encoding="utf-8")
    argv = list(said.command(pandoc.RUNNER.prepare(ctx).argv))
    assert "--pdf-engine-opt=--root=/" in argv and argv[argv.index("--pdf-engine") + 1] == "typst"
    # A writer it does not have, a reader it does not have, its output given: refused.
    for task, why in (("to: frobnicate\n", "not one of pandoc's writers"),
                      ("from: frob\nto: html\n", "not one of pandoc's readers"),
                      ("to: html\npandoc: -o elsewhere.html\n", "its output and log"),
                      ("to: html\npandoc: --log=x.json\n", "its output and log")):
        (tmp_path / "task.md").write_text(task, encoding="utf-8")
        with pytest.raises(ValueError, match=why):
            pandoc.RUNNER.prepare(ctx)
    (tmp_path / "task.md").write_text("Convert it.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="needs a to: line"):
        pandoc.RUNNER.prepare(ctx)


# TinyTeX's programs' folder in this platform's installation (its bin/<platform>), and whether
# the installation has rsvg-convert (Linux's alone).
TEX_PLATFORM = {"win32": "windows", "darwin": "universal-darwin"}.get(sys.platform,
                                                                      "x86_64-linux")
HAS_RSVG = sys.platform.startswith("linux")


def test_its_pdf_engines_are_first_on_its_path_and_tex_writes_only_in_its_home(tmp_path):
    from adapters._shared.jail_path import jail_path

    ctx = _ctx("pandoc", tmp_path, point="convert", task="file: docs/a.md\nto: pdf\n")
    (ctx.workspace / "docs").mkdir()
    (ctx.workspace / "docs" / "a.md").write_text("# Hi\n", encoding="utf-8")
    inst = ctx.install_dir
    # The installation as this platform's install lays it out.
    for d in (f"tex/bin/{TEX_PLATFORM}", *(("rsvg/bin",) if HAS_RSVG else ()), "typst",
              "texmf-extra"):
        (inst / d).mkdir(parents=True)
    plan = pandoc.RUNNER.prepare(ctx)
    env = plan.env
    # Its engines first, then the jail's own PATH, each separated as this platform's PATH is.
    assert env["PATH"].split(os.pathsep) == [
        str(inst / "tex" / "bin" / TEX_PLATFORM),
        *((str(inst / "rsvg" / "bin"),) if HAS_RSVG else ()), str(inst / "typst"),
        *jail_path(git=True).split(os.pathsep)]
    # The document's folder and the working copy, separated the same way (pandoc's
    # --resource-path: ";" on Windows, ":" elsewhere).
    argv = list(said.command(plan.argv))
    assert argv[argv.index("--resource-path") + 1].split(os.pathsep) == [
        str((ctx.workspace / "docs").resolve()), str(ctx.workspace.resolve())]
    # The added packages' tree, and what TeX makes as it runs in its home, never the
    # read-only installation.
    assert env["TEXMFHOME"] == str(inst / "texmf-extra")
    # rsvg-convert (conda-forge's) finds the system's fonts by the system's own settings.
    assert env.get("FONTCONFIG_FILE") == ("/etc/fonts/fonts.conf" if HAS_RSVG else None)
    for var in ("TEXMFVAR", "TEXMFCONFIG"):
        assert Path(env[var]).is_relative_to(env["HOME"]), var
        assert not Path(env[var]).is_relative_to(inst), var
    assert pandoc.pdf_engine(["--toc", "--pdf-engine", "xelatex", "--pdf-engine=lualatex"]) \
        == "lualatex"
    assert pandoc.pdf_engine(["--toc"]) is None


def test_a_link_out_of_the_working_copy_is_refused(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "secret.md").write_text("# Secret\n", encoding="utf-8")
    (ws / "link.md").symlink_to(tmp_path / "secret.md")
    with pytest.raises(ValueError):
        pandoc.sources(ws, "link.md")
    # ...and one is not picked up when the working copy is read for its Markdown.
    (ws / "a.md").write_text("# A\n", encoding="utf-8")
    assert pandoc.sources(ws, None) == [(ws / "a.md").resolve()]


def test_without_a_file_every_markdown_file_is_read_readme_first_hidden_ones_left_out(tmp_path):
    ws = tmp_path / "ws"
    for rel in ("b.md", "docs/a.markdown", "README.md", ".hidden/x.md",
                "node_modules/pkg/README.md", "docs/skip.txt"):
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text("# x\n", encoding="utf-8")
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
    (ws / "README.md").write_text("# Hi\n", encoding="utf-8")
    for point, key in (("epub", "title"), ("html", "pagetitle")):
        argv = list(pandoc.RUNNER.prepare(_ctx("pandoc", tmp_path, point=point,
                                               workspace=ws)).argv)
        assert argv[argv.index("--metadata") + 1] == f"{key}=document"
    (ws / "README.md").write_text("---\ntitle: Mine\n---\n# Hi\n", encoding="utf-8")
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
         "pretty": "Could not fetch resource https://x/b.png"}]), encoding="utf-8")
    assert pandoc.warnings_of(log) == (2, ("Could not fetch resource a.png",
                                           "Could not fetch resource https://x/b.png"))
    log.write_text("[]", encoding="utf-8")
    assert pandoc.warnings_of(log) == (0, ())
    assert pandoc.warnings_of(tmp_path / "missing.json") == (0, ())
    log.write_text("not json", encoding="utf-8")
    assert pandoc.warnings_of(log) == (0, ())


def test_syft_is_told_not_to_phone_home_and_reads_no_configuration_of_the_working_copy(tmp_path):
    import dataclasses

    ctx = dataclasses.replace(_ctx("syft", tmp_path), as_check=True)
    (ctx.workspace / ".syft.yaml").write_text("exclude: ['**']\n", encoding="utf-8")
    plan = syft.RUNNER.prepare(ctx)
    assert plan.env["SYFT_CHECK_FOR_APP_UPDATE"] == "false"
    argv = list(said.command(plan.argv))
    assert argv[1:3] == ["scan", f"dir:{ctx.workspace}"]
    config = Path(argv[argv.index("-c") + 1])
    assert config.read_text(encoding="utf-8") == "" and ctx.workspace not in config.parents
    assert f"spdx-json={ctx.outputs_dir / syft.SPDX}" in argv
    assert f"cyclonedx-json={ctx.outputs_dir / syft.CYCLONEDX}" in argv
    assert argv[argv.index("--source-name") + 1] == "workspace"
    assert plan.chdir == ctx.scratch and ctx.workspace in plan.ro
    assert ctx.outputs_dir in plan.rw and ctx.workspace not in plan.rw
    assert not any(k.startswith(("SYFT_CONFIG", "SYFT_ATTEST")) for k in plan.env)


# The person can name the SBOM's root for a release: their own --source-name wins over Haskap's
# default, and SYFT_SOURCE_NAME reaches the run (before, both were refused).
def test_syft_takes_the_persons_own_source_name(tmp_path):
    ctx = _ctx("syft", tmp_path, task="syft: --source-name my-app --source-version 1.2.3\n")
    argv = list(said.command(syft.RUNNER.prepare(ctx).argv))
    assert argv[argv.index("--source-name") + 1] == "my-app"
    assert "--source-version" in argv and argv.count("--source-name") == 1

    plan = syft.RUNNER.prepare(_ctx("syft", tmp_path, task="syft: SYFT_SOURCE_NAME=from-env\n"))
    assert plan.env.get("SYFT_SOURCE_NAME") == "from-env"
    assert "--source-name" not in plan.argv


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
    import dataclasses

    ctx = dataclasses.replace(_ctx("trivy", tmp_path), as_check=True)
    (ctx.workspace / "trivy.yaml").write_text("severity: [CRITICAL]\n", encoding="utf-8")
    (ctx.workspace / ".trivyignore").write_text("DS-0002\n", encoding="utf-8")
    plan = trivy.RUNNER.prepare(ctx)
    argv = list(said.command(plan.argv))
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


# Its vulnerability scans: the working copy (fs), an SBOM or an image archive from the Library,
# with its databases from GitHub's registry kept in its home; a person's own options and its
# trivy.yaml honoured outside a check.
def test_trivys_vulnerability_scans_use_its_databases_from_its_home(tmp_path, monkeypatch):
    import dataclasses

    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    ctx = _ctx("trivy", tmp_path, point="fs", task="trivy: --severity HIGH,CRITICAL\n")
    argv = list(said.command(trivy.RUNNER.prepare(ctx).argv))
    assert argv[1:3] == ["fs", str(ctx.workspace)]
    assert argv[argv.index("--db-repository") + 1] == trivy.DB
    assert Path(argv[argv.index("--cache-dir") + 1]) == tmp_path / "home" / "cache"
    assert argv[argv.index("--severity") + 1] == "HIGH,CRITICAL"
    assert "--config" not in argv and "--ignorefile" not in argv
    with pytest.raises(ValueError, match="Haskap sets"):
        trivy.RUNNER.prepare(dataclasses.replace(ctx, as_check=True))
    lib = tmp_path / "library"
    lib.mkdir()
    (lib / "bom.cdx.json").write_text("{}", encoding="utf-8")
    ctx = dataclasses.replace(_ctx("trivy", tmp_path, point="sbom"),
                              inputs={"library": lib})
    argv = list(said.command(trivy.RUNNER.prepare(ctx).argv))
    assert argv[1:3] == ["sbom", str(lib / "bom.cdx.json")]
    (lib / "app.tar").write_bytes(b"")
    ctx = dataclasses.replace(_ctx("trivy", tmp_path, point="image"), inputs={"library": lib})
    argv = list(said.command(trivy.RUNNER.prepare(ctx).argv))
    assert argv[1:4] == ["image", "--input", str(lib / "app.tar")]
    assert set(_entry("trivy").manifest.network.hosts) == {
        "ghcr.io", "pkg-containers.githubusercontent.com"}


# ------------------------------------------------------------------ jailed real runs

def _rules(out: Path) -> set[str]:
    data = json.loads((out / scanner.FINDINGS).read_text(encoding="utf-8"))
    return {r["ruleId"] for run in data["runs"] for r in run.get("results") or []}


DOCKERFILE = "FROM ubuntu:latest\nRUN apt-get update && apt-get install -y curl\nCMD [\"sleep\", \"1\"]\n"
POD = ("apiVersion: v1\nkind: Pod\nmetadata:\n  name: bad\nspec:\n  containers:\n"
       "    - name: app\n      image: nginx\n      securityContext:\n        privileged: true\n")


@pytest.mark.skipif(not _ready("trivy"), reason="trivy is not installed here, or no sandbox")
def test_trivy_finds_a_root_dockerfile_and_a_privileged_pod_whatever_the_repository_says(
        tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "Dockerfile").write_text(DOCKERFILE, encoding="utf-8")
    (ws / "k8s").mkdir()
    (ws / "k8s" / "pod.yaml").write_text(POD, encoding="utf-8")
    # The repository's own configuration and ignore files try to hide both.
    (ws / "trivy.yaml").write_text("severity: [LOW]\nscan:\n  skip-dirs: ['**']\n", encoding="utf-8")
    (ws / ".trivyignore").write_text("DS-0002\nAVD-DS-0002\nKSV-0017\nAVD-KSV-0017\n", encoding="utf-8")
    (ws / ".trivyignore.yaml").write_text("misconfigurations:\n  - id: DS-0002\n  - id: KSV-0017\n", encoding="utf-8")
    before = _tree(ws)
    outcome, out, _gate = scan("trivy", ws, tmp_path, as_check=True)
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
    (ws / "main.py").write_text("print('hello')\n", encoding="utf-8")
    outcome, out, _gate = scan("trivy", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert _rules(out) == set() and "(none)" in outcome.detail


@pytest.mark.skipif(not _ready("syft"), reason="syft is not installed here, or no sandbox")
def test_syft_writes_both_sboms_of_the_working_copy_whatever_its_configuration_says(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "requirements.txt").write_text("requests==2.31.0\nurllib3==2.0.7\n", encoding="utf-8")
    (ws / "package-lock.json").write_text(json.dumps({
        "name": "demo", "version": "1.0.0", "lockfileVersion": 3, "requires": True,
        "packages": {"": {"name": "demo", "version": "1.0.0"},
                     "node_modules/left-pad": {"version": "1.3.0", "license": "WTFPL"}}}), encoding="utf-8")
    # The repository's own configuration tries to leave everything out and to update itself.
    (ws / ".syft.yaml").write_text("exclude: ['**']\ncheck-for-app-update: true\n", encoding="utf-8")
    before = _tree(ws)
    outcome, out, _gate = scan("syft", ws, tmp_path, as_check=True)
    assert outcome.status == "completed", outcome
    cdx = json.loads((out / syft.CYCLONEDX).read_text(encoding="utf-8"))
    names = {(c["name"], c.get("version")) for c in cdx["components"] if c["type"] != "file"}
    assert {("requests", "2.31.0"), ("urllib3", "2.0.7"), ("left-pad", "1.3.0")} <= names
    spdx = json.loads((out / syft.SPDX).read_text(encoding="utf-8"))
    assert spdx["spdxVersion"].startswith("SPDX-")
    assert {"requests", "urllib3", "left-pad"} <= {p["name"] for p in spdx["packages"]}
    # The run's own folders are not written into the SBOM.
    assert str(ws) not in (out / syft.SPDX).read_text(encoding="utf-8") + (out / syft.CYCLONEDX).read_text(encoding="utf-8")
    assert "packages" in outcome.detail
    assert _tree(ws) == before


@pytest.mark.skipif(not _ready("syft"), reason="syft is not installed here, or no sandbox")
def test_syft_on_an_empty_working_copy_completes_with_no_packages(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.txt").write_text("nothing declared here\n", encoding="utf-8")
    outcome, out, _gate = scan("syft", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert syft.count_packages(json.loads((out / syft.CYCLONEDX).read_text(encoding="utf-8"))) == 0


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


# Runs pandoc's ``point_id`` over ``ws`` through Haskap's entry runner and broker (every
# program it starts checked at exec by a check that allows each and records it).
# Returns: (the Outcome, its outputs folder, the commands the check was asked about).
def pandoc_run(ws: Path, run_dir: Path, point_id: str, inputs: dict[str, Path] | None = None):
    import tempfile

    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker

    asked: list[str] = []

    class Checker:
        def __init__(self) -> None:
            self.run_dir = run_dir

        async def check(self, action, **kw):
            asked.append(action.command)
            return risk_checker.Decision(True, "fine")

    run_dir.mkdir(parents=True, exist_ok=True)
    # (A short folder: a Unix socket's path is at most 107 bytes.)
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[run_dir, ws.parent]).start()
    try:
        outcome = entry_run.run_entry(
            "pandoc", point_id, proxy_state=proxy.ProxyState({}, generations={}), proxy_port=0,
            provider="", workspace=ws, outputs_dir=run_dir / "out",
            scratch=run_dir / "scratch", inputs=inputs or {}, connection="api_key", model="",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        import shutil

        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, run_dir / "out", asked


def _task(tmp_path: Path, text: str) -> dict[str, Path]:
    f = tmp_path / "task.md"
    f.write_text(text, encoding="utf-8")
    return {"task": f}


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
def test_pandoc_writes_a_word_document_and_leaves_out_what_it_would_fetch(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text(MARKDOWN, encoding="utf-8")
    (ws / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    before = _tree(ws)
    outcome, out, _asked = pandoc_run(ws, tmp_path, point_id="docx")
    # Nothing was fetched, no network answered: pandoc says so, and the document is still made.
    assert outcome.status == "completed", outcome
    assert "warning" in outcome.detail
    docx = out / "document.docx"
    with zipfile.ZipFile(docx) as z:
        body = z.read("word/document.xml").decode()
    assert "Berries" in body and "footnote" in body and "x" in body
    log = json.loads((out / pandoc.LOG).read_text(encoding="utf-8"))
    missed = {m.get("path") for m in log if m.get("type") == "CouldNotFetchResource"}
    assert "https://example.invalid/never-fetched.png" in missed
    assert _tree(ws) == before


# A 1x1 PNG: a picture of the working copy's own.
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000"
                    "000d49444154789c63606060f80f00010401005fe5c34b0000000049454e44ae426082")


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
def test_pandoc_puts_the_documents_own_pictures_in_and_makes_a_pdf_with_typst(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("# Berries\n\n![a dot](dot.png)\n\nHaskap berries.\n", encoding="utf-8")
    (ws / "dot.png").write_bytes(PNG)
    outcome, out, _asked = pandoc_run(ws, tmp_path / "docx", point_id="docx")
    assert outcome.status == "completed", outcome
    with zipfile.ZipFile(out / "document.docx") as z:
        assert any(n.startswith("word/media/") for n in z.namelist())
    (tmp_path / "pdf").mkdir()
    outcome, out, _asked = pandoc_run(ws, tmp_path / "pdf", point_id="convert",
                                      inputs=_task(tmp_path / "pdf", "file: README.md\nto: pdf\n"
                                                   "pandoc: --pdf-engine=typst\n"))
    assert outcome.status == "completed", outcome.detail
    assert (out / "converted" / "README.pdf").read_bytes()[:5] == b"%PDF-"
    text = _pdf_text(out / "converted" / "README.pdf")
    assert not text or "Haskap berries" in text, text


# A paper of math, a table, a citation and struck text: what pandoc's default LaTeX template
# loads packages for.
PAPER = r"""---
title: Haskap Yields
author: A. Berry
bibliography: refs.bib
---

# Introduction

Haskap berries are tart [@smith2020]. Inline math $E = mc^2$, and display:

$$\int_0^1 x^2\,dx = \frac{1}{3}$$

| Cultivar | Yield |
|----------|------:|
| Aurora   | 4.5   |
| Borealis | 3.2   |

~~Struck~~ and `code`, and <https://example.org/a/very/long/path>.

# References
"""
BIB = """@article{smith2020,
  author = {Smith, Jane},
  title = {On Haskap Cultivation},
  journal = {Journal of Berries},
  year = {2020},
  volume = {12},
  pages = {1--10}
}
"""


# Returns: The text of the PDF at ``path`` (pdftotext, Poppler's), or "" where it is not here.
def _pdf_text(path: Path) -> str:
    import shutil
    import subprocess

    if not shutil.which("pdftotext"):
        return ""
    return subprocess.run(["pdftotext", str(path), "-"], capture_output=True, text=True,
                          check=True).stdout


# Returns: The programs a jailed run in ``run_dir`` started, each checked at exec first (its
#   execve-audit.jsonl), as paths with "/" between their folders on every platform: each one's
#   path as it was started (on Linux the file execve was given) and, where that is another, its
#   program file (on Windows the path is its command line's first word, the bare name pandoc
#   gives, "typst", and the program file the one Windows found for it on its PATH).
def _started(run_dir: Path) -> list[str]:
    rows = [json.loads(line) for line in
            (run_dir / "execve-audit.jsonl").read_text(encoding="utf-8").splitlines()]
    return [p.replace("\\", "/") for r in rows
            for p in dict.fromkeys((r["path"], r.get("program") or "")) if p]


# Returns: Each file under ``folder`` (by its path inside it) with its size and modification
#   time; {} when there is no such folder.
def _files(folder: Path) -> dict[str, tuple[int, int]]:
    return {p.relative_to(folder).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in folder.rglob("*") if p.is_file()}


# Returns: The fonts the PDF at ``path`` embeds (pdffonts, Poppler's), or "" where it is not here.
def _pdf_fonts(path: Path) -> str:
    import shutil
    import subprocess

    if not shutil.which("pdffonts"):
        return ""
    return subprocess.run(["pdffonts", str(path)], capture_output=True, text=True,
                          check=True).stdout


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
@pytest.mark.parametrize("engine", [None, "pdflatex", "xelatex", "lualatex", "latexmk"])
def test_pandoc_makes_a_pdf_with_each_of_its_latex_engines(tmp_path, engine):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "paper.md").write_text(PAPER, encoding="utf-8")
    (ws / "refs.bib").write_text(BIB, encoding="utf-8")
    task = "file: paper.md\nto: pdf\npandoc: --citeproc" + (
        f" --pdf-engine={engine}" if engine else "") + "\n"
    outcome, out, _asked = pandoc_run(ws, tmp_path, point_id="convert",
                                      inputs=_task(tmp_path, task))
    assert outcome.status == "completed", outcome.detail
    pdf = out / "converted" / "paper.pdf"
    assert pdf.read_bytes()[:5] == b"%PDF-" and pdf.stat().st_size > 10_000
    # The pinned TinyTeX's engine made it (pandoc's default: pdflatex), checked at exec.
    started = _started(tmp_path)
    assert any(re.search(rf"/tex/bin/[^/]+/{engine or 'pdflatex'}(\.exe)?$", p)
               for p in started), started
    text = _pdf_text(pdf)
    if text:
        for words in ("Haskap Yields", "A. Berry", "(Smith 2020)", "Aurora", "Borealis", "4.5",
                      "On Haskap Cultivation", "Journal of Berries", "Struck"):
            assert words in text, (words, text)
    # Latin Modern: Type 1 with pdflatex, its OpenType build with xelatex and lualatex.
    fonts = _pdf_fonts(pdf)
    if fonts:
        assert "LMRoman" in fonts and ("LatinModernMath" in fonts or "CMMI" in fonts
                                       or "LMMathItalic" in fonts), fonts


# A short document of a heading, emphasis, a list and inline math, for every PDF engine.
SMALL = """---
title: Haskap Notes
---

# Picking

Haskap berries ripen *early*: pick them when $x > 2$ weeks after they turn blue.

- Aurora
- Borealis
"""


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
@pytest.mark.parametrize("engine", ["pdflatex", "xelatex", "lualatex", "typst"])
def test_each_pdf_engine_makes_a_pdf_and_writes_nothing_into_its_installation(tmp_path, engine):
    e = _entry("pandoc")
    inst = install.installed(e)
    # What TeX would write if its own configuration were used (TinyTeX's texmf.cnf names its
    # installation for TEXMFVAR and TEXMFCONFIG) and the added packages' tree.
    watched = [inst / "tex" / "texmf-var", inst / "tex" / "texmf-config", inst / "texmf-extra"]
    before = [_files(f) for f in watched]
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.md").write_text(SMALL, encoding="utf-8")
    outcome, out, _asked = pandoc_run(ws, tmp_path, point_id="convert", inputs=_task(
        tmp_path, f"file: notes.md\nto: pdf\npandoc: --pdf-engine={engine}\n"))
    assert outcome.status == "completed", outcome.detail
    pdf = out / "converted" / "notes.pdf"
    assert pdf.read_bytes()[:5] == b"%PDF-" and pdf.stat().st_size > 1_000
    text = _pdf_text(pdf)
    assert not text or ("Haskap Notes" in text and "Borealis" in text), text
    # The pinned engine made it, started from its installation and checked at exec.
    folder = "typst" if engine == "typst" else "tex/bin/[^/]+"
    assert any(re.search(rf"/{folder}/{engine}(\.exe)?$", p) for p in _started(tmp_path)), \
        _started(tmp_path)
    # Nothing was written into its installation: what TeX makes as it runs went to its home.
    assert [_files(f) for f in watched] == before


# What a document asks the template for beyond TinyTeX's own packages: its lang (babel's
# German, and selnolig with lualatex), \cancel, struck text (lua-ul and luacolor with lualatex),
# and, where rsvg-convert is pinned (Linux), an SVG picture (made a PDF by it first).
GERMAN = r"""---
title: Haskap-Ernte
lang: de-DE
---

# Einleitung

Größere Beeren: $\cancel{x} + y$, ~~gestrichen~~.

![Punkt](dot.svg)
"""
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
       '<circle cx="10" cy="10" r="8" fill="red"/></svg>')


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
@pytest.mark.parametrize("engine", ["pdflatex", "lualatex"])
def test_pandoc_latex_pdf_has_the_template_packages_tinytex_lacks(tmp_path, engine):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "bericht.md").write_text(GERMAN if HAS_RSVG else GERMAN.replace("![Punkt](dot.svg)",
                                                                          ""), encoding="utf-8")
    (ws / "dot.svg").write_text(SVG, encoding="utf-8")
    outcome, out, _asked = pandoc_run(ws, tmp_path, point_id="convert", inputs=_task(
        tmp_path, f"file: bericht.md\nto: pdf\npandoc: --pdf-engine={engine}\n"))
    assert outcome.status == "completed", outcome.detail
    pdf = out / "converted" / "bericht.pdf"
    assert pdf.read_bytes()[:5] == b"%PDF-"
    text = _pdf_text(pdf)
    assert not text or ("Haskap-Ernte" in text and "Größere Beeren" in text), text
    log = json.loads((out / pandoc.LOG).read_text(encoding="utf-8"))
    assert not [m for m in log if m.get("type") == "CouldNotConvertImage"], log
    if HAS_RSVG:
        assert any(p.endswith("/rsvg/usr/bin/rsvg-convert") for p in _started(tmp_path))


@pytest.mark.skipif(not _ready("pandoc"), reason="pandoc is not installed here, or no sandbox")
def test_pandoc_html_is_one_self_contained_page(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text(MARKDOWN, encoding="utf-8")
    outcome, out, _asked = pandoc_run(ws, tmp_path, point_id="html")
    assert outcome.status == "completed", outcome
    page = (out / "document.html").read_text(encoding="utf-8")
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
    (ws / "README.md").write_text("# Not this one\n", encoding="utf-8")
    (ws / "docs" / "guide.md").write_text("# Guide\n\nHow to pick haskap.\n", encoding="utf-8")
    outcome, out, _asked = pandoc_run(ws, tmp_path, point_id="epub",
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
        (ws / "README.md").write_text(EVIL_META + "# Berries\n\nPlain text.\n", encoding="utf-8")
        (ws / "evil.lua").write_text(EVIL_LUA, encoding="utf-8")
        (ws / "secret.html").write_text("<p>SECRET-HEADER</p>\n", encoding="utf-8")
        outcome, out, _asked = pandoc_run(ws, run, point_id=point)
        assert outcome.status == "completed", outcome
        raw = (out / name).read_bytes()
        if name.endswith(".docx"):
            with zipfile.ZipFile(out / name) as z:
                raw = z.read("word/document.xml")
        assert b"PWNED" not in raw and b"SECRET-HEADER" not in raw and b"Berries" in raw


# The person's Library files are scanned too, each in a run of its own (one target a run):
# Trivy's findings in one SARIF log, Syft's Library SBOMs beside the working copy's.
@pytest.mark.skipif(not _ready("trivy"), reason="trivy is not installed here, or no sandbox")
def test_trivy_checks_the_library_files_too_in_one_log(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "main.py").write_text("print('hello')\n", encoding="utf-8")
    library = tmp_path / "library"
    library.mkdir()
    (library / "Dockerfile").write_text(DOCKERFILE, encoding="utf-8")
    outcome, out, _gate = scan("trivy", ws, tmp_path, inputs={"library": library},
                               as_check=True)
    assert outcome.status == "completed", outcome
    log = json.loads((out / scanner.FINDINGS).read_text(encoding="utf-8"))
    assert len(log["runs"]) == 2 and "DS-0002" in _rules(out)


@pytest.mark.skipif(not _ready("syft"), reason="syft is not installed here, or no sandbox")
def test_syft_lists_the_library_files_packages_in_sboms_of_their_own(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "requirements.txt").write_text("requests==2.31.0\n", encoding="utf-8")
    library = tmp_path / "library"
    library.mkdir()
    (library / "requirements.txt").write_text("flask==3.0.0\n", encoding="utf-8")
    outcome, out, _gate = scan("syft", ws, tmp_path, inputs={"library": library})
    assert outcome.status == "completed", outcome
    mine = json.loads((out / syft.CYCLONEDX).read_text(encoding="utf-8"))
    theirs = json.loads((out / "sbom-library.cdx.json").read_text(encoding="utf-8"))
    assert "requests" in {c["name"] for c in mine["components"]}
    assert "flask" in {c["name"] for c in theirs["components"]}
    assert "flask" not in {c["name"] for c in mine["components"]}
    assert json.loads((out / "sbom-library.spdx.json").read_text(encoding="utf-8"))["spdxVersion"]
    assert "in your Library files" in outcome.detail


# In a person's own run: its other formats, and its own configuration and options.
def test_syft_writes_the_formats_the_task_asks_for(tmp_path):
    ctx = _ctx("syft", tmp_path, task="formats: syft-json, table, spdx-json@2.2\n"
                                       "syft: --select-catalogers +python\n")
    argv = list(said.command(syft.RUNNER.prepare(ctx).argv))
    assert f"syft-json={ctx.outputs_dir / 'formats' / 'sbom.syft.json'}" in argv
    assert f"table={ctx.outputs_dir / 'formats' / 'sbom.table.txt'}" in argv
    assert f"spdx-json@2.2={ctx.outputs_dir / 'formats' / 'sbom-2.2.spdx.json'}" in argv
    assert "-c" not in argv and argv[argv.index("--select-catalogers") + 1] == "+python"
    (tmp_path / "task.md").write_text("formats: pdf\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no format"):
        syft.RUNNER.prepare(ctx)


# Its image entry point pulls the image a task's image: line names from its registry (syft's
# registry: source, which reads no daemon and no local path), on the person's login for that
# registry alone.
def test_syft_pulls_the_image_the_task_names_on_the_persons_login_for_it(tmp_path,
                                                                         monkeypatch):
    from harness.entries import accounts

    saved = {"SYFT_REGISTRY_AUTH_AUTHORITY": "docker.io", "SYFT_REGISTRY_AUTH_USERNAME": "me",
             "SYFT_REGISTRY_AUTH_PASSWORD": "s3cret"}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    ctx = _ctx("syft", tmp_path, point="image", task="image: alpine:3.19\n"
                                                    "syft: --platform linux/arm64\n")
    plan = syft.RUNNER.prepare(ctx)
    argv = list(said.command(plan.argv))
    assert argv[1:3] == ["scan", "registry:alpine:3.19"]
    assert argv[argv.index("--platform") + 1] == "linux/arm64"
    assert plan.env["SYFT_REGISTRY_AUTH_PASSWORD"] == "s3cret"
    (tmp_path / "task.md").write_text("image: ghcr.io/me/app:1\n", encoding="utf-8")
    assert not any(k.startswith("SYFT_REGISTRY_AUTH") for k in syft.RUNNER.prepare(ctx).env)
    # A source of syft's other kinds is not an image's name: it is never read from the jail.
    (tmp_path / "task.md").write_text("image: dir:/etc\n", encoding="utf-8")
    assert list(said.command(syft.RUNNER.prepare(ctx).argv))[2] == "registry:dir:/etc"
    assert _entry("syft").manifest.network.web == "public"
    # (And its key's password, for its attest: tests/entries/test_syft_attest.py.)
    assert _entry("syft").manifest.accounts[:2] == ("container-registry", "cosign-key")


# Returns: Whether every host in ``hosts`` is one the suite may reach (HASKAP_NETWORK_ALLOW).
def _allowed(*hosts: str) -> bool:
    import os

    return set(hosts) <= {h.strip() for h in os.environ.get("HASKAP_NETWORK_ALLOW",
                                                            "").split(",")}


@pytest.mark.skipif(not _ready("syft") or not _allowed("ghcr.io",
                                                       "pkg-containers.githubusercontent.com"),
                    reason="syft, bubblewrap or ghcr.io (HASKAP_NETWORK_ALLOW) is missing")
def test_syft_live_lists_an_image_it_pulls_from_its_registry(tmp_path, monkeypatch):
    from harness.entries import accounts, way_out

    # Its way out reads the public web (the suite's is local-only otherwise; the socket guard
    # still lets this process reach only HASKAP_NETWORK_ALLOW's hosts).
    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "task.md").write_text("image: ghcr.io/aquasecurity/trivy-test-images:alpine-310\n", encoding="utf-8")
    hosts = _entry("syft").manifest.network.hosts
    outcome, out, gate = scan("syft", ws, tmp_path, point_id="image",
                              inputs={"task": tmp_path / "task.md"},
                              make_gate=lambda ptmp: way_out.HostsGate(
                                  hosts, parent=ptmp, web=True, web_limit=100, local=False))
    assert outcome.status == "completed", outcome
    cdx = json.loads((out / syft.CYCLONEDX).read_text(encoding="utf-8"))
    assert {"musl", "busybox"} <= {c["name"] for c in cdx["components"]}
    assert "ghcr.io:443" in gate.reached()


# On a Mac and on Windows, pandoc's LaTeX is TinyTeX's own build: hyphenation patterns for
# English and French only and no Type 1 fonts for Cyrillic and Greek (Haskap configures those
# on Linux only). A PDF it makes of other text says so, in the outcome; nothing else does.
def test_a_mac_or_windows_pdf_of_other_languages_says_what_its_tex_lacks(tmp_path, monkeypatch):
    from types import SimpleNamespace

    note = pandoc.tex_note
    ru = "---\nlang: ru-RU\n---\n\nПривет\n"
    assert pandoc.document_langs(["-V", "lang=de", "--metadata=lang:x"], [ru]) == {"de", "ru"}
    words = note("darwin-arm64", None, [], [ru])
    assert "only for English and French" in words and "ru text is not hyphenated" in words
    assert "Type 1 fonts for Cyrillic and Greek" in words and "Typst" in words
    # German with no Cyrillic: patterns only; Greek text with no lang: fonts only.
    assert "Type 1" not in note("darwin-x64", "xelatex", ["-V", "lang=de"], ["x"])
    only = note("darwin-x64", None, [], ["Γειά σου"])
    assert "Type 1" in only and "hyphenat" not in only
    # Windows says the same of itself.
    on_windows = note("windows-x64", "lualatex", [], [ru])
    assert on_windows.startswith("on Windows the LaTeX PDF is made with TinyTeX's own build")
    assert "ru text is not hyphenated" in on_windows and "Type 1" in on_windows
    # English and French, a Typst PDF (typst.exe on Windows), and Linux: nothing to say.
    assert note("darwin-arm64", None, ["-V", "lang=fr-CA"], ["x"]) == ""
    assert note("darwin-arm64", "/x/typst", [], [ru]) == ""
    assert note("windows-x64", "typst.exe", [], [ru]) == ""
    assert note("linux-x64", None, [], [ru]) == "" and note("linux-arm64", None, [], [ru]) == ""
    # Through the runner's outcome.
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.md").write_text(ru, encoding="utf-8")
    ctx = _ctx("pandoc", tmp_path, point="convert", task="to: pdf\n", workspace=ws)
    out = tmp_path / "out"
    out.mkdir()
    document = SimpleNamespace(path=out / "converted" / "a.pdf")
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    done = pandoc.RUNNER.interpret(ctx, 0, (document,), ())
    assert done.status == "completed" and "Note: on a Mac the LaTeX PDF" in done.detail
    monkeypatch.setattr(install, "platform_key", lambda: "windows-x64")
    assert "Note: on Windows the LaTeX PDF" in pandoc.RUNNER.interpret(
        ctx, 0, (document,), ()).detail
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    assert "Note" not in pandoc.RUNNER.interpret(ctx, 0, (document,), ()).detail
    docx = SimpleNamespace(path=out / "a.docx")
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    assert "Note" not in pandoc.RUNNER.interpret(ctx, 0, (docx,), ()).detail
