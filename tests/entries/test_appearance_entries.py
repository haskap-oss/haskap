# tests/entries/test_appearance_entries.py
# Purpose: The appearance pack ("check how it looks"): axe-core and Lighthouse CI run as
#   themselves (their pinned npm releases, unmodified, on the pinned Node, in the pinned
#   Chrome Headless Shell) through their adapters: their manifests (no model, every control,
#   each able to act as a check on its SARIF findings) and real runs in their own jails
#   through the broker, offline, on a tiny site with known problems: each finds them, writes
#   them as SARIF that decides a check by its threshold, and leaves the pages unchanged.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where its entry
#   is not installed or there is no sandbox.

from __future__ import annotations

import os
from pathlib import Path

import pytest

from harness.checks import findings
from harness.entries import install, registry
from tests.entries.test_scanner_entries import _tree, scan

ENTRIES = ("axe-core", "lighthouse-ci")
BAD = ("<!doctype html><html><head><title>Shop</title></head><body>"
       "<img src='logo.png'><a href='#'></a><input type='text'>"
       "<p style='color:#bbb;background:#fff'>Low contrast</p></body></html>")
GOOD = ("<!doctype html><html lang='en'><head><title>About</title>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'></head>"
        "<body><main><h1>About us</h1><p>We sell berries.</p></main></body></html>")


def _entry(eid: str):
    try:
        return registry.entries().get(eid)
    except ValueError:
        return None


def _ready(eid: str) -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = _entry(eid)
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.parametrize("eid", ENTRIES)
def test_its_manifest_calls_no_model_and_can_act_as_a_check(eid):
    e = _entry(eid)
    if e is None:
        pytest.skip(f"{eid} is not listed")
    m = e.manifest
    # (Lighthouse CI posts GitHub status checks, after the person says yes: R1.)
    assert m.models.protocol == "none" and m.risk.tier == {"lighthouse-ci": "R1"}.get(eid, "R0")
    assert m.install.method == "npm-ci" and m.sandbox.workspace == "ro"
    point = m.entry_points[0]
    assert point.check is not None and point.check.findings == "findings"
    # Its browser and Node for every platform (install.extra), so it runs on every one.
    assert sorted(m.install.extra) == ["darwin-arm64", "darwin-x64", "linux-arm64", "linux-x64"]
    assert all(any(d.to == "browser" for d in ds) and any(d.to == "node" for d in ds)
               for ds in m.install.extra.values())
    assert m.platforms == ("linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64")


def _site(tmp_path):
    ws = tmp_path / "site"
    ws.mkdir()
    (ws / "index.html").write_text(BAD, encoding="utf-8")
    (ws / "about.html").write_text(GOOD, encoding="utf-8")
    (ws / ".hidden").mkdir()
    (ws / ".hidden" / "skip.html").write_text(BAD, encoding="utf-8")
    return ws


@pytest.mark.parametrize("task,web", [(None, False), ("Check them.\n", False),
                                       ("url: https://example.org/\n", True)])
def test_axe_core_reaches_the_web_only_for_the_public_pages_the_task_names(tmp_path, task,
                                                                           web):
    from adapters.axe_core_adapter import runner
    from harness.entries.contract import RunContext

    e = _entry("axe-core")
    if e is None:
        pytest.skip("axe-core is not listed")
    inst = tmp_path / "inst"
    for rel in (runner.NODE, runner.BROWSER, runner.AXE):
        (inst / rel).parent.mkdir(parents=True, exist_ok=True)
        (inst / rel).write_text("", encoding="utf-8")
    ws, out, scratch = _site(tmp_path), tmp_path / "out", tmp_path / "scratch"
    out.mkdir()
    scratch.mkdir()
    inputs = {}
    if task is not None:
        (tmp_path / "task.md").write_text(task, encoding="utf-8")
        inputs["task"] = tmp_path / "task.md"
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=inst,
                     workspace=ws, outputs_dir=out, scratch=scratch, inputs=inputs,
                     connection="api_key", model="", proxy_port=0, proxy_token="")
    argv = list(runner.RUNNER.prepare(ctx).argv)
    # The working copy's own pages are opened as files, every request off this computer
    # refused; only the public pages the task names (and what they load) come from the web.
    assert ("--web" in argv) is web, argv


