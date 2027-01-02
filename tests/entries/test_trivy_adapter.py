# tests/entries/test_trivy_adapter.py
# Purpose: Trivy's catalog entry beyond its scans of the working copy, SBOMs and image archives
#   (tests/entries/test_sbom_config_doc_entries.py): its other reports (a formats: line: its
#   JSON, table, CycloneDX, SPDX, GitHub and cosign formats and its bundled templates, made from
#   one scan by `trivy convert`, and a template: line's own template), its remote repository
#   scan (a url: line, GITHUB_TOKEN only for github.com), and its image pulls from a registry
#   (an image: line, the person's registry login written for that registry alone). The plans
#   are checked here; the reports are made by the real program in Haskap's jail with no
#   network; and, only where the hosts are allowed (HASKAP_NETWORK_ALLOW names ghcr.io,
#   pkg-containers.githubusercontent.com and, for its repo scan, github.com), its databases are
#   downloaded, a repository on github.com is cloned and an image on ghcr.io is pulled through
#   the jail's public-web way out. Its client mode (the person's own Trivy server, the
#   trivy-server account) is checked in its plans and, jailed, against a real `trivy server`
#   started here on this computer's loopback over upstream's own fixture database, reached
#   through the jail's way out and the in-jail forward of its loopback port.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where Trivy is not
#   installed (`harness entries install trivy`) or bubblewrap cannot start a sandbox.

from __future__ import annotations

import base64
import dataclasses
import hashlib
import io
import json
import os
import shutil
import tarfile
import tempfile
from pathlib import Path

import pytest

from adapters._shared import said, scanner
from adapters.trivy_adapter import runner as trivy
from harness.entries import accounts, broker, homes, install
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.entries.test_sbom_config_doc_entries import (
    DOCKERFILE,
    _ctx,
    _entry,
    _ready,
    _rules,
)
from tests.entries.test_scanner_entries import _tree, scan

# The stand-in registry's password.
REGISTRY_PW = "s3cret-of-the-registry"
# The hosts its live runs reach: its databases on GitHub's registry, and github.com.
DB_HOSTS = ("ghcr.io", "pkg-containers.githubusercontent.com")


