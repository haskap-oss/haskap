# adapters/trivy_adapter/runner.py
# Purpose: How Haskap starts Trivy as a catalog entry (its project's own pinned release build,
#   unmodified) and reads how it ended. Everything is set through its documented options, no
#   version check, no telemetry, findings written as SARIF 2.1.0 by Trivy itself, exit status 0
#   meaning the scan ran, findings or not (--exit-code 0):
#   * "scan": `trivy config` (the misconfiguration scan) over the working copy, with the checks
#     bundle embedded in the binary (--skip-check-update: nothing is downloaded);
#   * "fs": `trivy fs` over the working copy: its vulnerability scan of every lockfile and
#     manifest it reads, its secret scan, and its misconfiguration and licence scans when the
#     task's "trivy:" line names them (--scanners vuln,secret,misconfig,license); its
#     vulnerability databases (trivy-db, trivy-java-db) downloaded from GitHub's registry
#     (ghcr.io) into the home Haskap keeps for it (harness.entries.homes), so a later run
#     reuses them as Trivy's own cache does;
#   * "repo": `trivy repo <url>` on a remote git repository the task's "url:" line names
#     (https://github.com/<owner>/<repo>, any git host on the web), cloned by Trivy itself
#     through the jail's public-web way out; --branch, --tag or --commit from its "trivy:" line;
#     a private GitHub repository on the person's GitHub account (GITHUB_TOKEN, given only for
#     github.com);
#   * "sbom": `trivy sbom` on an SBOM from the person's Library (CycloneDX or SPDX): the
#     vulnerabilities of the packages it lists;
#   * "image": `trivy image` on a container image: an archive from the person's Library (docker
#     save, an OCI layout: --input), or the image the task's "image:" line names, pulled by
#     Trivy from its registry (Docker Hub, ghcr.io, quay.io, mcr.microsoft.com, any registry on
#     the web) through the jail's public-web way out; a private image on the person's registry
#     login (the container-registry account, written as a Docker config.json of the run's own
#     for that registry alone: DOCKER_CONFIG), or on their GitHub account for ghcr.io;
#   * "rootfs": `trivy rootfs` on an unpacked root filesystem (a folder from the person's
#     Library), and "vm": `trivy vm` on a virtual machine disk image (a file from the Library),
#     each for the packages' known vulnerabilities and its secrets. Or, for vm, the machine image
#     or disk snapshot in the person's AWS account the task's "ami:" or "ebs:" line names, read
#     block by block from AWS (trivy vm ami:<id>, ebs:<id>) on their AWS account's keys;
#   * "k8s": `trivy k8s` on the person's Kubernetes cluster (adapters/trivy_adapter/cluster.py);
#   * "plugin": `trivy plugin run` with the plugin the task's "plugin:" line names, from Trivy's
#     plugin index or an address, or a scan whose report that plugin is given (plugin_plan).
#   Its fs, repo, sbom, image, rootfs and vm scans run in Trivy's client mode when the person connected
#   their own Trivy server (the trivy-server account: `trivy server`, on this computer or
#   their network or the web): Trivy is given its address as TRIVY_SERVER and its token, token
#   header and other headers as TRIVY_TOKEN, TRIVY_TOKEN_HEADER and TRIVY_CUSTOM_HEADERS (its
#   own variables for --server, --token, --token-header and --custom-headers, so the token is
#   never on its command line), and its jail reaches that server's host on its port alone
#   (manifest network.account_ports); the vulnerabilities are then matched by the server's
#   database, none downloaded for the run, while its misconfiguration and secret scans stay
#   on the client, as Trivy's client mode does. A "server: off" line scans without it for
#   that run. Its config scan has no client mode.
#   The task's "formats:" line adds Trivy's other reports beside its findings, in reports/:
#   its formats (json, table, cyclonedx, spdx, spdx-json, github, cosign-vuln) and its bundled
#   templates (html, junit, gitlab, gitlab-codequality, asff: the release's contrib/*.tpl), and
#   a "template:" line a template of the person's own (a file in the working copy). The scan
#   then runs once with its JSON report and each report is made from it by `trivy convert`
#   (shim/haskap_trivy_reports.py), as Trivy's documentation does it. A "trivy: --compliance
#   <spec>" line adds Trivy's compliance report (docker-cis, k8s-cis, aws-cis, or @custom): a
#   pass of its own writes it (JSON, and table where formats: table asks), since Trivy writes
#   a compliance report only as JSON or table and trivy convert cannot turn it into the SARIF
#   findings; the findings come from a plain scan beside it. Its table-render options
#   (--table-mode, --dependency-tree, --list-all-pkgs, --show-suppressed) are taken off the
#   scan and given to the table report's convert, since Trivy refuses --table-mode on any
#   other format.
#   In a person's own run the working copy's own trivy.yaml and .trivyignore are read as Trivy
#   reads them, and the task's "trivy:" lines give its other options (--severity,
#   --skip-dirs, --skip-files, --helm-values, --tf-vars, --compliance, --include-non-failures,
#   --ignore-unfixed, --pkg-types, --platform...). Acting as a check (RunContext.as_check) the
#   working copy cannot loosen the scan: Trivy's configuration file and ignore file are turned
#   off (--config "" and --ignorefile ""; it starts in the scratch, so no trivy.yaml is found
#   there either), so a trivy.yaml, .trivyignore or .trivyignore.yaml it holds is never read.
#   What a scan finds in each layer of an image is kept in memory, for that scan alone
#   (--cache-backend memory, for every command, as Trivy itself has it for its fs scan): Trivy's own
#   default for an image, a repository, a disk or a cluster keeps it in its cache by the digest the
#   image itself names for the layer, which it does not check, so one image could have another's
#   findings left out of every later scan. The task's "trivy: --cache-backend" line is followed
#   still, and one that keeps it for later scans is told that (shared_cache).
# Used by: harness.entries.run (loaded from this file as RUNNER), adapters/syft_adapter/runner.py
#   (library_file, registry_login, image_ref).

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import re
from pathlib import Path

