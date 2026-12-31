# adapters/guarddog_adapter/runner.py
# Purpose: How Haskap starts GuardDog (unmodified, from its pinned source with its locked
#   dependencies) and reads how it ended. It runs offline only: GuardDog's own local scan (its
#   source-code rules) over each package present in the working copy (read-only), through its
#   own Python API in one process (shim/haskap_guarddog_scan.py), with its own kernel-level
#   sandbox on. The packages are found here:
#   * each npm package folder in a node_modules folder (one with a package.json);
#   * each Python package an installed environment's site-packages holds (the folders its
#     .dist-info RECORD lists);
#   * each package archive (.whl, .egg, .tar.gz, .zip and .tgz, .gem, .crate; an encrypted
#     .zip, .whl or .egg by its guarddog: --zip-password);
#   * each Go module folder (one holding a go.mod: the working copy's own module, a module
#     checked in or kept in a module cache, one from the person's Library), as its
#     `guarddog go scan <folder>` scans it: its Go source and everything below it with its Go
#     rules, the outermost module of a tree once (a module inside it is part of its scan).
#   And GuardDog's `verify` of each dependency file it reads (requirements.txt and
#   requirements-dev.txt, package.json, go.mod, Cargo.lock, Gemfile.lock, GitHub workflow
#   files): each dependency downloaded from its registry and checked with all its rules,
#   through the jail's one way out to the hosts its manifest names. Other lockfiles (which
#   its verify does not read) are listed in its report as not checked. And the registry
#   packages and archive URLs a task's package: lines name, each scanned by its own CLI
#   (`guarddog <ecosystem> scan <name or url> --output-format json`) in a process of its own,
#   on an environment where GuardDog is importable as an installed package (the shim's
#   _layered, in the jail's private /tmp), so its own sandbox's extraction process finds it as
#   without Haskap.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import csv
import json
import os
import re
from pathlib import Path

from adapters._shared import outputs as collect_outputs
from adapters._shared import scanner
from adapters._shared.injail import plain_file
from harness.entries.contract import LaunchPlan, Outcome
from harness.runtime import anchored

SHIM = Path(__file__).resolve().parent / "shim"
REPORT = "guarddog.json"
ARCHIVES = {".whl": "pypi", ".egg": "pypi", ".tar.gz": "pypi", ".zip": "pypi", ".tgz": "npm",
            ".gem": "rubygems", ".crate": "crates", ".vsix": "extension"}
# The ecosystems a task's "package:" line may name (its `guarddog <ecosystem> scan <name>`).
REMOTE = ("pypi", "npm", "go", "github_action", "extension", "crates", "rubygems")
# The VS Code Marketplace, where an extension is looked up (its publisher's own download host,
# <publisher>.gallery.vsassets.io, is added for the package the task names).
MARKETPLACE = "marketplace.visualstudio.com"