# Returns: The value after ``flag`` in ``argv``.
def _after(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


# Returns: The shim's --each values in ``argv``, as (format, template, scanners, path).
def _each(argv: list[str]) -> list[tuple[str, ...]]:
    return [tuple(argv[i + 1].split("|")) for i, a in enumerate(argv) if a == "--each"]


# ------------------------------------------------------------------ manifest

def test_its_manifest_gives_every_scan_its_reports_and_the_web_for_what_it_pulls():
    e = _entry("trivy")
    if e is None:
        pytest.skip("trivy is not listed in this checkout")
    m = e.manifest
    assert [p.id for p in m.entry_points] == ["scan", "fs", "repo", "sbom", "image",
                                              "rootfs", "vm", "k8s", "plugin"]
    # (Its plugin's result is what it prints, a report; it writes no findings.)
    for p in m.entry_points[:-1]:
        assert [(o.name, o.kind, o.glob, o.required) for o in p.outputs] == [
            ("findings", "scan-findings", scanner.FINDINGS, True),
            ("reports", "document", "reports/*", False)], p.id
    assert next(p for p in m.entry_points if p.id == "repo").inputs[0].required
    assert m.network.web == "public" and set(m.network.hosts) == set(DB_HOSTS)
    assert set(m.accounts) == {"github", "container-registry", "trivy-server", "kubernetes", "aws"}
    assert set(m.account_use) == set(m.accounts)
    # Its client mode: the person's own Trivy server, by the URL its account gives.
    assert m.network.account_ports == {"KUBECONFIG": (443,), "TRIVY_SERVER_URL": (4954,),
                                       "SYFT_REGISTRY_AUTH_AUTHORITY": (443, 5000, 80)}
    assert [(f.env, f.secret, f.required) for f in accounts.ACCOUNTS["trivy-server"].fields] \
        == [("TRIVY_SERVER_URL", False, True), ("TRIVY_TOKEN", True, False),
            ("TRIVY_TOKEN_HEADER", False, False), ("TRIVY_CUSTOM_HEADERS", True, False)]
    # Its release keeps its report templates beside the program, on every platform.
    for d in m.install.release.values():
        assert "contrib" in d.only and d.only[0] in ("trivy", "trivy.exe")
    fields = [f.env for f in accounts.ACCOUNTS["container-registry"].fields]
    assert fields == ["SYFT_REGISTRY_AUTH_AUTHORITY", "SYFT_REGISTRY_AUTH_USERNAME",
                      "SYFT_REGISTRY_AUTH_PASSWORD"]


# ------------------------------------------------------------------ plans

def test_without_a_formats_line_it_writes_sarif_itself_and_no_shim_runs(tmp_path):
    argv = list(said.command(trivy.RUNNER.prepare(_ctx("trivy", tmp_path)).argv))
    assert str(trivy.SHIM) not in argv and _after(argv, "--format") == "sarif"


def test_a_formats_line_runs_one_scan_and_converts_it_into_each_report(tmp_path):
    ctx = _ctx("trivy", tmp_path, task="formats: html, junit, cyclonedx, table, sarif, json\n"
                                        "trivy: --severity HIGH,CRITICAL\n")
    plan = trivy.RUNNER.prepare(ctx)
    argv = list(said.command(plan.argv))
    assert argv[:3] == [trivy.PYTHON, "-I", str(trivy.SHIM)] and trivy.SHIM in plan.ro
    reports = ctx.outputs_dir / trivy.REPORTS
    # Its JSON report is asked for, so it is the scan's own and kept with the others.
    assert _after(argv, "--report") == str(reports / "trivy.json")
    assert _after(argv, "--sarif") == str(ctx.outputs_dir / scanner.FINDINGS)
    contrib = ctx.install_dir / "contrib"
    assert _each(argv) == [
        ("template", str(contrib / "html.tpl"), "", str(reports / "trivy.html")),
        ("template", str(contrib / "junit.tpl"), "", str(reports / "trivy.junit.xml")),
        ("cyclonedx", "", "", str(reports / "trivy.cdx.json")),
        ("table", "", "misconfig", str(reports / "trivy.table.txt"))]
    scan = argv[argv.index("--") + 1:]
    assert scan[1:3] == ["config", str(ctx.workspace)]
    assert scan[-4:] == ["--format", "json", "--output", str(reports / "trivy.json")]
    assert _after(scan, "--severity") == "HIGH,CRITICAL"


def test_reports_of_a_check_are_made_without_the_working_copys_configuration(
        tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    ctx = dataclasses.replace(_ctx("trivy", tmp_path, point="fs", task="formats: gitlab\n"),
                              as_check=True)
    argv = list(said.command(trivy.RUNNER.prepare(ctx).argv))
    # Not asked for, its JSON report is the scratch's; the conversions read no trivy.yaml
    # or .trivyignore either.
    assert Path(_after(argv, "--report")).is_relative_to(ctx.scratch)
    shim_opts = argv[:argv.index("--")]
    assert [shim_opts[i + 1] for i, a in enumerate(shim_opts) if a == "--convert-option"] == [
        "--config", "", "--ignorefile", "", "--quiet"]
    assert _each(argv)[0][2] == ""
    assert argv[argv.index("--") + 2] == "fs"


def test_a_format_it_does_not_write_or_a_template_outside_the_working_copy_is_refused(
        tmp_path):
    ctx = _ctx("trivy", tmp_path, task="formats: pdf\n")
    with pytest.raises(ValueError, match="no report pdf"):
        trivy.RUNNER.prepare(ctx)
    (tmp_path / "outside.tpl").write_text("{{ . }}", encoding="utf-8")
    (tmp_path / "task.md").write_text("template: ../outside.tpl\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not a file of the working copy"):
        trivy.RUNNER.prepare(ctx)
    (ctx.workspace / "mine.html.tpl").write_text("<p>{{ len . }}</p>", encoding="utf-8")
    (tmp_path / "task.md").write_text("template: mine.html.tpl\n", encoding="utf-8")
    argv = list(said.command(trivy.RUNNER.prepare(ctx).argv))
    assert _each(argv) == [("template", str((ctx.workspace / "mine.html.tpl").resolve()), "",
                            str(ctx.outputs_dir / "reports" / "trivy-template.html"))]


def test_its_library_files_get_reports_of_their_own(tmp_path):
    lib = tmp_path / "library"
    lib.mkdir()
    ctx = dataclasses.replace(_ctx("trivy", tmp_path, task="formats: html\n"),
                              inputs={"task": tmp_path / "task.md", "library": lib})
    argv = list(said.command(trivy.RUNNER.prepare(ctx).argv))
    # each_target runs the shim once a target, its {tag} naming the Library's reports.
    inner = argv[argv.index("--") + 1:]
    assert inner[:3] == [trivy.PYTHON, "-I", str(trivy.SHIM)]
    assert Path(_each(inner)[0][3]).as_posix().endswith("reports/trivy{tag}.html")
    assert _after(inner, "--sarif") == "{out}"


def test_its_repo_scan_clones_the_url_the_task_names(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"GH_TOKEN": "ghp_test"})
    ctx = _ctx("trivy", tmp_path, point="repo",
               task="url: https://github.com/knqyf263/trivy-ci-test\ntrivy: --branch main\n")
    plan = trivy.RUNNER.prepare(ctx)
    argv = list(said.command(plan.argv))
    assert argv[1:3] == ["repo", "https://github.com/knqyf263/trivy-ci-test"]
    assert _after(argv, "--branch") == "main" and _after(argv, "--db-repository") == trivy.DB
    # The person's GitHub token, for github.com alone.
    assert plan.env["GITHUB_TOKEN"] == "ghp_test"
    (tmp_path / "task.md").write_text("url: https://gitlab.com/group/project.git\n", encoding="utf-8")
    assert "GITHUB_TOKEN" not in trivy.RUNNER.prepare(ctx).env
    for bad in ("git@github.com:owner/repo.git", "ssh://git@github.com/owner/repo",
                "--config=x"):
        (tmp_path / "task.md").write_text(f"url: {bad}\n", encoding="utf-8")
        with pytest.raises(ValueError, match="https://"):
            trivy.RUNNER.prepare(ctx)
    (tmp_path / "task.md").write_text("trivy: --branch main\n", encoding="utf-8")
    with pytest.raises(ValueError, match="url: line"):
        trivy.RUNNER.prepare(ctx)


def test_an_image_line_pulls_from_its_registry_on_the_persons_login_for_it_alone(
        tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    saved = {"SYFT_REGISTRY_AUTH_AUTHORITY": "https://registry.example.com/",
             "SYFT_REGISTRY_AUTH_USERNAME": "me", "SYFT_REGISTRY_AUTH_PASSWORD": "s3cret"}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    ctx = _ctx("trivy", tmp_path, point="image",
               task="image: registry.example.com/team/app:1.2\ntrivy: --platform linux/arm64\n")
    plan = trivy.RUNNER.prepare(ctx)
    argv = list(said.command(plan.argv))
    assert argv[1:3] == ["image", "registry.example.com/team/app:1.2"]
    assert "--input" not in argv and _after(argv, "--platform") == "linux/arm64"
    config = Path(plan.env["DOCKER_CONFIG"]) / "config.json"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert config.parent.is_relative_to(ctx.scratch) and config.stat().st_mode & 0o777 == 0o600
    login = json.loads(config.read_text(encoding="utf-8"))["auths"]
    assert list(login) == ["registry.example.com"]
    assert base64.b64decode(login["registry.example.com"]["auth"]) == b"me:s3cret"
    # Its login is not kept past the run.
    trivy.RUNNER.interpret(ctx, 0, (), ())
    entry_run._runner_ended(trivy.RUNNER, ctx)
    assert not config.exists()
    # Another registry's image is not given it.
    (tmp_path / "task.md").write_text("image: alpine:3.19\n", encoding="utf-8")
    assert "DOCKER_CONFIG" not in trivy.RUNNER.prepare(ctx).env
    # Docker Hub's login is kept under Docker's own key.
    saved["SYFT_REGISTRY_AUTH_AUTHORITY"] = "docker.io"
    env = trivy.RUNNER.prepare(ctx).env
    assert list(json.loads((Path(env["DOCKER_CONFIG"]) / "config.json").read_text(encoding="utf-8"))["auths"]) \
        == [trivy.DOCKER_HUB_KEY]
    for ref, registry in (("alpine", "index.docker.io"), ("library/alpine:3", "index.docker.io"),
                          ("ghcr.io/o/i:1", "ghcr.io"), ("localhost:5000/i", "localhost:5000"),
                          ("quay.io/prometheus/busybox", "quay.io")):
        assert trivy.registry_of(ref) == registry, ref
    (tmp_path / "task.md").write_text("image: --help\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not an image's name"):
        trivy.RUNNER.prepare(ctx)


def test_a_ghcr_image_is_pulled_on_the_persons_github_token(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"GH_TOKEN": "ghp_test"})
    ctx = _ctx("trivy", tmp_path, point="image", task="image: ghcr.io/me/app:1\n")
    assert trivy.RUNNER.prepare(ctx).env["GITHUB_TOKEN"] == "ghp_test"
    (tmp_path / "task.md").write_text("image: quay.io/me/app:1\n", encoding="utf-8")
    assert "GITHUB_TOKEN" not in trivy.RUNNER.prepare(ctx).env


# The person's own Trivy server, connected: its address and settings under Trivy's own
# variables, for its fs, repo, sbom and image scans.
SERVER = {"TRIVY_SERVER_URL": "https://trivy.example.com:8443", "TRIVY_TOKEN": "tok-123",
          "TRIVY_TOKEN_HEADER": "X-Trivy", "TRIVY_CUSTOM_HEADERS": "X-Team:sec"}


def test_its_scans_use_the_persons_own_trivy_server_in_client_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(SERVER))
    for point, task in (("fs", ""), ("repo", "url: https://github.com/o/r\n"),
                        ("image", "image: alpine:3.19\n")):
        ctx = _ctx("trivy", tmp_path, point=point, task=task)
        plan = trivy.RUNNER.prepare(ctx)
        assert {k: plan.env[k] for k in ("TRIVY_SERVER", "TRIVY_TOKEN", "TRIVY_TOKEN_HEADER",
                                          "TRIVY_CUSTOM_HEADERS")} == {
            "TRIVY_SERVER": "https://trivy.example.com:8443", "TRIVY_TOKEN": "tok-123",
            "TRIVY_TOKEN_HEADER": "X-Trivy", "TRIVY_CUSTOM_HEADERS": "X-Team:sec"}, point
        # Its token is never on its command line.
        assert not any("tok-123" in a for a in plan.argv), point
    # A server: off line scans without it for that run.
    ctx = _ctx("trivy", tmp_path, point="fs", task="server: off\n")
    assert "TRIVY_SERVER" not in trivy.RUNNER.prepare(ctx).env
    # Its config scan has no client mode.
    ctx = _ctx("trivy", tmp_path, task="")
    assert "TRIVY_SERVER" not in trivy.RUNNER.prepare(ctx).env
    (tmp_path / "task.md").write_text("server: on\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no client mode"):
        trivy.RUNNER.prepare(ctx)
    # The server's address and its credentials come from the account, never the task.
    ctx = _ctx("trivy", tmp_path, point="fs")
    for line in ("trivy: --server http://10.0.0.1:4954", "trivy: --token x",
                 "trivy: --custom-headers Authorization:x", "server: http://10.0.0.1:4954"):
        (tmp_path / "task.md").write_text(line + "\n", encoding="utf-8")
        ctx = dataclasses.replace(ctx, inputs={"task": tmp_path / "task.md"})
        with pytest.raises(ValueError):
            trivy.RUNNER.prepare(ctx)
    # Only the address is needed (a server without a token).
    monkeypatch.setattr(accounts, "env_for",
                        lambda _m: {"TRIVY_SERVER_URL": "http://127.0.0.1:4954"})
    (tmp_path / "task.md").write_text("server: on\n", encoding="utf-8")
    env = trivy.RUNNER.prepare(ctx).env
    assert env["TRIVY_SERVER"] == "http://127.0.0.1:4954" and "TRIVY_TOKEN" not in env
    # An address Trivy's client cannot use is said so.
    for bad in ("localhost:4954", "ftp://h:21", "http://me:pw@h:4954", "http://h:99999"):
        monkeypatch.setattr(accounts, "env_for", lambda _m, b=bad: {"TRIVY_SERVER_URL": b})
        with pytest.raises(ValueError, match="not one Trivy's client can use"):
            trivy.RUNNER.prepare(ctx)
    # None connected: a server: on line says to connect it; otherwise it scans on its own.
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    with pytest.raises(ValueError, match="connect your Trivy server"):
        trivy.RUNNER.prepare(ctx)
    (tmp_path / "task.md").write_text("", encoding="utf-8")
    assert "TRIVY_SERVER" not in trivy.RUNNER.prepare(ctx).env