from adapters._shared import said, scanner
from adapters.trivy_adapter import cluster
from harness.entries.contract import Outcome
from harness.runtime import anchored

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_trivy_reports.py"
# The system's python3, which runs the shim (standard library only); the broker allows a
# command from the system's binaries.
PYTHON = "/usr/bin/python3"
# Its vulnerability databases, from GitHub's registry (Trivy's own second source of each).
DB = "ghcr.io/aquasecurity/trivy-db:2"
JAVA_DB = "ghcr.io/aquasecurity/trivy-java-db:1"
CHECKS = "ghcr.io/aquasecurity/trivy-checks:1"
# Its options the task may not give: the run's report and the databases' sources (and the
# credentials, which come from the person's accounts); and, acting as a check, what would read
# the working copy's configuration or leave findings out.
REFUSED = ("--format", "-f", "--output", "-o", "--exit-code", "--cache-dir",
           "--db-repository", "--java-db-repository", "--checks-bundle-repository",
           "--template", "-t", "--server", "--token", "--custom-headers", "--registry-token",
           "--username", "--password", "--input")
# Where a scan keeps what it finds in each layer of an image: for itself alone (see above).
MEMORY = ("--cache-backend", "memory")
# Haskap's note in the home that the layers earlier versions kept are deleted.
LAYERS_GONE = "haskap-layers-deleted"
CHECK_REFUSED = ("--config", "-c", "--ignorefile", "--ignore-policy", "--skip-dirs",
                 "--skip-files", "--severity", "-s", "--ignore-unfixed", "--include-non-failures",
                 "--skip-check-update", "--skip-db-update", "--offline-scan", "--scanners",
                 "--ignored-licenses", "--pkg-types", "--misconfig-scanners")
