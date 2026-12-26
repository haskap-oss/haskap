# tests/entries/test_seen_own_b.py
# Purpose: How the steps of the tools and scanners among the entries are seen while they run
#   (auto-editor to zaproxy, OWN_B): each says it of every step it has; the lines their jails and
#   shims print, and the projects' own as their sources format them, move the live graph through
#   every step a normal run goes through, in order; adapters/_shared/said.py prints its lines
#   around a program and changes nothing of it; the plugin of OCRmyPDF and the phases of mutmut say
#   what they are at and leave the project's own calls as they are.
# Used by: pytest (scripts/run_tests.py collects it). Offline: lines only, no jail.

from __future__ import annotations

import importlib
import importlib.util
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest

from adapters._shared import said
from harness.entries import registry, signals
from harness.paths import harness_root

OWN_B = ("auto-editor", "axe-core", "bandit", "d2", "docling", "duckdb", "gitleaks", "graphviz",
         "guarddog", "kokoro-onnx", "lighthouse-ci", "lychee", "markdownlint-cli2", "mermaid-cli",
         "motherduck", "mutmut", "ocrmypdf", "opengrep", "opengrep-rules", "osv-scanner", "pandoc",
         "ruff", "shellcheck", "syft", "trivy", "typos", "vale", "zaproxy")
H = said.SAYS


# Returns: A line as its jail prints it.
def _h(*lines: str) -> list[str]:
    return [H + ln for ln in lines]


# Returns: The step map of ``entry``'s entry point ``point`` after the lines ``lines`` it printed,
#   then the files ``files`` it wrote (a dict in ``lines`` is a live event of its own).
def _after(entry: str, point: str, lines=(), files=()) -> tuple[signals.StepMap, list[str]]:
    m = registry.load_one(entry).manifest
    rules = m.signals.for_point(point)
    steps, order = signals.StepMap(m.graph.flow(point), rules), []
    events = [ln if isinstance(ln, dict) else {"kind": "tool", "log": True, "text": ln}
              for ln in lines] + [{"kind": "file", "path": f} for f in files]
    for ev in events:
        hit = next((r.step for r in rules if signals.matches(r, ev)), "")
        if not hit:
            continue
        steps.take(ev)
        if not order or order[-1] != hit:
            order.append(hit)
    steps.end("completed")
    return steps, order


@pytest.mark.parametrize("entry", OWN_B)
def test_every_step_says_how_it_is_seen(entry):
    m = registry.load_one(entry).manifest
    assert signals.gaps(m) == {} and signals.problems(m) == []
    steps = {s for p in m.entry_points for s in m.graph.flow(p.id).step_ids()}
    assert {b.after for b in (m.injection.between if m.injection else ())} <= steps


# The lines of the programs that say nothing of their own steps, as their runners name them.
def _told(module: str, *names: str) -> list[str]:
    mod = importlib.import_module(f"adapters.{module}_adapter.runner")
    out: list[str] = []
    for n in names:
        got = getattr(mod, n)
        out += [got] if isinstance(got, str) else got
    return _h(*out)