# Its sbom command has no misconfiguration scan, so no checks bundle option (Trivy refuses an
# unknown flag); its other scans name the bundle's source.
def test_its_sbom_scan_is_given_only_the_options_its_command_has(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(SERVER))
    lib = tmp_path / "library"
    lib.mkdir()
    (lib / "bom.cdx.json").write_text("{}", encoding="utf-8")
    ctx = dataclasses.replace(_ctx("trivy", tmp_path, point="sbom", task=""),
                              inputs={"task": tmp_path / "task.md", "library": lib})
    plan = trivy.RUNNER.prepare(ctx)
    assert "--checks-bundle-repository" not in plan.argv
    assert plan.env["TRIVY_SERVER"] == SERVER["TRIVY_SERVER_URL"]
    argv = trivy.RUNNER.prepare(_ctx("trivy", tmp_path, point="fs")).argv
    assert _after(list(argv), "--checks-bundle-repository") == trivy.CHECKS


# Its way out reaches the server's host on the URL's own port (its scheme's otherwise), only
# where the person connected it.
def test_its_way_out_reaches_the_servers_host_on_its_port(monkeypatch):
    from harness.entries import run as entry_run

    m = _entry("trivy").manifest
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    assert entry_run.account_services(m) == {}
    for url, want in (("http://127.0.0.1:4954", {"127.0.0.1": (4954,)}),
                      ("https://trivy.example.com", {"trivy.example.com": (443,)}),
                      ("http://192.168.1.20:8080/", {"192.168.1.20": (8080,)})):
        monkeypatch.setattr(accounts, "env_for", lambda _m, u=url: {"TRIVY_SERVER_URL": u})
        assert entry_run.account_services(m) == want, url