# Report-rendering options a trivy: line may give that the scan command itself cannot take:
# Trivy refuses --table-mode on any format but table, and --dependency-tree only renders in a
# table, so these move off the scan onto the table report's `trivy convert` (the shim's
# --table-option); --list-all-pkgs and --show-suppressed stay on the scan (they fill its JSON
# report) and are given to the table convert too (split_options).
TABLE_RENDER = ("--table-mode", "--dependency-tree")
REPORT_WIDE = ("--list-all-pkgs", "--show-suppressed")
# Where a --compliance report cannot be had: rootfs disables it (pkg/commands/app.go).
NO_COMPLIANCE = ("rootfs",)
# A machine image or disk snapshot's id, and an AWS region's name.
AWS_ID = {"ami": re.compile(r"ami-[0-9a-f]{8,32}"), "ebs": re.compile(r"snap-[0-9a-f]{8,32}")}
AWS_REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-\d")
# A plugin as Trivy takes it: a name in its index or an address, with a version or not.
PLUGIN = re.compile(r"(https?://)?[A-Za-z0-9][A-Za-z0-9._/:?=&%~+-]*(@[A-Za-z0-9._+-]+)?")
PLUGIN_SHIM = HERE / "shim" / "haskap_trivy_plugin.py"
# The Library's files each of its entry points takes.
SBOM_SUFFIXES = (".json", ".xml", ".spdx", ".cdx")
IMAGE_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".oci")
# Its other reports a formats: line may ask for, in the outputs' reports/ folder:
# {name: (its --format, its bundled template in contrib/ or "", the file's extension)}.
REPORTS = "reports"
FORMATS = {
    "json": ("json", "", "json"),
    "table": ("table", "", "table.txt"),
    "cyclonedx": ("cyclonedx", "", "cdx.json"),
    "spdx": ("spdx", "", "spdx"),
    "spdx-json": ("spdx-json", "", "spdx.json"),
    "github": ("github", "", "github.json"),
    "cosign-vuln": ("cosign-vuln", "", "cosign-vuln.json"),
    "html": ("template", "html.tpl", "html"),
    "junit": ("template", "junit.tpl", "junit.xml"),
    "gitlab": ("template", "gitlab.tpl", "gitlab.json"),
    "gitlab-codequality": ("template", "gitlab-codequality.tpl", "gitlab-codequality.json"),
    "asff": ("template", "asff.tpl", "asff.json"),
}
# The scanners each entry point runs unless the task names others (its table's columns).
SCANNERS = {"scan": "misconfig", "sbom": "vuln", "k8s": "vuln,misconfig,secret,rbac"}
# A remote repository's address: https:// (or http://), or a host and path Trivy reads as
# https://; and an image's name ([registry/]repository[:tag][@digest]).
REPO_URL = re.compile(r"^(?:https?://)?[A-Za-z0-9][A-Za-z0-9.-]*(?::\d+)?/[^\s]+$")
IMAGE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]*$")
# The entry points that have Trivy's client mode (its config command has none), and the
# variables its Trivy server account gives beside its address (Trivy's own names).
SERVER_POINTS = ("fs", "repo", "sbom", "image", "rootfs", "vm")
SERVER_VARS = ("TRIVY_TOKEN", "TRIVY_TOKEN_HEADER", "TRIVY_CUSTOM_HEADERS")
# Docker Hub's names for itself, and the key its logins are kept under in a Docker
# config.json (go-containerregistry's authn.DefaultAuthKey).
DOCKER_HUB = ("docker.io", "index.docker.io", "registry-1.docker.io", "hub.docker.com")
DOCKER_HUB_KEY = "https://index.docker.io/v1/"


# Returns: The one file of the person's Library its sbom or image entry point scans.
# Errors: ValueError when the Library gives none of that kind, or several.
def library_file(ctx, suffixes: tuple[str, ...], what: str) -> Path:
    library = (getattr(ctx, "inputs", None) or {}).get("library")
    if library is None:
        raise ValueError(f"give {what} from your Library to scan")
    lib = Path(library)
    found = [lib] if lib.is_file() else sorted(
        p for p in lib.rglob("*") if p.is_file() and not p.is_symlink()
        and p.name.lower().endswith(suffixes))
    if len(found) != 1:
        raise ValueError(f"Trivy scans one {what}; {len(found) or 'none'} given")
    return found[0]


# Returns: The folder of the person's Library its rootfs entry point scans (an unpacked root
#   filesystem, `trivy rootfs <dir>`).
# Errors: ValueError when the Library gives no folder.
def library_dir(ctx) -> Path:
    library = (getattr(ctx, "inputs", None) or {}).get("library")
    if library is None or not Path(library).is_dir():
        raise ValueError("give an unpacked root filesystem folder from your Library to scan")
    return Path(library)


# Returns: The one disk image of the person's Library its vm entry point scans (`trivy vm
#   <image>`: a disk image file, which may have no standard extension, so the Library's one
#   regular file is taken).
# Errors: ValueError when the Library gives none, or several files.
def library_disk(ctx) -> Path:
    library = (getattr(ctx, "inputs", None) or {}).get("library")
    if library is None:
        raise ValueError("give a VM disk image from your Library to scan")
    lib = Path(library)
    if lib.is_file():
        return lib
    found = sorted(p for p in lib.rglob("*") if p.is_file() and not p.is_symlink())
    if len(found) != 1:
        raise ValueError(f"Trivy's vm scan takes one disk image; {len(found) or 'none'} given")
    return found[0]


# Returns: Whether the scan keeps what it finds in each layer in the cache of the entry's home, for later scans: only
#   as its ``options`` say (--cache-backend fs).
def shared_cache(options: list[str]) -> bool:
    asked = MEMORY[1]
    for i, a in enumerate(options):
        if a.split("=", 1)[0] == MEMORY[0]:
            asked = a.split("=", 1)[1] if "=" in a else options[i + 1] if i + 1 < len(options) else ""
    return asked in ("fs", "")


# Returns: The folder of its cache in the home Haskap keeps for it: its databases, kept across runs. What earlier
#   versions had every scan keep there of the images' layers (Trivy's fanal/) is deleted once: an image could have
#   written in it what it liked, and Trivy finds it again.
def kept_cache(ctx) -> Path:
    from harness.entries import homes

    home = homes.home(ctx.entry.id)
    cache = anchored.folder(home, "cache")
    # (On Windows not while another scan has it open: the next one does it.)
    with contextlib.suppress(OSError):
        if anchored.read_bytes(home, LAYERS_GONE) is None:
            anchored.remove(home, "cache/fanal")
            anchored.put_bytes(home, LAYERS_GONE, b"")
    return cache