SARIF = "outputs/findings.sarif.json"
# Each: entry, entry point, its lines in the order they are printed, the files it writes, the steps
# they show in order.
RUNS = [
    ("ruff", "check", _told("ruff", "FINDS", "CHECKED"), (),
     ["files", "parse", "rules", "findings"]),
    ("ruff", "fix", _told("ruff", "FINDS", "CHECKED"), ("workspace/pkg/a.py",),
     ["files", "parse", "rules", "findings", "fixes"]),
    ("ruff", "format", _h("ruff finds your Python files", "ruff formatted the files"), (),
     ["files", "format"]),
    ("ruff", "graph", _h("ruff finds your Python files", "ruff followed their imports",
                         "ruff wrote the map of imports"), (), ["files", "imports", "map"]),
    ("shellcheck", "check", _told("shellcheck", "FINDS", "CHECKED"), (),
     ["scripts", "parse", "checks", "findings"]),
    ("typos", "check", _told("typos", "FINDS", "CHECKED"), (),
     ["files", "words", "dictionary", "findings"]),
    ("typos", "fix", _told("typos", "FINDS", "CHECKED"), ("outputs/reports/typos.diff",),
     ["files", "words", "dictionary", "fixes"]),
    ("bandit", "scan", _told("bandit", "FINDS", "CHECKED"), (),
     ["files", "ast", "plugins", "findings"]),
    ("bandit", "baseline", _h("copying your last commit and its parent",
                              "Bandit scans the parent, then your last commit",
                              "the new findings are kept"), (), ["commits", "scans", "findings"]),
    ("gitleaks", "scan", _h("gitleaks reads your files") + _told("gitleaks", "CHECKED"), (),
     ["walk", "keywords", "rules", "findings"]),
    ("gitleaks", "history", _h("gitleaks reads your git history") + _told("gitleaks", "CHECKED"),
     (), ["walk", "keywords", "rules", "findings"]),
    # opengrep's own size of the scan (scan_report.py), between its jail's lines.
    ("opengrep", "scan", [*_told("opengrep", "FINDS"),
                          "  Scanning 12 files tracked by git with 13 Code rules:",
                          "  Scanning 5 files.", *_told("opengrep", "CHECKED")[1:]], (),
     ["targets", "parse", "rules", "findings"]),
    ("opengrep-rules", "scan", _told("opengrep", "FINDS", "CHECKED"), (),
     ["targets", "parse", "rules", "findings"]),
    ("opengrep", "test", _h("opengrep runs the rules on their tests",
                            "opengrep compared the matches with what the tests expect"), (),
     ["tests", "compare"]),
    # Its own progress lines (markdownlint-cli2.mjs).
    ("markdownlint-cli2", "lint", ["markdownlint-cli2 v0.24.1 (markdownlint v0.41.1)",
                                   "Finding: **/*.{md,markdown} #node_modules",
                                   "Linting: 3 files", "Summary: 2 issues in 1 file"], (),
     ["files", "rules", "findings"]),
    ("markdownlint-cli2", "fix", ["Finding: **/*.md", "Linting: 1 file"], ("workspace/a.md",),
     ["files", "rules", "fixes"]),
    ("vale", "lint", _h("Vale syncs the packages your configuration names")
     + _told("vale", "READS", "CHECKED"), (), ["packages", "files", "styles", "findings"]),
    ("syft", "sbom", _h("Syft reads your files") + _told("syft", "CATALOGED"), (),
     ["source", "catalogers", "spdx", "cyclonedx"]),
    ("syft", "attest", _h("Syft lists the image's packages"),
     ("outputs/attest/sbom.syft.json", "outputs/attest/cosign.log"), ["source", "ask", "attach"]),
    ("lychee", "check-web", _h("lychee finds the links to check",
                               "lychee checked the links to files", "lychee checked the web links",
                               "lychee wrote its findings"), (),
     ["links", "local", "web", "findings"]),
    ("trivy", "scan", _h("Trivy finds your configuration files", "Trivy ran its checks on them",
                         "Trivy wrote its findings"), (), ["detect", "checks", "findings"]),
    # Trivy's own lines (pkg/db, pkg/commands/artifact/run.go, pkg/scan/langpkg).
    ("trivy", "fs", ["2026-12-26T10:00:00Z\tINFO\t[vulndb] Need to update DB",
                     "2026-12-26T10:00:00Z\tINFO\t[vulndb] Downloading vulnerability DB...",
                     "2026-12-26T10:00:09Z\tINFO\t[vuln] Vulnerability scanning is enabled",
                     "2026-12-26T10:00:09Z\tINFO\t[secret] Secret scanning is enabled",
                     "2026-12-26T10:00:10Z\tINFO\tNumber of language-specific files\tnum=2",
                     "2026-12-26T10:00:10Z\tINFO\t[npm] Detecting vulnerabilities...",
                     H + "Trivy wrote its findings"], (), ["db", "read", "match", "findings"]),
    # OSV-Scanner's own lines (stats.go, rust.go) and the go it starts (go.go).
    ("osv-scanner", "scan", [*_told("osv_scanner", "FINDS"), "Scanning dir /ws",
                             "Scanned /ws/requirements.txt file and found 2 packages",
                             {"kind": "tool", "tool": "go", "command": "go version"},
                             *_told("osv_scanner", "CHECKED")], (),
     ["find", "deps", "calls", "osv", "findings"]),
    ("duckdb", "query", _h("your SQL is ready", "DuckDB runs your SQL",
                           "DuckDB wrote the last statement's rows"), (), ["sql", "duckdb", "csv"]),
    ("motherduck", "query", _h("your SQL is ready", "DuckDB runs your SQL", "MotherDuck ran its part",
                               "DuckDB wrote the last statement's rows"), (),
     ["sql", "duckdb", "motherduck", "csv"]),
    ("pandoc", "html", _h("pandoc reads your document", "pandoc wrote the new document",
                          "pandoc put its styles inside the page",
                          "pandoc kept what it warned about"), (),
     ["reader", "writer", "resources", "warnings"]),
    ("axe-core", "check", _h("pages to check: 1", "opening index.html",
                             "running axe's rules on index.html"), (SARIF,),
     ["list", "chrome", "rules", "findings"]),
    ("d2", "render", _h("D2 sources to draw: 1", "D2 compiles a.d2", "D2 laid out a.d2",
                        "D2 drew a.d2 as svg", "D2 drew a.d2 as png"), (),
     ["sources", "compile", "layout", "svg", "png"]),
    ("d2", "validate", _h("D2 sources to check: 2", "D2 compiles each one"),
     ("outputs/validate.json",), ["sources", "compile", "record"]),
    ("graphviz", "render", _h("DOT sources to draw: 1", "dot lays out a.dot", "dot drew a.dot as svg",
                              "dot drew a.dot as png", "dot drew a.dot as pdf"), (),
     ["sources", "layout", "svg", "png", "pdf"]),
    ("mermaid-cli", "render", _h("Mermaid sources to draw: 1", "mmdc draws a.mmd",
                                 "mmdc saved a.mmd as svg", "mmdc saved a.mmd as png",
                                 "mmdc saved the diagrams of a.md as pdf"), (),
     ["sources", "render", "svg", "png", "pdf"]),
    ("kokoro-onnx", "speak", _h("a script, a voice for each character",
                                "turning line 1 of 2 into phonemes", "speaking line 1 of 2"),
     ("outputs/speech.wav",), ["script", "phonemes", "speak", "wav"]),
    ("guarddog", "scan", _h("dependency files: 1, packages on disk: 1",
                            "downloading the dependencies requirements.txt names",
                            "checking the dependencies' metadata",
                            "checking the dependencies' source",
                            "checking the packages on disk"), (SARIF,),
     ["targets", "download", "metadata", "source", "localscan", "findings"]),
    ("docling", "convert", _h("fetching https://example.org/a.pdf", "reading the pages",
                              "finding each page's regions", "reading text with OCR",
                              "working out the tables", "putting the document together",
                              "enriching the document", "saving a.pdf",
                              "splitting a.pdf into chunks"), (),
     ["web", "pages", "layoutmodel", "ocr", "tableformer", "assembler", "enrich", "export",
      "chunk"]),
    ("docling", "vlm", [*_h("reading the pages"), {"kind": "model"}, *_h("saving a.pdf")], (),
     ["pages", "reader", "export"]),
    # Lighthouse CI's own lines (collect.js, fallback-server.js).
    ("lighthouse-ci", "check", ["Started a web server on port 38111...",
                                "Running Lighthouse 1 time(s) on http://localhost:38111/index.html",
                                "Run #1...done.", *_h("comparing the audits with its assertions")],
     (SARIF,), ["serve", "lighthouse", "assertions", "findings"]),
    ("lighthouse-ci", "server", ["Haskap: its server is open", *_h("addresses to check: 1"),
                                 "Running Lighthouse 1 time(s) on http://localhost/",
                                 *_h("comparing the audits with its assertions",
                                     "uploading the build to its server")], (),
     ["open", "pages", "lighthouse", "assertions", "upload"]),
    ("mutmut", "score", [*_h("Generating mutants"), "\r⠋ Generating mutants",
                         "    done in 91ms (3 files mutated, 0 ignored, 0 unmodified)",
                         *_h("Filtering mutations with type checker", "Running stats",
                             "Running clean tests", "Running forced fail test"),
                         "    done", "Running mutation testing",
                         *_h("working out the score")], (),
     ["mutate", "typecheck", "stats", "clean", "forced", "mutants", "score"]),
    ("ocrmypdf", "ocr", _h("reading the PDF", "page 1 is the right way up", "page 1 is straightened",
                           "reading the words of page 1", "laying the words on page 1",
                           "finishing the file", "checking the new PDF"), (),
     ["info", "rotate", "deskew", "tesseract", "layer", "post", "valid"]),
    ("auto-editor", "cut-silence", _h("auto-editor measures the loudness",
                                      "auto-editor kept a margin around each part that stays",
                                      "auto-editor cut the quiet parts",
                                      "auto-editor wrote the edited file"), (),
     ["loudness", "tidy", "cut", "render"]),
    ("zaproxy", "daemon", ["ZAP's API opens at http://localhost:8080/ in the run's preview"], (),
     ["open"]),
]