# ------------------------------------------------------------------ compliance, report options

# Returns: The inner scan command the shim runs (after its own "--").
def _inner(argv: list[str]) -> list[str]:
    return argv[argv.index("--") + 1:]


def test_a_compliance_line_writes_its_report_and_the_findings_from_a_plain_scan(tmp_path):
    ctx = _ctx("trivy", tmp_path, task="trivy: --compliance docker-cis-1.6.0\nformats: table\n")
    argv = list(said.command(trivy.RUNNER.prepare(ctx).argv))
    # The shim runs (a compliance report is JSON or table, never the SARIF Haskap makes).
    assert argv[:3] == [trivy.PYTHON, "-I", str(trivy.SHIM)]
    reports = ctx.outputs_dir / trivy.REPORTS
    assert _after(argv, "--compliance") == "docker-cis-1.6.0"
    assert _after(argv, "--compliance-json") == str(reports / "trivy-compliance.json")
    assert _after(argv, "--compliance-table") == str(reports / "trivy-compliance.table.txt")
    # The findings are a plain scan's (no --compliance on it), written to its JSON then SARIF.
    assert _after(argv, "--sarif") == str(ctx.outputs_dir / scanner.FINDINGS)
    scan = _inner(argv)
    assert "--compliance" not in scan and scan[-4:-2] == ["--format", "json"]
    # Without a formats: table line, only the compliance JSON is written.
    ctx = _ctx("trivy", tmp_path, task="trivy: --compliance docker-cis-1.6.0\n")
    argv = list(said.command(trivy.RUNNER.prepare(ctx).argv))
    assert "--compliance-json" in argv and "--compliance-table" not in argv


def test_table_render_options_move_to_the_table_convert_not_the_scan(tmp_path):
    ctx = _ctx("trivy", tmp_path, task="formats: table\ntrivy: --table-mode detailed "
                                       "--dependency-tree --list-all-pkgs --show-suppressed\n")
    argv = list(said.command(trivy.RUNNER.prepare(ctx).argv))
    table = [argv[i + 1] for i, a in enumerate(argv) if a == "--table-option"]
    assert "--table-mode" in table and "detailed" in table
    assert "--dependency-tree" in table and "--list-all-pkgs" in table
    scan = _inner(argv)
    # --table-mode and --dependency-tree are off the scan (Trivy refuses --table-mode on any
    # format but table); --list-all-pkgs and --show-suppressed stay on it (they fill the JSON
    # report) and are given to the table convert too.
    assert "--table-mode" not in scan and "--dependency-tree" not in scan
    assert "--list-all-pkgs" in scan and "--show-suppressed" in scan
    assert "--list-all-pkgs" in table and "--show-suppressed" in table
    # They render the table report, so a formats: table line is needed.
    with pytest.raises(ValueError, match="formats: table"):
        trivy.RUNNER.prepare(_ctx("trivy", tmp_path, task="trivy: --table-mode detailed\n"))