# Returns: (the scan's own options, the options only a table report takes, the --compliance
#   spec or "") split out of a trivy: line's ``options``: --compliance (its report is JSON or
#   table, never SARIF, so a separate pass writes it: reports); --table-mode and
#   --dependency-tree (only a table convert takes them, --table-mode an error on any other
#   format), moved to the table report's convert; --list-all-pkgs and --show-suppressed, kept
#   on the scan (they fill its JSON report) and given to the table convert too.
def split_options(options: list[str]) -> tuple[list[str], list[str], str]:
    scan: list[str] = []
    table: list[str] = []
    compliance = ""
    i = 0
    while i < len(options):
        a = options[i]
        flag = a.split("=", 1)[0]
        has_eq = "=" in a
        if flag in ("--compliance", "--table-mode"):
            value = a.split("=", 1)[1] if has_eq else (
                options[i + 1] if i + 1 < len(options) else "")
            if not has_eq and i + 1 < len(options):
                i += 1
            if flag == "--compliance":
                compliance = value
            else:
                table += [a] if has_eq else [a, value]
        elif flag == "--dependency-tree":
            table.append(a)
        elif flag in REPORT_WIDE:
            scan.append(a)
            table.append(a)
        else:
            scan.append(a)
        i += 1
    return scan, table, compliance


# Returns: (what `trivy vm` scans, its --aws-region option, the environment that signs it in) for
#   the machine image or disk snapshot in the person's AWS account the task's "ami:" or "ebs:" line
#   names, in the region of its "region:" line, else their account's, else us-east-1; None when it
#   names none.
# Errors: ValueError for one that is not an image's or snapshot's id, a region that is not one, or
#   no connected AWS account.
def aws_disk(ctx, text: str) -> tuple[str, list[str], dict[str, str]] | None:
    from harness.entries import accounts

    named = [(kind, task_line(text, kind)) for kind in AWS_ID if task_line(text, kind)]
    if not named:
        return None
    if len(named) > 1:
        raise ValueError("Trivy's vm scan takes one machine image or disk snapshot: an ami: or an "
                         "ebs: line")
    kind, given = named[0]
    given = given.removeprefix(f"{kind}:")
    if not AWS_ID[kind].fullmatch(given):
        raise ValueError(f"{given!r} is not a machine image's id (ami-...)" if kind == "ami"
                         else f"{given!r} is not a disk snapshot's id (snap-...)")
    saved = accounts.env_for(ctx.entry.manifest)
    if not saved.get("AWS_ACCESS_KEY_ID"):
        raise ValueError("a machine image or snapshot in AWS needs your AWS account: connect it on "
                         "Trivy's page")
    region = task_line(text, "region") or saved.get("AWS_REGION", "") or "us-east-1"
    if not AWS_REGION.fullmatch(region):
        raise ValueError(f"{region!r} is not an AWS region (us-east-1)")
    return f"{kind}:{given}", ["--aws-region", region], {
        k: saved[k] for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")
        if saved.get(k)}


# Returns: The text of the run's task ("" when it has none).
def task_text(ctx) -> str:
    task = (getattr(ctx, "inputs", None) or {}).get("task")
    return Path(task).read_text(encoding="utf-8", errors="replace") if task is not None else ""


# Returns: The value of the task's first "<name>:" line, or "".
def task_line(text: str, *names: str) -> str:
    m = re.search(rf"^\s*(?:{'|'.join(map(re.escape, names))})\s*:[ \t]*(\S.*?)[ \t]*$", text,
                  re.MULTILINE | re.IGNORECASE)
    return m.group(1) if m else ""


# Returns: The remote repository the task's "url:" (or "repo:") line names.
# Errors: ValueError when it names none, or one that is not a git address on the web
#   (an ssh address: its jail reaches the web on ports 80 and 443 only).
def repo_url(text: str) -> str:
    url = task_line(text, "url", "repo", "repository")
    if not url:
        raise ValueError("Trivy's repo scan needs the repository's address (a url: line, "
                         "https://github.com/<owner>/<repo>)")
    if not REPO_URL.match(url) or url.startswith("-"):
        raise ValueError(f"{url!r} is not a repository's https:// address (an ssh address "
                         "cannot be reached; give its https:// one)")
    return url