# A "target" input (the person's own running app) is checked first, reached through the jail's
# one way out (network.target: app), so axe can check an app that has no HTML file on disk.
def test_axe_core_checks_the_running_app_a_target_names(tmp_path):
    import json

    from adapters.axe_core_adapter import runner
    from harness.entries.contract import RunContext

    e = _entry("axe-core")
    if e is None:
        pytest.skip("axe-core is not listed")
    inst = tmp_path / "inst"
    for rel in (runner.NODE, runner.BROWSER, runner.AXE):
        (inst / rel).parent.mkdir(parents=True, exist_ok=True)
        (inst / rel).write_text("")
    ws, out, scratch = _site(tmp_path), tmp_path / "out", tmp_path / "scratch"
    out.mkdir()
    scratch.mkdir()
    (tmp_path / "target.txt").write_text("http://127.0.0.1:3000/app\n")
    (tmp_path / "task.md").write_text("url: https://example.org/\n")
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=inst,
                     workspace=ws, outputs_dir=out, scratch=scratch,
                     inputs={"target": tmp_path / "target.txt", "task": tmp_path / "task.md"},
                     connection="api_key", model="", proxy_port=0, proxy_token="")
    argv = list(runner.RUNNER.prepare(ctx).argv)
    assert "--web" in argv
    listed = json.loads((scratch / "pages.json").read_text())
    assert listed[0] == "http://127.0.0.1:3000/app" and "https://example.org/" in listed
    # A target that is not a web address is refused.
    (tmp_path / "target.txt").write_text("not-a-url\n")
    with pytest.raises(ValueError):
        runner.RUNNER.prepare(ctx)


@pytest.mark.skipif(not _ready("axe-core"), reason="axe-core is not installed, or no sandbox")
def test_axe_core_finds_the_accessibility_violations_offline(tmp_path):
    ws = _site(tmp_path)
    before = _tree(ws)
    outcome, out, _gate = scan("axe-core", ws, tmp_path)
    assert outcome.status == "completed", outcome
    found, _total = findings.read(out / "findings.sarif.json")
    rules = {f["rule"]: f for f in found}
    assert {"image-alt", "html-has-lang"} <= set(rules), sorted(rules)
    assert rules["image-alt"]["level"] == "error" and rules["image-alt"]["where"] == "index.html"
    assert all(f["where"] in ("index.html", "about.html") for f in found)
    assert not findings.decide(found, "error")["passed"]
    assert _tree(ws) == before


@pytest.mark.skipif(not _ready("lighthouse-ci"),
                    reason="Lighthouse CI is not installed, or no sandbox")
def test_lighthouse_ci_scores_the_pages_and_asserts_them_offline(tmp_path):
    ws = _site(tmp_path)
    before = _tree(ws)
    outcome, out, _gate = scan("lighthouse-ci", ws, tmp_path)
    assert outcome.status == "completed", outcome
    import json

    scores = json.loads((out / "lighthouse.json").read_text(encoding="utf-8"))
    pages = {p["page"]: p["scores"] for p in scores["pages"]}
    assert {"index.html", "about.html"} <= set(pages), pages
    assert pages["about.html"]["accessibility"] > pages["index.html"]["accessibility"]
    found, _total = findings.read(out / "findings.sarif.json")
    assert any(f["rule"] == "image-alt" and f["where"] == "index.html" for f in found), found
    assert not findings.decide(found, "warning")["passed"]
    assert _tree(ws) == before