@pytest.mark.parametrize(("entry", "point", "lines", "files", "order"), RUNS,
                         ids=[f"{r[0]}-{r[1]}" for r in RUNS])
def test_its_lines_and_files_move_its_graph(entry, point, lines, files, order):
    steps, seen = _after(entry, point, lines, files)
    assert seen == order
    assert {s for s, how in steps.states.items() if how == "completed"} >= set(order)
    # Every step no condition stands before is one of them.
    flow = registry.load_one(entry).manifest.graph.flow(point)
    always = {s.id for row in flow.rows for s in row.steps if not s.when}
    if not (entry == "ruff" and point == "fix"):
        assert always - {"local", "loudness", "plain"} <= set(order) | {
            s for s in always if s in ("svg", "png", "pdf")}


# ZAP's scans say what they went through once they ended with their report.
@pytest.mark.parametrize("mode", ["scan", "full", "api", "automation"])
def test_each_zap_scan_says_every_step_of_its_graph(mode, capsys):
    path = harness_root() / "adapters/zaproxy_adapter/shim/zaproxy_shim/__main__.py"
    spec = importlib.util.spec_from_file_location("zap_shim_said", path)
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    shim._say("ZAP starts, to scan your app")
    shim._say_went(mode)
    _steps, seen = _after("zaproxy", mode, capsys.readouterr().out.splitlines())
    assert seen == list(registry.load_one("zaproxy").manifest.graph.flow(mode).step_ids())