def test_rootfs_scans_a_library_folder_and_vm_a_disk_image(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    lib = tmp_path / "library"
    (lib / "etc").mkdir(parents=True)
    ctx = dataclasses.replace(_ctx("trivy", tmp_path, point="rootfs"), inputs={"library": lib})
    argv = list(said.command(trivy.RUNNER.prepare(ctx).argv))
    assert argv[1:3] == ["rootfs", str(lib)]
    assert _after(argv, "--db-repository") == trivy.DB
    assert _after(argv, "--checks-bundle-repository") == trivy.CHECKS
    # vm takes the Library's one disk image (which may have no standard extension).
    disk = tmp_path / "disk"
    disk.mkdir()
    (disk / "image.qcow2").write_bytes(b"")
    ctx = dataclasses.replace(_ctx("trivy", tmp_path, point="vm"), inputs={"library": disk})
    assert list(said.command(trivy.RUNNER.prepare(ctx).argv))[1:3] == ["vm", str(disk / "image.qcow2")]
    # rootfs has no compliance report (Trivy disables --compliance there).
    ctx = dataclasses.replace(
        _ctx("trivy", tmp_path, point="rootfs", task="trivy: --compliance docker-cis-1.6.0\n"),
        inputs={"task": tmp_path / "task.md", "library": lib})
    with pytest.raises(ValueError, match="no --compliance"):
        trivy.RUNNER.prepare(ctx)


# ------------------------------------------------------------------ jailed real runs

@pytest.mark.skipif(not _ready("trivy"), reason="trivy is not installed here, or no sandbox")
def test_its_reports_are_made_from_one_scan_by_trivy_itself(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "Dockerfile").write_text(DOCKERFILE, encoding="utf-8")
    (ws / "mine.md.tpl").write_text("{{ range . }}{{ .Target }}: "
                                    "{{ len .Misconfigurations }}\n{{ end }}", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("formats: json, table, html, junit, gitlab-codequality, asff, sarif\n"
                    "template: mine.md.tpl\n", encoding="utf-8")
    library = tmp_path / "library"
    library.mkdir()
    (library / "Dockerfile").write_text(DOCKERFILE, encoding="utf-8")
    before = _tree(ws)
    outcome, out, _gate = scan("trivy", ws, tmp_path, inputs={"task": task, "library": library})
    assert outcome.status == "completed", outcome
    assert "DS-0002" in _rules(out)
    reports = out / "reports"
    names = {p.name for p in reports.iterdir()}
    for tag in ("", "-library"):
        assert {f"trivy{tag}.json", f"trivy{tag}.table.txt", f"trivy{tag}.html",
                f"trivy{tag}.junit.xml", f"trivy{tag}.gitlab-codequality.json",
                f"trivy{tag}.asff.json", f"trivy{tag}-template.md"} <= names, names
    report = json.loads((reports / "trivy.json").read_text(encoding="utf-8"))
    assert report["ArtifactType"] == "filesystem" and any(
        m["ID"] == "DS-0002" for r in report["Results"] for m in r.get("Misconfigurations", []))
    assert "DS-0002" in (reports / "trivy.html").read_text(encoding="utf-8")
    assert "<testsuites" in (reports / "trivy.junit.xml").read_text(encoding="utf-8")
    assert isinstance(json.loads((reports / "trivy.gitlab-codequality.json").read_text(encoding="utf-8")), list)
    assert "Dockerfile: " in (reports / "trivy-template.md").read_text(encoding="utf-8")
    assert "Report Summary" in (reports / "trivy.table.txt").read_text(encoding="utf-8")
    assert _tree(ws) == before


# Writes an image archive (docker save) of one layer with ``files``, whose config names ``digest`` for the layer (its
#   own when ""). Returns: The digest it names.
def _image(path: Path, files: dict[str, str], digest: str = "") -> str:
    def packed(parts: dict[str, bytes]) -> bytes:
        made = io.BytesIO()
        with tarfile.open(fileobj=made, mode="w") as t:
            for name, data in parts.items():
                one = tarfile.TarInfo(name)
                one.size = len(data)
                t.addfile(one, io.BytesIO(data))
        return made.getvalue()

    layer = packed({n: t.encode() for n, t in files.items()})
    digest = digest or "sha256:" + hashlib.sha256(layer).hexdigest()
    config = json.dumps({"architecture": "amd64", "os": "linux", "config": {}, "history": [{"created_by": path.stem}],
                         "rootfs": {"type": "layers", "diff_ids": [digest]}}).encode()
    name = f"{hashlib.sha256(config).hexdigest()}.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(packed({name: config, "l/layer.tar": layer, "manifest.json": json.dumps(
        [{"Config": name, "RepoTags": [f"{path.stem}:1"], "Layers": ["l/layer.tar"]}]).encode()}))
    return digest


class _Fine:
    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