# axe.run's own options from the task (tags, rules, context), its needs-review results kept,
# and the pages served over loopback so a root-relative stylesheet loads.
@pytest.mark.skipif(not _ready("axe-core"), reason="axe-core is not installed, or no sandbox")
def test_axe_core_takes_its_options_from_the_task_and_keeps_what_needs_review(tmp_path):
    import json

    ws = _site(tmp_path)
    (ws / "css").mkdir()
    (ws / "css" / "site.css").write_text("body { color: #777; background: #888; }\n", encoding="utf-8")
    (ws / "styled.html").write_text('<!doctype html><html lang="en"><head><title>S</title>'
                                    '<link rel="stylesheet" href="/css/site.css"></head><body>'
                                    '<main><p>Low contrast text.</p></main></body></html>', encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("only-rules: color-contrast, image-alt\ninclude: body\n", encoding="utf-8")
    outcome, out, _gate = scan("axe-core", ws, tmp_path, inputs={"task": task})
    assert outcome.status == "completed", outcome
    found, _total = findings.read(out / "findings.sarif.json")
    rules = {f["rule"] for f in found}
    # Only the rules asked for, and the served stylesheet's contrast is seen.
    assert rules <= {"color-contrast", "image-alt"} and "color-contrast" in rules, rules
    results = json.loads((out / "axe-results.json").read_text(encoding="utf-8"))
    assert all("needs_review" in p for p in results["pages"] if "error" not in p)


# The project's own rules and checks for axe.configure(): a JSON object (a check on one of
# axe-core's own evaluate functions by its ID, and one whose evaluate is a function's source,
# as its configure takes) and a script calling axe.configure itself.
AXE_RULES = {
    "checks": [
        {"id": "berry-owner", "evaluate": "attr-non-space-content-evaluate",
         "options": {"attribute": "data-owner"},
         "metadata": {"impact": "serious", "messages": {"pass": "Has an owner",
                                                        "fail": "Names no owner"}}},
        {"id": "berry-no-shout",
         "evaluate": "function (node) { return node.textContent !== "
                     "node.textContent.toUpperCase(); }",
         "metadata": {"impact": "moderate", "messages": {"pass": "Calm", "fail": "Shouts"}}}],
    "rules": [
        {"id": "berry-section-owner", "selector": "section", "impact": "serious",
         "tags": ["berries"], "all": ["berry-owner"],
         "metadata": {"description": "Each section names its owner",
                      "help": "Sections must have a data-owner"}},
        {"id": "berry-heading-calm", "selector": "h2", "impact": "moderate",
         "tags": ["berries"], "all": ["berry-no-shout"],
         "metadata": {"description": "Headings do not shout", "help": "No all-caps headings"}}]}
AXE_SCRIPT = """axe.configure({
  checks: [{ id: "berry-no-blink", evaluate: function (node) { return false; },
             metadata: { impact: "minor", messages: { pass: "Still", fail: "Blinks" } } }],
  rules: [{ id: "berry-no-blink", selector: "[data-blink]", impact: "minor",
            tags: ["berries"], all: ["berry-no-blink"],
            metadata: { description: "Nothing blinks", help: "No blinking elements" } }]
});
"""
BERRY_PAGE = ('<!doctype html><html lang="en"><head><title>Berries</title></head><body><main>'
              '<h1>Berries</h1><section><h2>HASKAP</h2><p data-blink>New!</p></section>'
              '<section data-owner="ray"><h2>Blueberry</h2></section></main></body></html>')


def _axe_ctx(tmp_path, task: str, *, as_check: bool = False, pages: Path | None = None):
    from adapters.axe_core_adapter import runner
    from harness.entries.contract import RunContext

    e = _entry("axe-core")
    if e is None:
        pytest.skip("axe-core is not listed")
    inst = tmp_path / "inst"
    for rel in (runner.NODE, runner.BROWSER, runner.AXE):
        (inst / rel).parent.mkdir(parents=True, exist_ok=True)
        (inst / rel).write_text("", encoding="utf-8")
    ws, out, scratch = _site(tmp_path), tmp_path / "out", tmp_path / "scratch"
    out.mkdir()
    scratch.mkdir()
    (tmp_path / "task.md").write_text(task, encoding="utf-8")
    inputs = {"task": tmp_path / "task.md", **({"pages": pages} if pages else {})}
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=inst,
                      workspace=ws, outputs_dir=out, scratch=scratch, inputs=inputs,
                      connection="api_key", model="", proxy_port=0, proxy_token="",
                      as_check=as_check)


