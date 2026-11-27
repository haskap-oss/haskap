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
#     for that registry alone: DOCKER_CONFIG), or on their GitHub account for ghcr.io.
#   Its fs, repo, sbom and image scans run in Trivy's client mode when the person connected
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
#   (shim/haskap_trivy_reports.py), as Trivy's documentation does it.
#   In a person's own run the working copy's own trivy.yaml and .trivyignore are read as Trivy
#   reads them, and the task's "trivy:" lines give its other options (--severity,
#   --skip-dirs, --skip-files, --helm-values, --tf-vars, --compliance, --include-non-failures,
#   --ignore-unfixed, --pkg-types, --platform...). Acting as a check (RunContext.as_check) the
#   working copy cannot loosen the scan: Trivy's configuration file and ignore file are turned
#   off (--config "" and --ignorefile ""; it starts in the scratch, so no trivy.yaml is found
#   there either), so a trivy.yaml, .trivyignore or .trivyignore.yaml it holds is never read.
# Used by: harness.entries.run (loaded from this file as RUNNER), adapters/syft_adapter/runner.py
#   (library_file, registry_login, image_ref).

from __future__ import annotations

import re
from pathlib import Path

from adapters._shared import scanner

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
CHECK_REFUSED = ("--config", "-c", "--ignorefile", "--ignore-policy", "--skip-dirs",
                 "--skip-files", "--severity", "-s", "--ignore-unfixed", "--include-non-failures",
                 "--skip-check-update", "--skip-db-update", "--offline-scan", "--scanners",
                 "--ignored-licenses", "--pkg-types", "--misconfig-scanners")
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
SCANNERS = {"scan": "misconfig", "sbom": "vuln"}
# A remote repository's address: https:// (or http://), or a host and path Trivy reads as
# https://; and an image's name ([registry/]repository[:tag][@digest]).
REPO_URL = re.compile(r"^(?:https?://)?[A-Za-z0-9][A-Za-z0-9.-]*(?::\d+)?/[^\s]+$")
IMAGE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]*$")
# The entry points that have Trivy's client mode (its config command has none), and the
# variables its Trivy server account gives beside its address (Trivy's own names).
SERVER_POINTS = ("fs", "repo", "sbom", "image")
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
#   keychain reads); {} when neither is connected.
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
    if authority and authority == registry and user and password:
        folder = ctx.scratch / "docker"
        folder.mkdir(parents=True, exist_ok=True)
        key = DOCKER_HUB_KEY if authority == "index.docker.io" else authority
        login = base64.b64encode(f"{user}:{password}".encode()).decode()
        path = folder / "config.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"auths": {key: {"auth": login}}}, f)
        env["DOCKER_CONFIG"] = str(folder)
    if registry == "ghcr.io" and saved.get("GH_TOKEN"):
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
#   and whether its JSON report is one of them; ([], False) for none.
# Errors: ValueError for a format Trivy does not write, or a template that is not a file of
#   the working copy.
def reports(ctx, point: str, options: list[str], text: str) -> tuple[list[str], bool]:
    line = task_line(text, "formats", "format")
    names = [f.strip().lower() for f in line.split(",") if f.strip()]
    bad = [n for n in names if n not in FORMATS and n != "sarif"]
    if bad:
        raise ValueError(f"Trivy writes no report {', '.join(bad)} ("
                         + ", ".join(sorted(FORMATS)) + ")")
    folder = ctx.outputs_dir / REPORTS
    contrib = ctx.install_dir / "contrib"
    scanners = next((a.split("=", 1)[1] for a in options if a.startswith("--scanners=")), "")
    if not scanners and "--scanners" in options[:-1]:
        scanners = options[options.index("--scanners") + 1]
    scanners = scanners or SCANNERS.get(point, "vuln,secret")
    each = []
    for n in dict.fromkeys(names):
        if n in ("sarif", "json"):
            continue
        fmt, template, ext = FORMATS[n]
        each.append("|".join((fmt, str(contrib / template) if template else "",
                              scanners if fmt == "table" else "",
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
    if each or "json" in names:
        folder.mkdir(parents=True, exist_ok=True)
    return each, "json" in names


class _Runner:

    # Returns: The scan's command written to ``out`` (its SARIF findings): itself with
    #   --format sarif when no report is asked for; else the shim around it, which runs it with
    #   its JSON report and converts that into the findings and each report.
    def _wrap(self, ctx, command: list[str], out: str, each: list[str], json_report: bool,
              controls: list[str]) -> list[str]:
        if not each and not json_report:
            return [*command, "--format", "sarif", "--output", out]
        report = (ctx.outputs_dir / REPORTS / "trivy{tag}.json" if json_report
                  else ctx.scratch / "trivy-report{tag}.json")
        convert = [*controls, "--quiet"]
        return [PYTHON, "-I", str(SHIM), "--trivy", str(scanner.program(ctx)),
                "--report", str(report), "--sarif", out,
                *(a for c in convert for a in ("--convert-option", c)),
                *(a for e in each for a in ("--each", e)),
                "--", *command, "--format", "json", "--output", str(report)]

    def prepare(self, ctx):
        import dataclasses

        point = getattr(getattr(ctx, "entry_point", None), "id", "scan")
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "trivy", REFUSED + (() if own else CHECK_REFUSED))
        text = task_text(ctx)
        each, json_report = reports(ctx, point, options, text)
        controls = [] if own else ["--config", "", "--ignorefile", ""]
        common = [*controls, "--skip-version-check", "--disable-telemetry", "--quiet",
                  "--timeout", "25m", "--exit-code", "0", *options]
        chdir = ctx.workspace if own else ctx.scratch
        findings = str(ctx.outputs_dir / scanner.FINDINGS)
        ro: tuple[Path, ...] = (SHIM,) if each or json_report else ()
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
                ctx, self._wrap(ctx, command, "{out}", each, json_report, controls),
                sarif=Path(findings))
            return scanner.plan(ctx, argv, scanner.env(ctx), ro=(*ro, *more), chdir=chdir)
        from harness.entries import homes

        # Its databases kept across runs, as its own cache keeps them.
        cache = homes.home(ctx.entry.id) / "cache"
        cache.mkdir(parents=True, exist_ok=True)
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
        else:
            ref = image_ref(text)
            if ref:
                target = ["image", ref]
                env.update(registry_login(ctx, registry_of(ref)))
            else:
                found = library_file(ctx, IMAGE_SUFFIXES, "image archive (docker save, OCI)")
                target, ro = ["image", "--input", str(found)], (*ro, found.parent)
        command = [str(scanner.program(ctx)), *target, *sources, *common]
        argv = [a.replace("{tag}", "") for a in
                self._wrap(ctx, command, findings, each, json_report, controls)]
        plan = scanner.plan(ctx, argv, env, chdir=chdir, ro=ro)
        return dataclasses.replace(plan, rw=(*plan.rw, cache.parent))

    def interpret(self, ctx, returncode, outputs, problems):
        # The run's own registry login is not kept past it.
        (ctx.scratch / "docker" / "config.json").unlink(missing_ok=True)
        point = getattr(getattr(ctx, "entry_point", None), "id", "scan")
        noun = "misconfigurations" if point == "scan" else "findings"
        return scanner.interpret(ctx, returncode, outputs, problems, name="Trivy", noun=noun)


RUNNER = _Runner()