# Returns: The image the task's "image:" line names ("" for none).
# Errors: ValueError for one that is not an image's name.
def image_ref(text: str) -> str:
    ref = task_line(text, "image")
    if ref and (not IMAGE_REF.match(ref) or "//" in ref):
        raise ValueError(f"{ref!r} is not an image's name ([registry/]repository[:tag]"
                         "[@digest])")
    return ref


# Returns: The registry an image name pulls from (Docker Hub's for a name with none), as
#   go-containerregistry reads it: its first part when it has a dot or a port or is
#   localhost.
def registry_of(ref: str) -> str:
    first, _, rest = ref.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        return first.lower()
    return "index.docker.io"


# Returns: The environment that gives a pull from ``registry`` the person's own login: their
#   container-registry account written as a Docker config.json of the run's own (mode 0600,
#   in the scratch: DOCKER_CONFIG, read by Trivy's and Syft's registry clients for that
#   registry alone), and their GitHub token for ghcr.io (GITHUB_TOKEN, which Trivy's GitHub
#   keychain reads); {} when neither is connected. ``registry`` "": every registry these are for
#   (a cluster's images, wherever each is).
def registry_login(ctx, registry: str) -> dict[str, str]:
    import base64
    import json
    import os

    from harness.entries import accounts

    saved = accounts.env_for(ctx.entry.manifest)
    env: dict[str, str] = {}
    authority = saved.get("SYFT_REGISTRY_AUTH_AUTHORITY", "").strip().lower()
    authority = re.sub(r"^https?://", "", authority).rstrip("/")
    if authority in DOCKER_HUB:
        authority = "index.docker.io"
    user = saved.get("SYFT_REGISTRY_AUTH_USERNAME", "")
    password = saved.get("SYFT_REGISTRY_AUTH_PASSWORD", "")
    if authority and registry in (authority, "") and user and password:
        folder = ctx.scratch / "docker"
        folder.mkdir(parents=True, exist_ok=True)
        key = DOCKER_HUB_KEY if authority == "index.docker.io" else authority
        login = base64.b64encode(f"{user}:{password}".encode()).decode()
        path = folder / "config.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"auths": {key: {"auth": login}}}, f)
        env["DOCKER_CONFIG"] = str(folder)
    if registry in ("ghcr.io", "") and saved.get("GH_TOKEN"):
        env["GITHUB_TOKEN"] = saved["GH_TOKEN"]
    return env


# Returns: The environment that runs Trivy's ``point`` scan in its client mode against the
#   person's own Trivy server (their trivy-server account): TRIVY_SERVER, its address, and
#   TRIVY_TOKEN, TRIVY_TOKEN_HEADER and TRIVY_CUSTOM_HEADERS where the account gives them; {}
#   when none is connected, for its config scan, or when the task's "server:" line says off.
# Errors: ValueError for a server: line that is neither on nor off, one that asks for a server
#   none is connected for, or an address Trivy's client cannot use (http:// or https://, a
#   host, no login in it).
def server_env(ctx, point: str, text: str) -> dict[str, str]:
    from urllib.parse import urlsplit

    from harness.entries import accounts

    asked = task_line(text, "server").strip().lower()
    if asked and asked not in ("on", "yes", "true", "off", "no", "none", "false"):
        raise ValueError("a server: line says on or off; the server's address comes from "
                         "your Trivy server account")
    if asked in ("off", "no", "none", "false"):
        return {}
    if point not in SERVER_POINTS:
        if asked:
            raise ValueError("Trivy's config scan has no client mode (its fs, repo, sbom and "
                             "image scans do)")
        return {}
    saved = accounts.env_for(ctx.entry.manifest)
    url = saved.get("TRIVY_SERVER_URL", "").strip()
    if not url:
        if asked:
            raise ValueError("connect your Trivy server (its address and token) to scan "
                             "against it")
        return {}
    try:
        u = urlsplit(url)
        _ = u.port  # (a port out of range raises here)
    except ValueError:
        u = None
    if u is None or u.scheme not in ("http", "https") or not u.hostname or "@" in u.netloc:
        raise ValueError("your Trivy server's address is not one Trivy's client can use "
                         "(http://host:port or https://host, with no login in it)")
    return {"TRIVY_SERVER": url, **{k: saved[k] for k in SERVER_VARS if saved.get(k)}}