def test_axe_core_gives_the_projects_own_rules_files_to_axe_configure(tmp_path):
    import json

    from adapters.axe_core_adapter import runner

    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "index.html").write_text(BERRY_PAGE, encoding="utf-8")
    (pages / "axe-rules.json").write_text(json.dumps(AXE_RULES), encoding="utf-8")
    ctx = _axe_ctx(tmp_path, "configure: axe-rules.json, a11y/blink.js\n", pages=pages)
    (ctx.workspace / "a11y").mkdir()
    (ctx.workspace / "a11y" / "blink.js").write_text(AXE_SCRIPT, encoding="utf-8")
    plan = runner.RUNNER.prepare(ctx)
    argv = list(plan.argv)
    options = json.loads(Path(argv[argv.index("--options") + 1]).read_text(encoding="utf-8"))
    # In the task's order: the pages folder's JSON object, then the working copy's script.
    assert options["configure"] == [
        {"config": AXE_RULES, "file": "axe-rules.json"},
        {"script": str(ctx.workspace / "a11y" / "blink.js"), "file": "a11y/blink.js"}]
    assert ctx.workspace in plan.ro and pages in plan.ro


@pytest.mark.parametrize("files,why", [
    ({}, "not a file"), ({"rules.yaml": "x: 1"}, "neither a .json nor a .js"),
    ({"rules.json": "[1]"}, "not axe.configure's object"),
    ({"rules.json": "{"}, "not JSON")])
def test_axe_core_refuses_a_rules_file_it_cannot_give_axe(tmp_path, files, why):
    from adapters.axe_core_adapter import runner

    ctx = _axe_ctx(tmp_path, f"configure: {next(iter(files), 'gone.json')}\n")
    for name, text in files.items():
        (ctx.workspace / name).write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=why):
        runner.RUNNER.prepare(ctx)