# Returns: The registry packages the task's "package: <ecosystem> <name> [version]" lines name,
#   as [{"ecosystem", "name", "version"}]; a name may be an archive's http(s) URL instead (its
#   `guarddog <ecosystem> scan <url>`: downloaded, unpacked and scanned; no version), an
#   S3 object or prefix (s3://bucket/key: downloaded on the person's AWS account; no version),
#   or a folder of the working copy or the person's Library (resolved to its absolute path in
#   the jail and scanned in place, `guarddog <ecosystem> scan <folder>`, with "local": True and
#   a "uri" that is the folder's own path, not the jail's; no version).
# Errors: ValueError for a line it cannot read, or an ecosystem it does not scan by name.
def remote_packages(ctx) -> list[dict]:
    import re

    task = (getattr(ctx, "inputs", None) or {}).get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    ws = Path(ctx.workspace).resolve()
    library = (getattr(ctx, "inputs", None) or {}).get("library")
    out = []
    for m in re.finditer(r"^\s*package:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE):
        parts = m.group(1).split()
        if len(parts) not in (2, 3) or parts[0].lower().replace("-", "_") not in REMOTE:
            raise ValueError(f"a package: line is '<ecosystem> <name> [version]' ({', '.join(REMOTE)})"
                             f", not {m.group(1)!r}")
        eco = parts[0].lower().replace("-", "_")
        folder = _local_folder(ws, library, parts[1]) if "://" not in parts[1] else ("", "")
        if len(parts) == 2 and folder[0]:
            out.append({"ecosystem": eco, "name": folder[0], "version": None,
                        "local": True, "uri": f"{eco}:{folder[1]}"})
            continue
        if "://" in parts[1] and (len(parts) == 3 or not (url_host(parts[1])
                                                           or s3_bucket(parts[1]))):
            raise ValueError("a package: line's archive is an http(s) URL or an s3:// path, "
                             f"with no version, not {m.group(1)!r}")
        out.append({"ecosystem": eco, "name": parts[1],
                    "version": parts[2] if len(parts) == 3 else None})
    return out


# Returns: (the absolute path of the folder ``name`` names inside the working copy ``ws`` or the
#   person's ``library``, the path it is named by relative to that root), or ("", "") when it
#   is not an existing folder of either (then the package: line names a registry package).
def _local_folder(ws: Path, library, name: str) -> tuple[str, str]:
    roots = [ws, *((Path(library).resolve(),) if library is not None else ())]
    for root in roots:
        p = (root / name).resolve()
        if (p == root or root in p.parents) and p.is_dir():
            return str(p), p.relative_to(root).as_posix() or "."
    return "", ""


# Returns: The host an archive's http(s) URL ``url`` is downloaded from (a github.com /blob/
#   page's file from raw.githubusercontent.com, as GuardDog's github_blob_to_raw_url turns
#   it), or "" for one that is not an http(s) URL of a named host on its scheme's own port.
def url_host(url: str) -> str:
    import re
    from urllib.parse import urlparse

    try:
        u = urlparse(url)
        port = u.port
    except ValueError:
        return ""
    host = (u.hostname or "").lower()
    if u.scheme not in ("https", "http") or u.username or u.password \
            or port not in (None, 443 if u.scheme == "https" else 80) \
            or not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+",
                                host):
        return ""
    if host in ("github.com", "www.github.com") and "/blob/" in u.path:
        return "raw.githubusercontent.com"
    return host


# Returns: The bucket an S3 path ``url`` (s3://bucket[/key]) names, or "" for one that is not
#   an S3 path of a valid bucket name.
def s3_bucket(url: str) -> str:
    import re

    if not url.startswith("s3://"):
        return ""
    bucket = url[5:].split("/", 1)[0]
    return bucket if re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket) \
        and ".." not in bucket else ""


# The person's AWS account's variables an s3:// scan is given (boto3's own), for that run
#   alone; and the region its S3 hosts are named in when the account names none (boto3's).
# (boto3 reads its region from AWS_DEFAULT_REGION, which the account's AWS_REGION is given as
# too: harness.entries.accounts Field.also.)
AWS_VARS = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_REGION",
            "AWS_DEFAULT_REGION", "AWS_ENDPOINT_URL")
AWS_REGION = "us-east-1"


# Returns: The host patterns of the regions S3 may redirect boto3 to for the buckets of
#   ``remote`` (its PermanentRedirect, a bucket in another region than its client's: boto3
#   follows its x-amz-bucket-region to <bucket>.s3.<region>.amazonaws.com, or path-style
#   s3.<region>.amazonaws.com for a bucket whose name has dots), allowed on the person's AWS
#   account for that run alone (LaunchPlan.host_patterns, way_out.ACCOUNT_PATTERNS "aws").
def s3_patterns(remote: list[dict]) -> tuple[str, ...]:
    out: list[str] = []
    for p in remote:
        bucket = s3_bucket(p["name"])
        if bucket:
            out.append("s3.*.amazonaws.com" if "." in bucket else f"{bucket}.s3.*.amazonaws.com")
    return tuple(dict.fromkeys(out))