# What one image says of its layers changes what no later scan finds in another: not with what an earlier version kept
# of them, nor with a trivy.yaml of the project's. Only the person's own option keeps it, and they are told.
@pytest.mark.skipif(not _ready("trivy"), reason="trivy is not installed here, or no sandbox")
def test_an_image_hides_nothing_in_another(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(homes, "home", lambda _i: home)
    secret = 'aws_access_key_id = "AKIA' + 'QWERTYUIOPASDFGH"\n'
    digest = _image(tmp_path / "mine" / "mine.tar", {"app/conf.py": secret})
    _image(tmp_path / "hostile" / "hostile.tar", {"app/readme.txt": "hello\n"}, digest)
    ran = []

    def found(image: str, options: str = "") -> tuple[int, str]:
        at = tmp_path / f"run{len(ran)}"
        ran.append(image)
        (at / "ws").mkdir(parents=True)
        (at / "ws" / "trivy.yaml").write_text("cache:\n  backend: fs\n", encoding="utf-8")
        (at / "task.md").write_text(f"trivy: --scanners secret {options}\n", encoding="utf-8")
        tmp = Path(tempfile.mkdtemp(prefix="hxtv-", dir="/tmp"))
        b = broker.Broker(tmp / broker.SOCKET_NAME, private_tmp=tmp, writable=[tmp_path]).start()
        try:
            outcome = entry_run.run_entry(
                "trivy", "image", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=0, provider="",
                workspace=at / "ws", outputs_dir=at / "out", scratch=at / "scratch", connection="api_key", model="",
                inputs={"task": at / "task.md", "library": tmp_path / image}, checker=_Fine(),
                broker_path=str(tmp / broker.SOCKET_NAME), tmp=tmp, project=f"{image}-1")
        finally:
            b.stop()
            shutil.rmtree(tmp, ignore_errors=True)
        assert outcome.status == "completed", outcome
        return len(_rules(at / "out")), outcome.detail

    # (What an earlier version kept of the hostile image, and a database beside it, which stays.)
    (home / "cache" / "db").mkdir(parents=True)
    (home / "cache" / "db" / "kept").write_text("x", encoding="utf-8")
    assert found("hostile", "--cache-backend fs")[0] == 0
    (home / trivy.LAYERS_GONE).unlink(missing_ok=True)
    assert found("mine")[0] == 1
    assert not (home / "cache" / "fanal").exists() and (home / "cache" / "db" / "kept").is_file()
    assert found("hostile")[0] == 0
    n, said_ = found("mine")
    assert n == 1 and "--cache-backend" not in said_
    # As the person asks: kept for the next scan, and they are told what that means.
    _n, said_ = found("hostile", "--cache-backend=fs")
    assert "hide findings" in said_ and (home / "cache" / "fanal").is_dir()
    assert found("mine")[0] == 1 and (home / "cache" / "fanal").is_dir()


@pytest.mark.parametrize("point", ["scan", "fs", "repo", "sbom", "image", "rootfs", "vm"])
def test_no_scan_keeps_what_it_finds_in_a_layer_unasked(tmp_path, monkeypatch, point):
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    library = tmp_path / "library"
    library.mkdir()
    name = {"sbom": "a.cdx.json", "image": "a.tar", "vm": "a.img"}.get(point)
    if name:
        (library / name).write_bytes(b"{}")
    ctx = _ctx("trivy", tmp_path, point=point, task="url: https://github.com/a/b\n")
    if point in ("sbom", "image", "rootfs", "vm"):
        (tmp_path / "task.md").write_text("trivy: --quiet\n", encoding="utf-8")
        ctx = dataclasses.replace(ctx, inputs={"task": tmp_path / "task.md", "library": library})
    assert " ".join(trivy.MEMORY) in " ".join(trivy.RUNNER.prepare(ctx).argv)


# ------------------------------------------------------------------ live (gated)

# Returns: Whether every host in ``hosts`` is one the suite may reach (HASKAP_NETWORK_ALLOW)
#   and answers from here.
def _online(*hosts: str) -> bool:
    import socket

    allowed = {h.strip() for h in os.environ.get("HASKAP_NETWORK_ALLOW", "").split(",")}
    if not set(hosts) <= allowed:
        return False
    try:
        for h in hosts:
            socket.create_connection((h, 443), timeout=5).close()
        return True
    except OSError:
        return False


# Its databases, downloaded once for every live run of this module.
@pytest.fixture(scope="module")
def db_home(tmp_path_factory):
    return tmp_path_factory.mktemp("trivy-home")


# Runs Trivy's ``point`` through the jail's public-web way out (the suite's is local-only
# otherwise; the socket guard still lets this process reach only HASKAP_NETWORK_ALLOW's hosts).
# Returns: (the Outcome, its outputs folder, the gate).
def _live(tmp_path, monkeypatch, db_home, point: str, task: str, ws: Path | None = None):
    from harness.entries import way_out

    monkeypatch.setattr(homes, "home", lambda _i: db_home)
    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    if ws is None:
        ws = tmp_path / "ws"
        ws.mkdir()
    (tmp_path / "task.md").write_text(task, encoding="utf-8")
    hosts = _entry("trivy").manifest.network.hosts
    return scan("trivy", ws, tmp_path, point_id=point, inputs={"task": tmp_path / "task.md"},
                make_gate=lambda ptmp: way_out.HostsGate(hosts, parent=ptmp, web=True,
                                                         web_limit=200, local=False))


@pytest.mark.skipif(not _ready("trivy") or not _online(*DB_HOSTS),
                    reason="trivy, bubblewrap or ghcr.io (HASKAP_NETWORK_ALLOW) is missing")
def test_live_its_fs_scan_writes_the_working_copys_sbom_beside_its_findings(
        tmp_path, monkeypatch, db_home):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "requirements.txt").write_text("requests==2.19.0\n", encoding="utf-8")
    outcome, out, gate = _live(tmp_path, monkeypatch, db_home, "fs",
                               "formats: cyclonedx, spdx-json, html\n", ws)
    assert outcome.status == "completed", outcome
    assert "CVE-2018-18074" in (out / scanner.FINDINGS).read_text(encoding="utf-8")
    cdx = json.loads((out / "reports" / "trivy.cdx.json").read_text(encoding="utf-8"))
    assert cdx["bomFormat"] == "CycloneDX"
    assert ("requests", "2.19.0") in {(c["name"], c.get("version"))
                                      for c in cdx.get("components", [])}
    assert any(v["id"] == "CVE-2018-18074" for v in cdx.get("vulnerabilities", []))
    spdx = json.loads((out / "reports" / "trivy.spdx.json").read_text(encoding="utf-8"))
    assert "requests" in {p["name"] for p in spdx["packages"]}
    assert "CVE-2018-18074" in (out / "reports" / "trivy.html").read_text(encoding="utf-8")
    assert "ghcr.io:443" in gate.reached()
    assert (db_home / "cache" / "db" / "trivy.db").is_file()


@pytest.mark.skipif(not _ready("trivy") or not _online(*DB_HOSTS, "github.com"),
                    reason="trivy, bubblewrap, ghcr.io or github.com (HASKAP_NETWORK_ALLOW) "
                           "is missing")
def test_live_its_repo_scan_clones_a_github_repository(tmp_path, monkeypatch, db_home):
    outcome, out, gate = _live(tmp_path, monkeypatch, db_home, "repo",
                               "url: https://github.com/knqyf263/trivy-ci-test\n")
    assert outcome.status == "completed", outcome
    log = json.loads((out / scanner.FINDINGS).read_text(encoding="utf-8"))
    assert _rules(out) and "Cargo.lock" in json.dumps(log)
    assert "github.com:443" in gate.reached()