# Returns: The reports the task's "formats:" and "template:" lines ask for, each as the shim's
#   --each value (FORMAT|TEMPLATE|SCANNERS|PATH, "{tag}" in PATH for a run of each target),
#   whether its JSON report is one of them, and the format names asked for; ([], False, [])
#   for none.
# Errors: ValueError for a format Trivy does not write, or a template that is not a file of
#   the working copy.
def reports(ctx, point: str, options: list[str], text: str) -> tuple[list[str], bool, list[str]]:
    line = task_line(text, "formats", "format")
    names = [f.strip().lower() for f in line.split(",") if f.strip()]
    known = {*FORMATS, *(cluster.NATIVE if point == "k8s" else ())}
    bad = [n for n in names if n not in known and n != "sarif"]
    if bad:
        raise ValueError(f"Trivy writes no report {', '.join(bad)} ("
                         + ", ".join(sorted(known)) + ")")
    folder = ctx.outputs_dir / REPORTS
    contrib = ctx.install_dir / "contrib"
    scanners = next((a.split("=", 1)[1] for a in options if a.startswith("--scanners=")), "")
    if not scanners and "--scanners" in options[:-1]:
        scanners = options[options.index("--scanners") + 1]
    scanners = scanners or SCANNERS.get(point, "vuln,secret")
    each = []
    for n in dict.fromkeys(names):
        if n in ("sarif", "json", *(cluster.NATIVE if point == "k8s" else ())):
            continue
        fmt, template, ext = FORMATS[n]
        each.append("|".join((fmt, str(contrib / template) if template else "",
                              scanners.replace("rbac", "misconfig") if fmt == "table" else "",
                              str(folder / f"trivy{{tag}}.{ext}"))))
    own = task_line(text, "template")
    if own:
        ws = Path(ctx.workspace).resolve()
        path = (ws / own).resolve()
        if not path.is_relative_to(ws) or not path.is_file():
            raise ValueError(f"the template {own!r} is not a file of the working copy")
        stem = path.name.removesuffix(".tpl")
        ext = stem.rsplit(".", 1)[1] if "." in stem else "txt"
        each.append("|".join(("template", str(path), "",
                              str(folder / f"trivy{{tag}}-template.{ext}"))))
    if each or set(names) - {"sarif"}:
        folder.mkdir(parents=True, exist_ok=True)
    return each, "json" in names, names