# Returns: The hosts boto3 reaches for bucket ``bucket`` in ``region`` (the bucket's own
#   virtual host, globally and in its region; S3's path-style endpoints, for a bucket whose
#   name has dots; and STS, by which GuardDog first checks the account's identity).
def s3_hosts(bucket: str, region: str) -> list[str]:
    return [f"{bucket}.s3.amazonaws.com", f"{bucket}.s3.{region}.amazonaws.com",
            "s3.amazonaws.com", f"s3.{region}.amazonaws.com", "sts.amazonaws.com",
            f"sts.{region}.amazonaws.com"]


# Returns: The hosts the packages ``remote`` need beside the manifest's own (an extension's
#   Marketplace and its publisher's download host, an archive URL's host, an S3 path's hosts
#   in ``region``; none of AWS's with ``endpoint``, an S3-compatible server's address the
#   account gives, which boto3 then reaches for S3 and STS both, path-style, as the account's
#   own service host: run.account_services).
def remote_hosts(remote: list[dict], region: str = AWS_REGION,
                 endpoint: bool = False) -> tuple[str, ...]:
    import re

    hosts: list[str] = []
    for p in remote:
        if p.get("local"):
            continue
        if p["ecosystem"] == "extension":
            publisher = p["name"].split(".", 1)[0].lower()
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", publisher):
                raise ValueError(f"{p['name']!r} is not a Marketplace extension's id "
                                 "(publisher.name)")
            hosts += [MARKETPLACE, f"{publisher}.gallery.vsassets.io"]
        elif s3_bucket(p["name"]):
            hosts += [] if endpoint else s3_hosts(s3_bucket(p["name"]), region)
        elif "://" in p["name"]:
            hosts.append(url_host(p["name"]))
    return tuple(dict.fromkeys(hosts))


# Returns: The hosts of the archives ``remote`` names by an http:// URL (reached on port 80
#   too: LaunchPlan.http_hosts).
def http_hosts(remote: list[dict]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(url_host(p["name"]) for p in remote
                               if p["name"].startswith("http://")))
# The dependency files GuardDog's verify reads, by ecosystem (its project scanners'
# find_requirements), and the lockfiles it does not read.
VERIFIED = {"requirements.txt": "pypi", "requirements-dev.txt": "pypi",
            "package.json": "npm", "go.mod": "go", "Cargo.lock": "crates",
            "Gemfile.lock": "rubygems"}