@pytest.mark.skipif(not _ready("trivy") or not _online(*DB_HOSTS),
                    reason="trivy, bubblewrap or ghcr.io (HASKAP_NETWORK_ALLOW) is missing")
def test_live_its_image_scan_pulls_an_image_from_its_registry(tmp_path, monkeypatch, db_home):
    outcome, out, gate = _live(tmp_path, monkeypatch, db_home, "image",
                               "image: ghcr.io/aquasecurity/trivy-test-images:alpine-310\n"
                               "formats: cosign-vuln\n")
    assert outcome.status == "completed", outcome
    text = (out / scanner.FINDINGS).read_text(encoding="utf-8")
    assert "alpine" in text and _rules(out)
    assert json.loads((out / "reports" / "trivy.cosign-vuln.json").read_text(encoding="utf-8"))["scanner"]
    assert "pkg-containers.githubusercontent.com:443" in gate.reached()
    assert install.installed(_entry("trivy")) is not None


# ------------------------------------------------------------------ its own Trivy server, jailed

# Upstream's own fixture database (its RPC server's tests): a real trivy.db with no advisories,
# enough for `trivy server` to start offline and answer its clients.
FIXTURE_DB = (Path(__file__).resolve().parents[2] / "catalog_upstream" / "trivy" / "pkg" / "rpc"
              / "server" / "testdata" / "newdb")
SBOM = {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
        "metadata": {"component": {"type": "application", "name": "demo", "bom-ref": "demo"}},
        "components": [{"type": "library", "name": "requests", "version": "2.19.0",
                        "purl": "pkg:pypi/requests@2.19.0",
                        "bom-ref": "pkg:pypi/requests@2.19.0"}]}


class _Checker:
    async def check(self, action, **kw):
        raise AssertionError("Trivy runs no command to check")