def test_axe_core_reads_no_rules_file_out_of_the_project_or_as_a_check(tmp_path):
    import json

    from adapters.axe_core_adapter import runner

    (tmp_path / "outside.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="not a file of the pages"):
        runner.RUNNER.prepare(_axe_ctx(tmp_path, "configure: ../outside.json\n"))
    ctx = _axe_ctx(tmp_path / "c", "configure: rules.json\n", as_check=True)
    (ctx.workspace / "rules.json").write_text(json.dumps({"disableOtherRules": True}), encoding="utf-8")
    with pytest.raises(ValueError, match="acting as a check"):
        runner.RUNNER.prepare(ctx)


# Jailed: the project's own rules (its JSON object's two checks, one on axe-core's own
# evaluate function, one its own function's source; its script's rule) run with axe-core's,
# each violation located in its page.
@pytest.mark.skipif(not _ready("axe-core"), reason="axe-core is not installed, or no sandbox")
def test_axe_core_runs_the_projects_own_rules_in_its_jail(tmp_path):
    import json

    ws = tmp_path / "site"
    (ws / "a11y").mkdir(parents=True)
    (ws / "index.html").write_text(BERRY_PAGE, encoding="utf-8")
    (ws / "a11y" / "rules.json").write_text(json.dumps(AXE_RULES), encoding="utf-8")
    (ws / "a11y" / "blink.js").write_text(AXE_SCRIPT, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("configure: a11y/rules.json, a11y/blink.js\n", encoding="utf-8")
    before = _tree(ws)
    outcome, out, _gate = scan("axe-core", ws, tmp_path, inputs={"task": task})
    assert outcome.status == "completed", outcome
    found, _total = findings.read(out / "findings.sarif.json")
    rules = {f["rule"]: f for f in found}
    assert {"berry-section-owner", "berry-heading-calm", "berry-no-blink"} <= set(rules), \
        sorted(rules)
    assert rules["berry-section-owner"]["level"] == "error"
    assert all(rules[r]["where"] == "index.html" for r in ("berry-section-owner",
                                                           "berry-heading-calm"))
    results = json.loads((out / "axe-results.json").read_text(encoding="utf-8"))
    [page] = results["pages"]
    owner = next(v for v in page["results"] if v["id"] == "berry-section-owner")
    # Only the section that names no owner, and only the shouting heading.
    assert len(owner["nodes"]) == 1
    calm = next(v for v in page["results"] if v["id"] == "berry-heading-calm")
    assert [n["html"] for n in calm["nodes"]] == ["<h2>HASKAP</h2>"]
    assert _tree(ws) == before


@pytest.mark.skipif(not _ready("lighthouse-ci"),
                    reason="Lighthouse CI is not installed, or no sandbox")
def test_lighthouse_ci_keeps_its_full_reports_and_takes_its_options(tmp_path):
    ws = _site(tmp_path)
    task = tmp_path / "task.md"
    task.write_text("lhci-collect: --settings.onlyCategories=accessibility\n", encoding="utf-8")
    outcome, out, _gate = scan("lighthouse-ci", ws, tmp_path, inputs={"task": task})
    assert outcome.status == "completed", outcome
    reports = sorted(p.name for p in (out / "reports").iterdir())
    assert any(r.endswith(".html") for r in reports) and any(r.endswith(".json")
                                                            for r in reports), reports
    import json

    scores = json.loads((out / "lighthouse.json").read_text(encoding="utf-8"))
    assert all(set(p["scores"]) == {"accessibility"} for p in scores["pages"]), scores


# Its upload's options come from the task's "lhci-upload:" lines, never its token or a GitHub
# status check's; an upload to the person's own server needs their LHCI server account, whose
# address and token reach it as its LHCI_ variables; acting as a check, nothing is uploaded.
def test_lighthouse_ci_upload_options_and_account(tmp_path, monkeypatch):
    from adapters.lighthouse_ci_adapter import runner
    from harness.entries import accounts
    from harness.entries.contract import RunContext

    e = _entry("lighthouse-ci")
    if e is None:
        pytest.skip("lighthouse-ci is not listed")
    inst = tmp_path / "inst"
    for rel in (runner.NODE, runner.BROWSER, runner.LHCI):
        (inst / rel).parent.mkdir(parents=True, exist_ok=True)
        (inst / rel).write_text("", encoding="utf-8")
    ws = _site(tmp_path)

    def plan(task: str, as_check: bool = False):
        (tmp_path / "task.md").write_text(task, encoding="utf-8")
        ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=inst,
                         workspace=ws, outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                         inputs={"task": tmp_path / "task.md"}, connection="api_key",
                         model="", proxy_port=0, proxy_token="", as_check=as_check)
        return runner.RUNNER.prepare(ctx)

    got = plan("lhci-upload: --target=temporary-public-storage\n")
    assert "--upload-opt=--target=temporary-public-storage" in got.argv
    assert "LHCI_TOKEN" not in got.env
    for bad in ("lhci-upload: --target=lhci --token=abc\n",
                "lhci-upload: --target=temporary-public-storage --githubToken=x\n"):
        with pytest.raises(ValueError):
            plan(bad)
    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    with pytest.raises(ValueError, match="LHCI server"):
        plan("lhci-upload: --target=lhci\n")
    monkeypatch.setattr(accounts, "env_for", lambda m: {
        "LHCI_SERVER_BASE_URL": "https://lhci.example.org", "LHCI_TOKEN": "build-token"})
    got = plan("lhci-upload: --target=lhci\n")
    assert got.env["LHCI_TOKEN"] == "build-token" and "build-token" not in " ".join(got.argv)
    assert got.env["LHCI_SERVER_BASE_URL"] == "https://lhci.example.org"
    assert not any("--upload-opt" in a for a in plan("lhci-upload: --target=lhci\n",
                                                     as_check=True).argv)


# Its filesystem upload target: lhci upload writes each page's report and its manifest into
# the outputs folder, its build read from the site's own git repository.
@pytest.mark.skipif(not _ready("lighthouse-ci"),
                    reason="Lighthouse CI is not installed, or no sandbox")
def test_lighthouse_ci_uploads_to_its_filesystem_target(tmp_path):
    import json
    import subprocess

    ws = _site(tmp_path)
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t",
           "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(ws)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "site"], check=True)
    task = tmp_path / "task.md"
    task.write_text("lhci-collect: --settings.onlyCategories=accessibility\n"
                    "lhci-upload: --target=filesystem\n", encoding="utf-8")
    outcome, out, _gate = scan("lighthouse-ci", ws, tmp_path, inputs={"task": task})
    assert outcome.status == "completed", outcome
    manifest = json.loads((out / "upload" / "reports" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest and all((out / "upload" / "reports" / Path(m["htmlPath"]).name).is_file()
                            for m in manifest), manifest
    assert "Done writing reports" in (out / "upload" / "upload.log").read_text(encoding="utf-8")


# Its server entry point: `lhci server` in the jail, its SQLite database in its home, the
# site checked and its build uploaded to it (its project made as `lhci wizard` makes one),
# and its dashboard and API reached through Haskap's preview.
@pytest.mark.skipif(not _ready("lighthouse-ci"),
                    reason="Lighthouse CI is not installed, or no sandbox")
def test_lighthouse_ci_serves_its_server_with_the_checked_build(tmp_path, monkeypatch):
    import json
    import time

    from harness.entries import homes
    from tests.support import preview_run

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    site = _site(tmp_path)
    with preview_run.serving("lighthouse-ci", "server", tmp_path,
                             "lhci-collect: --settings.onlyCategories=accessibility\n", 9001,
                             inputs={"site": site}) as page:
        assert 9001 in page.ports, page.ports
        deadline, projects = time.monotonic() + 240, []
        while time.monotonic() < deadline:
            got = page.get(9001, "/v1/projects")
            body = got.split(b"\r\n\r\n", 1)[-1]
            try:
                projects = json.loads(body)
            except ValueError:
                projects = []
            builds = page.get(9001, f"/v1/projects/{projects[0]['id']}/builds") \
                if projects else b""
            if b'"hash"' in builds:
                break
            time.sleep(2)
        assert projects and projects[0]["name"] == "site", projects
        assert b'"branch":"main"' in builds, builds[:500]
        app = page.get(9001, "/app/")
        assert app.startswith(b"HTTP/1.1 200") and b"<html" in app.lower(), app[:300]
    assert page.outcome.status in ("stopped", "completed"), page.outcome.detail
    assert (tmp_path / "home" / "lhci.db").is_file()
    assert json.loads((tmp_path / "home" / "project.json").read_text(encoding="utf-8"))["token"]
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (tmp_path / "home" / "project.json").stat().st_mode & 0o777 == 0o600


# Returns: Whether temporary-public-storage's host answers from here, for a run allowed to
#   reach it (HASKAP_NETWORK_ALLOW names it).
def _storage_online() -> bool:
    import os
    import socket

    host = "us-central1-lighthouse-infrastructure.cloudfunctions.net"
    if host not in os.environ.get("HASKAP_NETWORK_ALLOW", ""):
        return False
    try:
        socket.create_connection((host, 443), timeout=5).close()
        return True
    except OSError:
        return False


# Its temporary-public-storage upload, through the run's public-web way out: each page's
# report is stored by Lighthouse's own service, which answers with its public link, kept in
# upload/links.json (the build read from the site's git repository).
@pytest.mark.skipif(not _ready("lighthouse-ci") or not _storage_online(),
                    reason="Lighthouse CI, bubblewrap or temporary-public-storage is missing")
def test_lighthouse_ci_uploads_to_temporary_public_storage(tmp_path, monkeypatch):
    import json
    import shutil
    import subprocess
    import tempfile

    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    ws = _site(tmp_path)
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t",
           "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(ws)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "site"], check=True)
    task = tmp_path / "task.md"
    task.write_text("lhci-collect: --settings.onlyCategories=accessibility\n"
                    "lhci-upload: --target=temporary-public-storage\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxl-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()

    class Checker:
        async def check(self, action, **kw):
            raise AssertionError("Lighthouse CI runs no command to check")

    try:
        outcome = entry_run.run_entry(
            "lighthouse-ci", "check", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="", checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    links = json.loads((tmp_path / "out" / "upload" / "links.json").read_text(encoding="utf-8"))
    assert links and all(v.startswith("https://storage.googleapis.com/")
                         for v in links.values()), links