# What auto-editor measures is what its edit: setting names, and a timeline is only rendered.
def test_auto_editor_says_what_its_edit_measures(tmp_path):
    from adapters.auto_editor_adapter.runner import steps_said

    video = tmp_path / "a.mp4"
    assert steps_said(video, [], [])[0] == ["auto-editor measures the loudness"]
    assert steps_said(video, [("--edit", "motion:threshold=0.02")], [])[0] == [
        "auto-editor measures the motion"]
    assert steps_said(video, [], ["--edit", "(or audio:0.03 motion:0.06)"])[0] == [
        "auto-editor measures the loudness", "auto-editor measures the motion"]
    assert steps_said(video, [], ["--edit=none"])[0] == []
    assert steps_said(tmp_path / "a.v3", [], []) == ([], ["auto-editor wrote the edited file"])


# Its lines before it starts, and those after only when it ended with a status that did its work;
# its own output, arguments and status as they were.
@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX form")
@pytest.mark.parametrize(("status", "after"), [(0, True), (1, True), (2, False)])
def test_a_quiet_program_is_said_around(status, after):
    argv = said.say(["/bin/sh", "-c", f'echo "$1"; exit {status}', "sh", "$HOME * 'x'"],
                    ["it begins"], ["it read", "it wrote"], {0, 1})
    got = subprocess.run(argv, capture_output=True, text=True, check=False)
    assert got.returncode == status and got.stderr == ""
    assert got.stdout.splitlines() == [H + "it begins", "$HOME * 'x'",
                                       *([H + "it read", H + "it wrote"] if after else [])]