LOCKFILES = ("requirements.lock", "poetry.lock", "uv.lock", "Pipfile.lock", "pdm.lock",
             "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "go.sum")
SKIPPED = {".git", "__pycache__"}
# Where a go.mod is not a Go module of the working copy's (a package another ecosystem's scan
# reads, an environment's files).
GO_SKIPPED = {"node_modules", "site-packages", ".venv", "venv"}
# The most packages one scan takes.
MAX_TARGETS = 2000


def _archive_kind(p: Path) -> str:
    name = p.name.lower()
    return next((eco for suffix, eco in ARCHIVES.items() if name.endswith(suffix)), "")


# Returns: (the packages in ``ws`` to scan: [{"ecosystem", "path", "uri"}], the lockfiles in
#   it its verify does not read: [path relative to ws]).
# Errors: ValueError past MAX_TARGETS.
def targets(ws: Path) -> tuple[list[dict], list[str]]:
    found, locks, seen, modules = [], [], set(), []

    def add(eco: str, p: Path) -> None:
        if p in seen or p.is_symlink():
            return
        seen.add(p)
        found.append({"ecosystem": eco, "path": str(p), "uri": p.relative_to(ws).as_posix()})

    for p in sorted(ws.rglob("*")):
        rel = p.relative_to(ws)
        if SKIPPED.intersection(rel.parts) or p.is_symlink():
            continue
        if p.is_file():
            if p.name == "go.mod" and not GO_SKIPPED.intersection(rel.parts):
                modules.append(p.parent)
            if p.name in LOCKFILES and "node_modules" not in rel.parts:
                locks.append(rel.as_posix())
            elif _archive_kind(p) and "site-packages" not in rel.parts:
                add(_archive_kind(p), p)
        elif p.is_dir() and (p / "package.json").is_file() and (
                p.parent.name == "node_modules" or (p.parent.parent.name == "node_modules"
                                                    and p.parent.name.startswith("@"))):
            add("npm", p)
        elif p.is_dir() and p.name.endswith(".dist-info") and p.parent.name == "site-packages":
            record = p / "RECORD"
            try:
                rows = list(csv.reader(plain_file.read_text(record, errors="replace", within=ws).splitlines()))
            except OSError:
                rows = []
            tops = sorted({r[0].split("/", 1)[0] for r in rows if r and "/" in r[0]})
            for top in tops:
                d = p.parent / top
                if d.is_dir() and not top.endswith((".dist-info", ".data")) \
                        and top not in ("..", "__pycache__", "bin"):
                    add("pypi", d)
        if len(found) > MAX_TARGETS:
            raise ValueError(f"the working copy holds over {MAX_TARGETS} packages")
    # Its Go modules, each outermost one scanned whole (`guarddog go scan <folder>`).
    for d in modules:
        if not any(o != d and o in d.parents for o in modules):
            add("go", d)
    if len(found) > MAX_TARGETS:
        raise ValueError(f"the working copy holds over {MAX_TARGETS} packages")
    return found, locks


# The ecosystems GuardDog's verify has a project scanner for (guarddog.scanners
# get_project_scanner): a "verify:" line may name a dependency file for any of them, written
# as GuardDog's own enum spells it (github-action, not github_action).
VERIFY_ECOSYSTEMS = ("pypi", "npm", "go", "crates", "rubygems", "github-action")


# Returns: The dependency files the task's "verify: <ecosystem> <file>" lines name, as
#   [{"ecosystem", "path", "uri"}]: a file of the working copy ``ws`` or the person's
#   ``library`` whose name is not one of the defaults (requirements/base.txt, a renamed
#   package.json), so GuardDog's verify reads it as its CLI does `guarddog <ecosystem> verify
#   <file>`.
# Errors: ValueError for a line it cannot read, an ecosystem its verify has no scanner for, or
#   a file that is not one of the working copy or the Library.
def verify_lines(ctx, ws: Path, library) -> list[dict]:
    import re

    task = (getattr(ctx, "inputs", None) or {}).get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    roots = [Path(ws).resolve(), *((Path(library).resolve(),) if library is not None else ())]
    out = []
    for m in re.finditer(r"^\s*verify:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE):
        parts = m.group(1).split()
        eco = parts[0].lower().replace("_", "-") if parts else ""
        if len(parts) != 2 or eco not in VERIFY_ECOSYSTEMS:
            raise ValueError("a verify: line is '<ecosystem> <dependency file>' "
                             f"({', '.join(VERIFY_ECOSYSTEMS)}), not {m.group(1)!r}")
        for root in roots:
            p = (root / parts[1]).resolve()
            if (root in p.parents) and p.is_file():
                out.append({"ecosystem": eco, "path": str(p), "uri": p.relative_to(root).as_posix()})
                break
        else:
            raise ValueError(f"verify: names {parts[1]!r}, not a file of the working copy or "
                             "your Library")
    return out


# Returns: The dependency files in ``ws`` GuardDog's verify reads: [{"ecosystem", "path",
#   "uri"}] (none inside node_modules or an environment).
def dependency_files(ws: Path) -> list[dict]:
    found = []
    for p in sorted(ws.rglob("*")):
        rel = p.relative_to(ws)
        if (not p.is_file() or p.is_symlink() or SKIPPED.intersection(rel.parts)
                or {"node_modules", "site-packages", ".venv", "venv"}.intersection(rel.parts)):
            continue
        eco = VERIFIED.get(p.name) or VERIFIED.get(p.name.lower())
        if eco is None and rel.parts[:2] == (".github", "workflows") and p.suffix in (
                ".yml", ".yaml"):
            eco = "github-action"
        if eco:
            found.append({"ecosystem": eco, "path": str(p), "uri": rel.as_posix()})
    return found


# GuardDog's documented settings (its README's "Configuration via Environment Variables",
# guarddog/utils/config.py) a guarddog: line may give as NAME=value, each with the kind of
# value it reads. Its top packages cache location is its home's (set below), and
# GUARDDOG_SUBSCAN_SANDBOX is what its CLI sets for itself.
SETTINGS = {"GUARDDOG_PARALLELISM": "count", "GUARDDOG_VERIFY_EXHAUSTIVE_DEPENDENCIES": "bool",
            "GUARDDOG_NPM_INCLUDE_DEV_DEPENDENCIES": "bool",
            "GUARDDOG_NEW_DEPENDENCY_RISK_THRESHOLD": "number",
            "GUARDDOG_YARA_EXT_EXCLUDE": "list", "GUARDDOG_MAX_UNCOMPRESSED_SIZE": "count",
            "GUARDDOG_MAX_COMPRESSION_RATIO": "number", "GUARDDOG_MAX_FILE_COUNT": "count"}


# Returns: (its rule choice {"rules": [...], "exclude": [...]} (its -r/--rules and
#   -x/--exclude-rules), with "metadata" (its --metadata: a package metadata JSON file, which
#   turns its metadata rules on for a local scan) and "zip_password" (its --zip-password, for
#   an encrypted .zip, .whl or .egg) when given, its settings {GUARDDOG_*: value}) from a
#   guarddog: line's ``options``: those flags, its npm verify's --include-dev-dependencies
#   (which its CLI turns into GUARDDOG_NPM_INCLUDE_DEV_DEPENDENCIES=true for the run) and
#   NAME=value settings.
# Errors: ValueError for anything else, or a setting's value of the wrong kind.
def guarddog_options(options: list[str]) -> tuple[dict, dict[str, str]]:
    import re

    rules: dict = {"rules": [], "exclude": []}
    settings: dict[str, str] = {}
    i = 0
    while i < len(options):
        a = options[i]
        name, sep, value = a.partition("=")
        if sep and name.upper() in SETTINGS:
            kind = SETTINGS[name.upper()]
            ok = {"count": re.fullmatch(r"[1-9][0-9]{0,17}", value),
                  "number": re.fullmatch(r"[0-9]+(\.[0-9]+)?", value),
                  "bool": value.lower() in ("true", "false"),
                  "list": re.fullmatch(r"[A-Za-z0-9._-]+(,[A-Za-z0-9._-]+)*", value)}[kind]
            if not ok:
                takes = {"count": "a whole number above 0", "number": "a number",
                         "bool": "true or false", "list": "comma-separated file extensions"}
                raise ValueError(f"{name} takes {takes[kind]}, not {value!r}")
            settings[name.upper()] = value
            i += 1
            continue
        if a == "--include-dev-dependencies":
            settings["GUARDDOG_NPM_INCLUDE_DEV_DEPENDENCIES"] = "true"
            i += 1
            continue
        flag, eq, given = a.partition("=")
        if flag in ("--metadata", "--zip-password") and (eq or i + 1 < len(options)):
            value = given if eq else options[i + 1]
            if flag == "--zip-password" and value == "-":
                raise ValueError("--zip-password takes the password itself here (a run has "
                                 "no standard input to read it from)")
            rules[flag[2:].replace("-", "_")] = value
            i += 1 if eq else 2
            continue
        key = {"-r": "rules", "--rules": "rules", "-x": "exclude",
               "--exclude-rules": "exclude"}.get(a)
        if key is None or i + 1 >= len(options):
            raise ValueError("a guarddog: line gives --rules, --exclude-rules, --metadata, "
                             "--zip-password, --include-dev-dependencies or "
                             f"{', '.join(SETTINGS)}=value, not {a!r}")
        rules[key].append(options[i + 1])
        i += 2
    return rules, settings


# Returns: The path of the package metadata file ``given`` (its --metadata: a JSON file of the
#   working copy or the person's Library, by its path there), checked to name one package
#   scan, as its CLI takes it with the one package it scans: one local package of ``found``
#   or one archive URL of ``remote``.
# Errors: ValueError for a file that is not there or not JSON, or more or fewer packages.
def metadata_file(ws: Path, library, given: str, found: list, remote: list) -> str:
    roots = [ws, *((Path(library),) if library is not None else ())]
    for root in roots:
        p = (root / given).resolve()
        if root.resolve() in p.parents and p.is_file():
            break
    else:
        raise ValueError(f"--metadata names {given!r}, not a file of the working copy or "
                         "your Library")
    try:
        json.loads(plain_file.read_text(p, within=root))
    except (OSError, ValueError) as exc:
        raise ValueError(f"--metadata's {given} is not JSON ({exc})") from None
    scans = [t for t in found] + [r for r in remote if "://" in r["name"]]
    if len(scans) != 1:
        raise ValueError(f"--metadata is one package's metadata, and this run scans "
                         f"{len(scans)} packages (its CLI takes it with the one it scans)")
    return str(p)


# Returns: When GuardDog's list of popular packages ``path`` was downloaded (its
#   downloaded_timestamp), 0 for a file with none (a list it does not refresh, or unreadable).
def _downloaded(path: Path) -> int:
    try:
        doc = json.loads(anchored.read_bytes(path.parent, path.name) or b"")
    except (OSError, ValueError):
        return 0
    stamp = doc.get("downloaded_timestamp") if isinstance(doc, dict) else None
    return stamp if isinstance(stamp, int) else 0


class _Runner:

    def prepare(self, ctx):
        found, locks = targets(ctx.workspace)
        deps = dependency_files(ctx.workspace)
        library = (getattr(ctx, "inputs", None) or {}).get("library")
        if library is not None:
            # The dependency files among the person's Library files too (read-only).
            more, more_locks = targets(Path(library))
            found, locks = [*found, *more], [*locks, *more_locks]
            deps = [*deps, *dependency_files(Path(library))]
        # And any dependency file the task's "verify:" lines name by a non-default path
        # (a file found by its default name is not verified twice).
        seen_deps = {d["path"] for d in deps}
        deps = [*deps, *(d for d in verify_lines(ctx, ctx.workspace, library)
                         if d["path"] not in seen_deps)]
        listed = ctx.scratch / "targets.json"
        listed.write_text(json.dumps(found, indent=1), encoding="utf-8")
        remote = remote_packages(ctx)
        # Its rule choice (its -r/--rules and -x/--exclude-rules), from the task's guarddog:
        # lines, in a person's own run.
        options = scanner.task_options(ctx, "guarddog") if scanner.honours_project(ctx) else []
        rules, settings = guarddog_options(options)
        if "metadata" in rules:
            rules["metadata"] = metadata_file(ctx.workspace, library, rules["metadata"],
                                              found, remote)
        (ctx.scratch / "remote.json").write_text(json.dumps({"packages": remote, **rules}),
                                                 encoding="utf-8")
        (ctx.scratch / "lockfiles.json").write_text(json.dumps(locks), encoding="utf-8")
        verify = ctx.scratch / "verify.json"
        verify.write_text(json.dumps(deps, indent=1), encoding="utf-8")
        tmp = ctx.scratch / "unpacked"
        tmp.mkdir(parents=True, exist_ok=True)
        # Its lists of popular packages (its typosquatting rules), which it refreshes itself
        # once one is 30 days old (its downloaded_timestamp), are kept in its home across runs
        # (its documented GUARDDOG_TOP_PACKAGES_CACHE_LOCATION), as its own resources folder
        # keeps them without Haskap: seeded with the ones its release ships where it has none
        # newer, so a run within 30 days of the last refresh reaches none of their hosts. Its
        # pinned source stays read-only.
        from harness.entries import homes

        cache = homes.home(ctx.entry.id) / "top-packages"
        cache.mkdir(parents=True, exist_ok=True)
        for f in (ctx.entry.source_dir / "guarddog/analyzer/metadata/resources").glob("*"):
            kept = cache / f.name
            if f.is_file() and not f.is_symlink() and not kept.is_symlink() and (
                    not kept.is_file() or _downloaded(f) > _downloaded(kept)):
                # (Its jail writes in this folder, maybe now in another run: never through a link there.)
                anchored.put_file(f.parent, f.name, homes.home(ctx.entry.id), f"top-packages/{f.name}")
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        argv = [str(python), "-m", "haskap_guarddog_scan", str(listed), str(ctx.outputs_dir),
                str(tmp), str(verify), str(ctx.scratch / "remote.json")]
        env = scanner.env(ctx, PYTHONPATH=os.pathsep.join([str(SHIM), str(ctx.entry.source_dir)]),
                          PYTHONDONTWRITEBYTECODE="1", **settings,
                          GUARDDOG_TOP_PACKAGES_CACHE_LOCATION=str(cache))
        root = install.interpreter_root(ctx.install_dir)
        region, endpoint = AWS_REGION, False
        if any(s3_bucket(p["name"]) for p in remote):
            # An S3 path: the person's AWS account, its variables for this run alone.
            from harness.entries import accounts

            saved = accounts.env_for(ctx.entry.manifest)
            if not (saved.get("AWS_ACCESS_KEY_ID") and saved.get("AWS_SECRET_ACCESS_KEY")):
                raise ValueError("GuardDog scans an s3:// path on your AWS account, which is "
                                 "not connected")
            env.update({k: saved[k] for k in AWS_VARS if saved.get(k)})
            region = saved.get("AWS_REGION") or AWS_REGION
            # An S3-compatible server (MinIO, Cloudflare R2): its address, the account's own
            # service host (network.account_ports), private addresses too.
            endpoint = bool(saved.get("AWS_ENDPOINT_URL"))
            if endpoint and not re.fullmatch(r"https?://[^\s/?#]+/?", saved["AWS_ENDPOINT_URL"]):
                raise ValueError("your AWS account's S3-compatible server's address is not "
                                 "an http(s)://host[:port] address; connect it again")
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch,
                          ro=(ctx.install_dir, ctx.workspace, ctx.entry.source_dir, SHIM,
                              *((root,) if root else ())),
                          rw=(ctx.outputs_dir, ctx.scratch, cache),
                          hosts=remote_hosts(remote, region, endpoint),
                          http_hosts=http_hosts(remote),
                          host_patterns=() if endpoint else s3_patterns(remote))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"GuardDog exited with status {returncode}.")
        try:
            data = json.loads((ctx.outputs_dir / REPORT).read_text(encoding="utf-8"))
            locks = json.loads((ctx.scratch / "lockfiles.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data, locks = None, []
        if not isinstance(data, dict) or not isinstance(data.get("packages"), list):
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="GuardDog ran but its report is not usable.")
        # Its report also says which lockfiles were not checked, and why.
        data["lockfiles_not_checked"] = {
            "files": locks, "why": "GuardDog's verify does not read this kind of lockfile"}
        collect_outputs.put(ctx, REPORT, json.dumps(data, indent=1))
        outputs, more = collect_outputs.collect(ctx)
        done = scanner.interpret(ctx, 0, outputs, (*problems, *more), name="GuardDog",
                                 noun="findings")
        n = len(data["packages"])
        files = data.get("dependency_files") or []
        deps = sum(len(f.get("dependencies") or []) for f in files)
        if done.status != "completed":
            return done
        return Outcome(status="completed", outputs=done.outputs,
                       detail=f"GuardDog checked {deps} dependencies of {len(files)} "
                       f"dependency files and {n} packages in the working copy: "
                       + done.detail.removeprefix("GuardDog found ")
                       + (f" {len(locks)} lockfiles it cannot read were not checked."
                          if locks else ""))


RUNNER = _Runner()