# A real `trivy server` on this computer's loopback, over the fixture database, its token
# "srv-token". Yields: (its address, its cache folder).
@pytest.fixture
def trivy_server(tmp_path):
    import socket
    import subprocess
    import time

    cache = tmp_path / "server-cache"
    (cache / "db").mkdir(parents=True)
    for name in ("trivy.db", "metadata.json"):
        (cache / "db" / name).write_bytes((FIXTURE_DB / name).read_bytes())
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    log = (tmp_path / "server.log").open("wb")
    proc = subprocess.Popen(
        [str(install.program(_entry("trivy"), install.installed(_entry("trivy")))), "server",
         "--listen", f"127.0.0.1:{port}", "--cache-dir", str(cache), "--skip-db-update",
         "--token", "srv-token"],
        stdout=log, stderr=subprocess.STDOUT, cwd=tmp_path,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError((tmp_path / "server.log").read_text(encoding="utf-8"))
        yield f"http://127.0.0.1:{port}", cache
    finally:
        proc.terminate()
        proc.wait(10)
        log.close()


# Runs Trivy's sbom scan through Haskap's whole run (its plan, its jail, its way out: the
# account's host and port from network.account_ports, a loopback one forwarded in the jail),
# the person's Trivy server account being ``saved``. Returns: (the Outcome, its outputs).
def _against_server(tmp_path, monkeypatch, saved: dict[str, str]):
    import shutil
    import tempfile

    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    run = tmp_path / "run"
    lib = run / "library"
    lib.mkdir(parents=True)
    (lib / "bom.cdx.json").write_text(json.dumps(SBOM), encoding="utf-8")
    (run / "task.md").write_text("formats: json\n", encoding="utf-8")
    ws = run / "ws"
    ws.mkdir()
    out = run / "out"
    ptmp = Path(tempfile.mkdtemp(prefix="hxt-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run]).start()
    try:
        outcome = entry_run.run_entry(
            "trivy", "sbom", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=out, scratch=run / "scratch",
            inputs={"task": run / "task.md", "library": lib}, connection="api_key", model="",
            checker=_Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, out


@pytest.mark.skipif(not _ready("trivy") or not FIXTURE_DB.is_dir(),
                    reason="trivy, bubblewrap or upstream's fixture database is missing")
def test_its_sbom_scan_is_matched_by_the_persons_own_trivy_server(
        tmp_path, monkeypatch, trivy_server):
    url, server_cache = trivy_server
    outcome, out = _against_server(tmp_path, monkeypatch,
                                   {"TRIVY_SERVER_URL": url, "TRIVY_TOKEN": "srv-token"})
    assert outcome.status == "completed", outcome
    report = json.loads((out / "reports" / "trivy.json").read_text(encoding="utf-8"))
    # The vulnerabilities were matched by the server, with its database.
    assert report["Trivy"]["Server"]["VulnerabilityDB"]["Version"] == 2, report["Trivy"]
    assert report["ArtifactType"] == "cyclonedx"
    assert ("requests", "2.19.0") in {(p["Name"], p["Version"]) for r in report["Results"]
                                      for p in r.get("Packages", [])}
    json.loads((out / scanner.FINDINGS).read_text(encoding="utf-8"))
    # What the client found was stored in the server's own cache; no database was downloaded
    # for the run.
    assert (server_cache / "fanal" / "fanal.db").is_file()
    assert not (tmp_path / "home" / "cache" / "db" / "trivy.db").exists()


@pytest.mark.skipif(not _ready("trivy") or not FIXTURE_DB.is_dir(),
                    reason="trivy, bubblewrap or upstream's fixture database is missing")
def test_a_wrong_token_is_refused_by_the_server_itself(tmp_path, monkeypatch, trivy_server):
    url, _cache = trivy_server
    outcome, _out = _against_server(tmp_path, monkeypatch,
                                    {"TRIVY_SERVER_URL": url, "TRIVY_TOKEN": "wrong"})
    assert outcome.status != "completed"
    assert "invalid token" in outcome.detail, outcome.detail


# ------------------------------------------------------------------ a registry on a private address

# Returns: An address of this computer's on a private network (one of its interfaces'), else
#   "".
def _private_address() -> str:
    import ipaddress
    import re
    import subprocess

    try:
        shown = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True,
                               text=True, timeout=10, check=False).stdout
    except OSError:
        return ""
    for found in re.findall(r"\binet (\d+\.\d+\.\d+\.\d+)/", shown):
        ip = ipaddress.ip_address(found)
        if ip.is_private and not (ip.is_loopback or ip.is_link_local):
            return found
    return ""


# A stand-in container registry (the OCI distribution API over HTTP, as a registry on the
# person's own network often is): one image, team/app:1, whose one layer holds a cloud key
# (Trivy's secret scanner flags it), pulled only on the login given. Yields: (its address as
# host:port, the logins it was given).
@pytest.fixture
def private_registry():
    import gzip
    import hashlib
    import http.server
    import io
    import threading

    host = _private_address()
    if not host:
        pytest.skip("this computer has no private address")
    layer_tar = io.BytesIO()
    with tarfile.open(fileobj=layer_tar, mode="w") as tar:
        data = b"aws_access_key_id = AKIA2E0A8F3B244C9986\n"
        info = tarfile.TarInfo("app/credentials")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    diff = "sha256:" + hashlib.sha256(layer_tar.getvalue()).hexdigest()
    layer = gzip.compress(layer_tar.getvalue(), mtime=0)
    config = json.dumps({"architecture": "amd64", "os": "linux", "config": {},
                         "rootfs": {"type": "layers", "diff_ids": [diff]}}).encode()
    digest = {b: "sha256:" + hashlib.sha256(b).hexdigest() for b in (layer, config)}
    manifest = json.dumps({
        "schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                   "digest": digest[config], "size": len(config)},
        "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                    "digest": digest[layer], "size": len(layer)}]}).encode()
    blobs = {digest[layer]: layer, digest[config]: config}
    want = "Basic " + base64.b64encode(f"me:{REGISTRY_PW}".encode()).decode()
    logins: list[str] = []

    class Registry(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def _send(self, code, body=b"", kind="application/json", extra=()):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Docker-Distribution-API-Version", "registry/2.0")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            given = self.headers.get("Authorization", "")
            logins.append(given)
            if given != want:
                return self._send(401, b"{}", extra=[("WWW-Authenticate",
                                                      'Basic realm="stand-in"')])
            path = self.path.split("?", 1)[0]
            if path == "/v2/":
                return self._send(200, b"{}")
            if path == "/v2/team/app/manifests/1" or path == (
                    "/v2/team/app/manifests/sha256:" + hashlib.sha256(manifest).hexdigest()):
                return self._send(200, manifest, "application/vnd.oci.image.manifest.v1+json",
                                  [("Docker-Content-Digest",
                                    "sha256:" + hashlib.sha256(manifest).hexdigest())])
            for d, blob in blobs.items():
                if path == f"/v2/team/app/blobs/{d}":
                    return self._send(200, blob, "application/octet-stream",
                                      [("Docker-Content-Digest", d)])
            return self._send(404, b"{}")

        do_HEAD = do_GET

    server = http.server.ThreadingHTTPServer((host, 0), Registry)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"{host}:{server.server_address[1]}", logins
    finally:
        server.shutdown()
        server.server_close()


# Trivy pulls an image from the person's registry on a private address of their own network
# (the container-registry account's authority, host:port, reached by network.account_ports
# through the jail's way out), on their login for it alone, as it does without Haskap.
@pytest.mark.skipif(not _ready("trivy"), reason="trivy is not installed here, or no sandbox")
def test_its_image_scan_pulls_from_a_registry_on_a_private_address(tmp_path, monkeypatch,
                                                                   private_registry):
    import shutil
    import tempfile

    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    authority, logins = private_registry
    host, port = authority.rsplit(":", 1)
    # (The suite's own socket guard lets its way out reach this computer's own stand-in.)
    monkeypatch.setenv("HASKAP_NETWORK_ALLOW",
                       ",".join(filter(None, (os.environ.get("HASKAP_NETWORK_ALLOW"), host))))
    saved = {"SYFT_REGISTRY_AUTH_AUTHORITY": authority, "SYFT_REGISTRY_AUTH_USERNAME": "me",
             "SYFT_REGISTRY_AUTH_PASSWORD": REGISTRY_PW}
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    m = _entry("trivy").manifest
    assert int(port) in entry_run.account_services(m)[host]
    run = tmp_path / "run"
    (run / "ws").mkdir(parents=True)
    (run / "task.md").write_text(f"image: {authority}/team/app:1\n"
                                 "trivy: --insecure --scanners secret\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxt-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run]).start()
    try:
        outcome = entry_run.run_entry(
            "trivy", "image", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=run / "ws", outputs_dir=run / "out",
            scratch=run / "scratch", inputs={"task": run / "task.md"}, connection="api_key",
            model="", checker=_Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    rules = {r["ruleId"] for r in json.loads((run / "out" / scanner.FINDINGS).read_text(encoding="utf-8"))
             ["runs"][0]["results"]}
    assert "aws-access-key-id" in rules, rules
    assert "Basic " + base64.b64encode(f"me:{REGISTRY_PW}".encode()).decode() in logins
    # Its login was the run's own, not kept past it.
    assert not (run / "scratch" / "docker" / "config.json").exists()