# With only lines before, the program takes the shell's place, so what stops one stops the other.
@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX form")
def test_a_program_with_no_line_after_is_started_in_its_place():
    got = subprocess.run(said.say(["/bin/sh", "-c", "echo $PPID"], ["it opens"]),
                         capture_output=True, text=True, check=False)
    import os

    assert got.stdout.splitlines() == [H + "it opens", str(os.getpid())]


# OCRmyPDF as its plugin needs it: the hook marker and the two classes with no hook.
def _ocrmypdf(monkeypatch) -> tuple[type, type]:
    class OcrGrafter:
        def graft_page(self, *, pageno):
            return f"grafted {pageno}"

        def finalize(self):
            return "graft_layers.pdf"

    class PikepdfProgress:
        def __init__(self, progressbar_class, enable=True, *, desc):
            self.desc = desc

    for name, held in (("ocrmypdf", {"hookimpl": lambda f: f}),
                       ("ocrmypdf._graft", {"OcrGrafter": OcrGrafter}),
                       ("ocrmypdf._metadata", {"PikepdfProgress": PikepdfProgress})):
        mod = ModuleType(name)
        vars(mod).update(held)
        monkeypatch.setitem(sys.modules, name, mod)
    return OcrGrafter, PikepdfProgress


# Its plugin's hooks give nothing back (OCRmyPDF goes on with its own) and its classes give what
# they gave; loaded twice in a process, a line is still said once.
def test_the_ocrmypdf_plugin_only_says_what_it_is_at(monkeypatch, capsys):
    grafter, progress = _ocrmypdf(monkeypatch)
    path = harness_root() / "adapters/ocrmypdf_adapter/shim/haskap_ocr_says.py"
    for _again in range(2):
        spec = importlib.util.spec_from_file_location("haskap_ocr_says", path)
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
    page = SimpleNamespace(pageno=0, options=SimpleNamespace(deskew=True, rotate_pages=True))
    assert plugin.check_options(options=None) is None
    assert plugin.filter_ocr_image(page=page, image=None) is None
    assert grafter().graft_page(pageno=0) == "grafted 0"
    assert grafter().finalize() == "graft_layers.pdf"
    assert progress(None, desc="Linearizing").desc == "Linearizing"
    assert progress(None, True, desc="Checking output").desc == "Checking output"
    lines = capsys.readouterr().err.splitlines()
    _steps, seen = _after("ocrmypdf", "ocr", lines)
    assert seen == ["info", "rotate", "deskew", "tesseract", "layer", "post", "valid"]
    assert len(lines) == 7


# A phase of mutmut's run is said as it starts, on a line of its own, and starts as it did.
def test_mutmuts_phases_are_said_as_they_start(monkeypatch, capsys):
    started = []

    class CatchOutput:
        def __init__(self, title):
            self.spinner_title = title

        def start(self):
            started.append(self.spinner_title)

    own, package = ModuleType("mutmut.__main__"), ModuleType("mutmut")
    own.CatchOutput = CatchOutput
    package.__main__ = own
    monkeypatch.setitem(sys.modules, "mutmut", package)
    monkeypatch.setitem(sys.modules, "mutmut.__main__", own)
    path = harness_root() / "adapters/mutmut_adapter/shim/haskap_mutmut.py"
    spec = importlib.util.spec_from_file_location("haskap_mutmut_said", path)
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    monkeypatch.setattr(sys, "__stdout__", sys.stdout)
    shim._say_phases()
    shim._say_phases()
    CatchOutput("Running clean tests\n").start()
    CatchOutput("").start()
    assert started == ["Running clean tests\n", ""]
    assert capsys.readouterr().out == "Haskap: Running clean tests\n"