class _Runner:

    # Returns: The scan's command written to ``out`` (its SARIF findings): itself with
    #   --format sarif when no report, table option or compliance report is asked for; else the
    #   shim around it, which runs it with its JSON report and converts that into the findings
    #   and each report, applies ``table_options`` to the table report's convert, and, for a
    #   ``compliance`` (spec, json path, table path), runs a separate pass for the compliance
    #   report (JSON always, table when a path is given), which Trivy writes only as JSON or
    #   table and `trivy convert` cannot read, so it is never made SARIF.
    def _wrap(self, ctx, command: list[str], out: str, each: list[str], json_report: bool,
              controls: list[str], table_options: list[str],
              compliance: tuple[str, str, str]) -> list[str]:
        spec = compliance[0]
        cluster_scan = getattr(getattr(ctx, "entry_point", None), "id", "") == "k8s"
        if not each and not json_report and not spec and not cluster_scan:
            return [*command, "--format", "sarif", "--output", out]
        report = (ctx.outputs_dir / REPORTS / "trivy{tag}.json" if json_report
                  else ctx.scratch / "trivy-report{tag}.json")
        convert = [*controls, "--quiet"]
        comp = ["--compliance", spec, "--compliance-json", compliance[1],
                *(("--compliance-table", compliance[2]) if compliance[2] else ())] if spec else []
        return [PYTHON, "-I", str(SHIM), "--trivy", str(scanner.program(ctx)),
                "--report", str(report), "--sarif", out,
                *(a for c in convert for a in ("--convert-option", c)),
                *(a for t in table_options for a in ("--table-option", t)),
                *comp,
                *(a for e in each for a in ("--each", e)),
                "--", *command, "--format", "json", "--output", str(report)]

    def prepare(self, ctx):
        point = getattr(getattr(ctx, "entry_point", None), "id", "scan")
        if point == "plugin":
            return self._plugin(ctx)
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "trivy", REFUSED + (() if own else CHECK_REFUSED))
        # The scan's options, the table report's render options, and a --compliance spec, each
        # given its own place.
        options, table_options, compliance_spec = split_options(options)
        text = task_text(ctx)
        each, json_report, names = reports(ctx, point, options, text)
        cluster_run = cluster.plan(ctx, text, options, names) if point == "k8s" else None
        if any(a.split("=", 1)[0] in TABLE_RENDER for a in table_options) and "table" not in names:
            raise ValueError("--table-mode and --dependency-tree render the table report; add a "
                             "formats: table line to get them")
        folder = ctx.outputs_dir / REPORTS
        compliance = ("", "", "")
        if compliance_spec:
            if point in NO_COMPLIANCE:
                raise ValueError(f"Trivy's {point} scan has no --compliance report")
            folder.mkdir(parents=True, exist_ok=True)
            compliance = (compliance_spec, str(folder / "trivy{tag}-compliance.json"),
                          str(folder / "trivy{tag}-compliance.table.txt") if "table" in names
                          else "")
        controls = [] if own else ["--config", "", "--ignorefile", ""]
        # Its scan of configuration files is seconds; the others print what they are at (their
        # database's download, the scan, the look-up: its INFO lines), with no progress bar.
        common = [*controls, *MEMORY, "--skip-version-check", "--disable-telemetry",
                  "--quiet" if point == "scan" else "--no-progress",
                  "--timeout", "25m", "--exit-code", "0", *options]
        chdir = ctx.workspace if own else ctx.scratch
        findings = str(ctx.outputs_dir / scanner.FINDINGS)
        ro: tuple[Path, ...] = (SHIM,) if each or json_report or compliance_spec else ()
        if point == "scan":
            cache = ctx.scratch / "cache"
            cache.mkdir(parents=True, exist_ok=True)
            # The working copy, and the person's Library files when given (one target a run of
            # its: each scanned in turn, their SARIF runs in one log).
            command = [str(scanner.program(ctx)), "config", "{target}", "--cache-dir",
                       str(cache), "--skip-check-update", *common]
            # (Its config command has no client mode; a server: on line is refused there.)
            server_env(ctx, point, text)
            argv, more = scanner.each_target(
                ctx, self._wrap(ctx, command, "{out}", each, json_report, controls,
                                table_options, compliance),
                sarif=Path(findings))
            return said.plan(scanner.plan(ctx, argv, scanner.env(ctx), ro=(*ro, *more),
                                          chdir=chdir), ["Trivy finds your configuration files"],
                             ["Trivy ran its checks on them", "Trivy wrote its findings"])
        cache = kept_cache(ctx)
        # (Its sbom command scans no misconfigurations, so it has no checks bundle option.)
        sources = ["--cache-dir", str(cache), "--db-repository", DB,
                   "--java-db-repository", JAVA_DB,
                   *(() if point == "sbom" else ("--checks-bundle-repository", CHECKS))]
        env = scanner.env(ctx)
        # The person's own Trivy server, when connected: its client mode.
        env.update(server_env(ctx, point, text))
        if point == "fs":
            target = ["fs", str(ctx.workspace)]
        elif point == "repo":
            url = repo_url(text)
            target = ["repo", url]
            host = re.sub(r"^https?://", "", url).split("/", 1)[0].split(":", 1)[0].lower()
            if host == "github.com":
                from harness.entries import accounts

                token = accounts.env_for(ctx.entry.manifest).get("GH_TOKEN", "")
                if token:
                    env["GITHUB_TOKEN"] = token
        elif point == "sbom":
            found = library_file(ctx, SBOM_SUFFIXES, "SBOM (CycloneDX or SPDX)")
            target, ro = ["sbom", str(found)], (*ro, found.parent)
        elif point == "rootfs":
            # An unpacked root filesystem folder from the Library (`trivy rootfs <dir>`).
            found = library_dir(ctx)
            target, ro = ["rootfs", str(found)], (*ro, found)
        elif point == "vm":
            disk = aws_disk(ctx, text)
            if disk is not None:
                # One in the person's AWS account, read from AWS as the scan goes.
                target = ["vm", disk[0], *disk[1]]
                env.update(disk[2])
            else:
                # A VM disk image from the Library (`trivy vm <image>`: a local disk image file).
                found = library_disk(ctx)
                target, ro = ["vm", str(found)], (*ro, found.parent)
        elif cluster_run is not None:
            target = ["k8s", *cluster_run.target]
            env.update(registry_login(ctx, ""))
            env.update(cluster_run.env)
            ro = (*ro, SHIM, *cluster_run.ro)
        else:
            ref = image_ref(text)
            if ref:
                target = ["image", ref]
                env.update(registry_login(ctx, registry_of(ref)))
            else:
                found = library_file(ctx, IMAGE_SUFFIXES, "image archive (docker save, OCI)")
                target, ro = ["image", "--input", str(found)], (*ro, found.parent)
        command = [str(scanner.program(ctx)), *target, *sources, *common]
        if cluster_run is not None:
            command = [*cluster_run.before, "--", *command]
        argv = [a.replace("{tag}", "") for a in
                self._wrap(ctx, command, findings, each, json_report, controls,
                           table_options, compliance)]
        plan = said.plan(scanner.plan(ctx, argv, env, chdir=chdir, ro=ro),
                         after=["Trivy wrote its findings"])
        # (Not the home: the plugins beside it are programs a later run starts.)
        return dataclasses.replace(plan, rw=(*plan.rw, cache))

    # Returns: The launch plan of the plugin the task's "plugin:" line names, with its arguments, as
    #   `trivy plugin run` runs it (installed on its first use from Trivy's plugin index or its
    #   address, and kept in a folder of the entry's home for the next runs); or, with a "scan:" line
    #   (fs or config), of that scan of the working copy with its JSON report given to the plugin, as
    #   `trivy fs --format json --output plugin=<name>` does. What it prints is kept as
    #   reports/plugin.txt; "{outputs}" in its arguments is that folder. A plugin is a program of its
    #   author's that Trivy downloads, so it is given none of the person's accounts and a folder of
    #   its own that no other scan reads (LaunchPlan.accounts), nor another plugin changes: only the
    #   databases of the scans they are given are the same.
    # Errors: ValueError for a task with no plugin: line, or one that names none.
    def _plugin(self, ctx):
        import shlex

        from harness.entries import homes

        text = task_text(ctx)
        line = task_line(text, "plugin")
        try:
            words = shlex.split(line)
        except ValueError as exc:
            raise ValueError(f"the task's plugin: line cannot be read: {exc}") from None
        if not words:
            raise ValueError("name the plugin to run (plugin: <its name in Trivy's index, or its "
                             "address> <its arguments>)")
        name, folder = words[0], ctx.outputs_dir / REPORTS
        if not PLUGIN.fullmatch(name):
            raise ValueError(f"{name!r} is not a Trivy plugin's name or address")
        args = [a.replace("{outputs}", str(folder)) for a in words[1:]]
        folder.mkdir(parents=True, exist_ok=True)
        plugins, key = homes.home(ctx.entry.id) / "plugins", hashlib.sha256(name.encode()).hexdigest()[:16]
        cache, home = anchored.folder(plugins, "cache"), anchored.folder(plugins, key)
        scan = task_line(text, "scan").lower()
        if scan not in ("", "fs", "config"):
            raise ValueError("a plugin is given Trivy's fs or config scan (scan: fs)")
        options = scanner.task_options(ctx, "trivy", REFUSED)
        if options and not scan:
            raise ValueError("a trivy: line gives a scan's options: say which scan the plugin is "
                             "given (scan: fs or scan: config)")
        program = str(scanner.program(ctx))
        if scan:
            command = [program, scan, str(ctx.workspace), "--cache-dir", str(cache),
                       *(("--db-repository", DB, "--java-db-repository", JAVA_DB, "--no-progress")
                         if scan == "fs" else ()),
                       "--checks-bundle-repository", CHECKS,
                       *MEMORY, "--skip-version-check", "--disable-telemetry", "--timeout", "25m", *options,
                       "--format", "json", "--output", "plugin={plugin}",
                       *(("--output-plugin-arg", shlex.join(args)) if args else ())]
        else:
            command = [program, "plugin", "run", "--", name, *args]
        argv = [PYTHON, "-I", str(PLUGIN_SHIM), str(folder / "plugin.txt"),
                *(("--install", program, name) if scan else ()), "--", *command]
        plan = scanner.plan(ctx, argv, scanner.env(ctx, XDG_DATA_HOME=str(home)),
                            ro=(PLUGIN_SHIM,))
        return dataclasses.replace(plan, rw=(*plan.rw, cache, home), accounts=False)

    def interpret(self, ctx, returncode, outputs, problems):
        # The run's own registry login is not kept past it.
        # (Never through a link its jail left in the place of the folder, to the person's own.)
        with contextlib.suppress(anchored.UnsafePath):
            anchored.unlink(ctx.scratch, "docker/config.json")
        point = getattr(getattr(ctx, "entry_point", None), "id", "scan")
        if point == "plugin":
            return Outcome(status="completed" if returncode == 0 else "failed", outputs=outputs,
                           problems=problems,
                           detail="The plugin ran; what it printed is in reports/plugin.txt."
                           if returncode == 0 else f"The plugin exited with status {returncode}.")
        noun = "misconfigurations" if point == "scan" else "findings"
        got = scanner.interpret(ctx, returncode, outputs, problems, name="Trivy", noun=noun,
                                failed_why={1: "it could not read your cluster; its log says why"}
                                if point == "k8s" else None)
        if point != "scan" and shared_cache(scanner.task_options(ctx, "trivy")):
            got = dataclasses.replace(got, detail=f"{got.detail} Its --cache-backend keeps what Trivy finds in each "
                                      "layer of an image for your later scans, by the digest the image itself names: an "
                                      "image you do not trust can so have findings left out of them. Scan without that "
                                      "option to be sure.".strip())
        missed = ctx.outputs_dir / REPORTS / cluster.MISSED
        if point == "k8s" and got.status == "completed" and missed.is_file():
            n = len(missed.read_text(encoding="utf-8").splitlines())
            got = dataclasses.replace(got, detail=f"{got.detail} {n} of its images or resources could "
                                      f"not be scanned (reports/{cluster.MISSED} says why).")
        return got


RUNNER = _Runner()
