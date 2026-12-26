# adapters/syft_adapter/runner.py
# Purpose: How Haskap starts syft as a catalog entry (its project's own pinned release build,
#   unmodified) and reads how it ended. Everything is set through its documented options and
#   environment: `syft scan dir:<working copy>` (read-only), both formats written at once
#   (spdx-json and cyclonedx-json) to the outputs folder, its update check off
#   (SYFT_CHECK_FOR_APP_UPDATE=false), no logging. The source is named "workspace", so the
#   run's own folder is not written into the SBOM. Its "image" entry point reads a container
#   image instead: an archive from the person's Library (docker save, an OCI archive or
#   layout), or the image the task's "image:" line names, pulled from its registry by syft
#   itself (registry:<name>) through the jail's public-web way out, a private one on the
#   person's container-registry login (its SYFT_REGISTRY_AUTH_* variables, given only for a
#   pull from that registry).
#   In a person's own run the working copy's .syft.yaml or .syft/config.yaml is read as syft
#   reads it, the task's "formats:" line adds any of its other formats (syft-json, table,
#   text, github-json, spdx-tag-value, cyclonedx-xml, purls, spdx-json@2.2...), and "syft:"
#   lines give its other options (--select-catalogers, --exclude, --scope all-layers,
#   --base-path, --enrich golang,java,javascript,python: licence and metadata looked up on
#   those registries, which its manifest's hosts allow); acting as a check
#   (RunContext.as_check) it is given a configuration file of its own (empty, in the scratch:
#   -c), so a configuration in the working copy cannot change what it reads or leaves out.
#   Its config-only settings are given as its own SYFT_* variables on "syft:" lines
#   (SYFT_FORMAT_PRETTY=true, SYFT_CONVERT_PASSTHROUGH_EXACT_FORMAT=true), outside a check.
# Its "convert" entry point runs `syft convert` on one SBOM from the person's Library (Syft
#   JSON, SPDX JSON or tag-value, CycloneDX JSON or XML), writing it as SPDX JSON and
#   CycloneDX JSON and any other format the task's "formats:" line names.
# Its "attest" entry point runs `syft attest <image>` on the image the task's "image:" line
#   names (a registry's, as attest reads only a registry), signed with the person's own cosign
#   key from their Library (attest.password from their cosign-key account, or none), pushed
#   to the image's repository on their container-registry login: syft pulls it on
#   SYFT_REGISTRY_AUTH_*, and cosign pushes on a Docker config.json of the run's own for that
#   registry alone (DOCKER_CONFIG). Syft runs cosign itself (exec "cosign" on its PATH, -y):
#   the cosign it finds first is shim/haskap_cosign.py, which asks the person (the image, its
#   registry, the SBOM, the key, and that cosign records the signature in Sigstore's public
#   transparency log) and runs the pinned cosign (sigstore/cosign v3.1.4, its project's own
#   build, an optional download fetched the first time a run attests) only on their yes.
#   On Windows that cosign is cosign.exe, a program of Haskap's launcher running the shim on
#   Haskap's own interpreter (shim_launcher), the question asked through the run's ask socket
#   by Winsock (adapters/_shared/injail/unix_client.py), and the pinned cosign.exe is run where
#   it was fetched, read-only; on Windows on Arm, whose cosign its project does not build, the
#   x64 one, through Windows' x64 emulation.
#   Or signed with the person's key in a key management service, named on a syft: line as
#   cosign names it (--key awskms://..., gcpkms://..., azurekms://..., hashivault://...), on
#   that service's account (aws-kms, google-service-account, azure-key-vault,
#   hashicorp-vault: KMS_ACCOUNT), its own SDK's variables given for that run alone; the
#   cloud services reached through the public-web way out, a Vault at its own address
#   (network.account_ports). Keyless signing (no key: a Sigstore sign-in in a browser) and
#   keys on a hardware token are refused: the jail has no browser for its sign-in and no such
#   device.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from adapters._shared import said, scanner
from harness.entries.contract import Outcome

# What its jail says of its steps, for its graph (adapters/_shared/said.py; its manifest's
# signals): Syft itself says nothing of them.
CATALOGED = ("Syft listed the packages", "Syft wrote the SPDX file", "Syft wrote the CycloneDX file")

SPDX = "sbom.spdx.json"
CYCLONEDX = "sbom.cdx.json"
# Its documented exit code for an error; it exits 0 whether or not it found a package.
FAILED = {1: "an error while reading or writing"}
# Its formats the task may add ({its name: the file's extension}), beside SPDX and CycloneDX.
FORMATS = {"syft-json": "syft.json", "syft-table": "table.txt", "table": "table.txt",
           "syft-text": "txt", "text": "txt", "github-json": "github.json",
           "spdx-tag-value": "spdx", "spdx": "spdx", "cyclonedx-xml": "cdx.xml",
           "cyclonedx": "cdx.xml", "purls": "purls.txt"}
# Its options the task may not give: the run's outputs and configuration (its "template:" line
#   names the Go template, so -t/--template is Haskap's to set for the run).
REFUSED = ("-o", "--output", "--file", "--config", "-c", "-t", "--template")
CHECK_REFUSED = ("--exclude", "--select-catalogers", "--override-default-catalogers",
                 "--base-path", "--scope", "-s")
IMAGE_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".oci")


# The --source-name Haskap gives the SBOM's root (the source as Haskap names it), left out when
#   the task set its own (a syft: --source-name line, or SYFT_SOURCE_NAME), so a released SBOM can
#   carry the project's real name.
def named(options, env, default):
    if "SYFT_SOURCE_NAME" in env or any(
            a == "--source-name" or a.startswith("--source-name=") for a in options):
        return ()
    return ("--source-name", default)
# Its config-only settings a "syft:" line may give as its own variables, except those Haskap
#   sets for the run (its update check, configuration, outputs, logging, the attestation's key
#   and password, the registry login).
SETTING = re.compile(r"^SYFT_[A-Z0-9_]+=")
SETTINGS_REFUSED = ("SYFT_CHECK_FOR_APP_UPDATE", "SYFT_CONFIG", "SYFT_OUTPUT", "SYFT_FILE",
                    "SYFT_LOG", "SYFT_QUIET", "SYFT_VERBOSITY",
                    "SYFT_DEV", "SYFT_ATTEST", "SYFT_REGISTRY_AUTH")
# The key management services a syft: line's --key may name (cosign's own KMS providers, by
#   their URI scheme), each with the account it signs on and the variables it is given from it
#   (its SDK's own; Google's service account JSON is given by Haskap's run as a file,
#   GOOGLE_APPLICATION_CREDENTIALS).
KMS_ACCOUNT = {
    "awskms": ("aws-kms", ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
                           "AWS_REGION")),
    "gcpkms": ("google-service-account", ()),
    "azurekms": ("azure-key-vault", ("AZURE_TENANT_ID", "AZURE_CLIENT_ID",
                                     "AZURE_CLIENT_SECRET")),
    "hashivault": ("hashicorp-vault", ("VAULT_ADDR", "VAULT_TOKEN", "VAULT_NAMESPACE",
                                       "TRANSIT_SECRET_ENGINE_PATH")),
}


# Returns: The key management service key ``options`` (a syft: line's) give with --key/-k
#   (awskms://..., as cosign names it), or "" for none.
# Errors: ValueError for a --key that is not one (a file key comes from the Library).
def kms_key(options: list[str]) -> str:
    found = ""
    for i, o in enumerate(options):
        if o in ("--key", "-k"):
            value = options[i + 1] if i + 1 < len(options) else ""
        elif o.startswith("--key="):
            value = o.split("=", 1)[1]
        elif o.startswith("-k"):
            value = o[2:].removeprefix("=")
        else:
            continue
        scheme = value.split("://", 1)[0] if "://" in value else ""
        if scheme not in KMS_ACCOUNT or not value.split("://", 1)[1]:
            raise ValueError("syft attest signs with the key from your Library, or one in a "
                             "key management service (--key awskms://, gcpkms://, azurekms:// "
                             "or hashivault://); the task's syft: line gives --key "
                             f"{value!r}")
        found = value
    return found


# The formats `syft attest` signs (its attest.go: defaultAttestOutputOptions), one a run.
ATTEST_FORMATS = ("syft-json", "cyclonedx-json", "spdx-json", "spdx-tag-value")
# Its pinned cosign, by platform (install.optional_data), fetched the first time it attests
#   (on Windows on Arm the x64 build, which Windows runs emulated: cosign has no Arm build there).
COSIGN = {"linux-x64": "cosign-linux-x64", "linux-arm64": "cosign-linux-arm64",
          "darwin-x64": "cosign-darwin-x64", "darwin-arm64": "cosign-darwin-arm64",
          "windows-x64": "cosign-windows-x64", "windows-arm64": "cosign-windows-x64"}
SHIM = Path(__file__).resolve().parent / "shim" / "haskap_cosign.py"
# Haskap's in-jail helpers, whose ask tool (haskap_ask_mcp.py) the shim asks the person through.
INJAIL = Path(__file__).resolve().parent.parent / "_shared" / "injail"
PYTHON = "/usr/bin/python3"


# Returns: The Go template file a "template:" line names (a file of the working copy), by its
#   absolute path, for the "template" output format; "" when there is no such line.
# Errors: ValueError when it is not a file of the working copy.
def template_file(ctx) -> str:
    task = (getattr(ctx, "inputs", None) or {}).get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*template:\s*(\S.*?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if not m:
        return ""
    ws = Path(ctx.workspace).resolve()
    path = (ws / m.group(1)).resolve()
    if not path.is_relative_to(ws) or not path.is_file():
        raise ValueError(f"the template {m.group(1)!r} is not a file of the working copy")
    return str(path)


# Returns: The formats the task's "formats:" line adds, as -o arguments to the outputs folder,
#   with -t <template> when it names syft's "template" format (its Go template, from a
#   "template:" line naming a file of the working copy, as gitleaks and Trivy take one).
# Errors: ValueError for a format syft does not write, or "template" without a "template:" line.
def extra_outputs(ctx) -> list[str]:
    import re

    task = (getattr(ctx, "inputs", None) or {}).get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*formats?:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    out: list[str] = []
    for name in [f.strip() for f in m.group(1).split(",") if f.strip()] if m else []:
        base, _, version = name.partition("@")
        folder = ctx.outputs_dir / "formats"
        if base == "template":
            path = template_file(ctx)
            if not path:
                raise ValueError("formats: template needs a template: line naming a Go "
                                 "template file of the working copy (syft's -t)")
            stem = Path(path).name.removesuffix(".tmpl").removesuffix(".tpl")
            ext = stem.rsplit(".", 1)[1] if "." in stem else "txt"
            folder.mkdir(parents=True, exist_ok=True)
            out += ["-o", f"template={folder / f'sbom.{ext}'}", "-t", path]
            continue
        if base not in FORMATS and base not in ("spdx-json", "cyclonedx-json"):
            raise ValueError(f"syft writes no format {name!r} ({', '.join(sorted(FORMATS))})")
        ext = FORMATS.get(base, "spdx.json" if base == "spdx-json" else "cdx.json")
        suffix = f"-{version}" if version else ""
        folder.mkdir(parents=True, exist_ok=True)
        out += ["-o", f"{name}={folder / f'sbom{suffix}.{ext}'}"]
    return out


# Returns: The person's container-registry login as syft's own variables
#   (SYFT_REGISTRY_AUTH_AUTHORITY, _USERNAME, _PASSWORD), when it is for ``registry`` (Docker
#   Hub's names all one); {} otherwise, so no other registry is given it.
def registry_env(ctx, registry: str) -> dict[str, str]:
    import re

    from adapters.trivy_adapter.runner import DOCKER_HUB
    from harness.entries import accounts

    saved = accounts.env_for(ctx.entry.manifest)
    authority = re.sub(r"^https?://", "", saved.get("SYFT_REGISTRY_AUTH_AUTHORITY", "")
                       .strip().lower()).rstrip("/")
    hub = "index.docker.io"
    if (hub if authority in DOCKER_HUB else authority) != registry or not authority:
        return {}
    return {k: saved[k] for k in ("SYFT_REGISTRY_AUTH_AUTHORITY", "SYFT_REGISTRY_AUTH_USERNAME",
                                  "SYFT_REGISTRY_AUTH_PASSWORD") if saved.get(k)}


# Returns: (``options`` without its SYFT_*=value settings, those settings as variables): its
#   config-only settings a "syft:" line gives (SYFT_CONVERT_PASSTHROUGH_EXACT_FORMAT=true).
# Errors: ValueError for one Haskap sets for the run, or any while acting as a check.
def settings(options: list[str], own: bool) -> tuple[list[str], dict[str, str]]:
    rest: list[str] = []
    env: dict[str, str] = {}
    for a in options:
        if not SETTING.match(a):
            rest.append(a)
            continue
        name, _, value = a.partition("=")
        if not own:
            raise ValueError(f"the task's syft: line sets {name}, which a check does not take")
        if name.startswith(SETTINGS_REFUSED):
            raise ValueError(f"the task's syft: line sets {name}, which Haskap sets for the run")
        env[name] = value
    return rest, env


# Returns: The one file of the person's Library ``what`` names, among those ``keep`` takes.
# Errors: ValueError when the Library gives none of them, or several.
def library_one(ctx, what: str, keep=lambda _p: True) -> Path:
    library = (getattr(ctx, "inputs", None) or {}).get("library")
    if library is None:
        raise ValueError(f"give {what} from your Library")
    lib = Path(library)
    found = [lib] if lib.is_file() else sorted(
        p for p in lib.rglob("*") if p.is_file() and not p.is_symlink() and keep(p))
    if len(found) != 1:
        raise ValueError(f"syft takes one {what}; {len(found) or 'none'} given")
    return found[0]


# Returns: Whether ``path`` holds a private key (a cosign key, or a PEM private key cosign
#   reads), not its public key or certificate.
def is_private_key(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    return b"PRIVATE KEY-----" in head


# Returns: The one format the task's "formats:" line names for `syft attest` (its default,
#   syft-json, when none).
# Errors: ValueError for several, or one attest does not sign.
def attest_format(ctx) -> str:
    task = (getattr(ctx, "inputs", None) or {}).get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*formats?:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    names = [f.strip() for f in m.group(1).split(",") if f.strip()] if m else []
    if len(names) > 1:
        raise ValueError("syft attest signs one SBOM format a run")
    name = names[0] if names else "syft-json"
    if name not in ATTEST_FORMATS:
        raise ValueError(f"syft attest signs {', '.join(ATTEST_FORMATS)}, not {name!r}")
    return name


# Returns: Why syft attest cannot run on this platform (Haskap carries no cosign for it), or "".
def no_cosign(ctx) -> str:
    from harness.entries import install

    name = COSIGN.get(install.platform_key())
    if name is None or name not in ctx.entry.manifest.install.optional_data:
        return ("syft attest runs cosign, which Haskap carries for Linux, macOS and Windows, "
                f"not for {install.platform_key()}")
    return ""


# Returns: This platform's pinned cosign (install.optional_data, fetched the first time a run
#   attests), as a program of the run's own: the data store keeps it read-only and not
#   executable, so it is copied into the run's scratch (``folder``) and made executable there.
#   On Windows, which has no permission bits (the jail's read grant lets a program run), the
#   fetched cosign.exe itself, where it is (its set's program, read-only), rather than a copy
#   of its 191 MB at every run.
# Errors: ValueError on a platform Haskap carries no cosign for, or when it cannot be fetched.
def cosign_program(ctx, folder: Path) -> Path:
    import os
    import shutil

    from harness.entries import install

    why = no_cosign(ctx)
    if why:
        raise ValueError(why)
    name = COSIGN[install.platform_key()]
    try:
        where = install.optional_ready(ctx.entry, name) or install.fetch_optional(ctx.entry,
                                                                                  name)
    except install.InstallError as exc:
        raise ValueError(f"cosign could not be fetched: {exc}") from None
    if sys.platform == "win32":
        return where / "cosign.exe"
    folder.mkdir(parents=True, exist_ok=True)
    prog = folder / "cosign"
    if prog.is_symlink() or prog.exists():
        prog.unlink()
    shutil.copyfile(where / "cosign", prog)
    os.chmod(prog, 0o755)
    return prog


# Returns: The `cosign` syft finds first on its PATH (its attest.go: exec.LookPath), written in
#   ``folder`` (the run's scratch): a launcher of the shim, which asks the person first. On
#   Linux and macOS a #! script running it on the system Python; on Windows, where a program
#   found by name must be an .exe, cosign.exe: Haskap's launcher (harness/runtime/
#   windows_launcher.py) with the shim's own source, run on Haskap's own interpreter, which the
#   Windows jail trusts (as Codex Security's codex.exe is made).
def shim_launcher(folder: Path) -> Path:
    import os

    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        from harness.platform.windows import windows_launcher
        from harness.subscription import codex_runtime

        return windows_launcher.write_program(folder / "cosign.exe",
                                              codex_runtime.system_python(),
                                              SHIM.read_text(encoding="utf-8"))
    launcher = folder / "cosign"
    launcher.write_text(f"#!/bin/sh\nexec {PYTHON} -I {SHIM} \"$@\"\n", encoding="utf-8")
    os.chmod(launcher, 0o755)
    return launcher


# Returns: The number of packages in the CycloneDX document ``data`` (its components that
#   are not files), or None when it is not one.
def count_packages(data) -> int | None:
    if not isinstance(data, dict) or data.get("bomFormat") != "CycloneDX" \
            or not isinstance(data.get("components", []), list):
        return None
    return sum(1 for c in data.get("components", [])
               if isinstance(c, dict) and c.get("type") != "file")


# Returns: Why ``data`` is not an SPDX JSON document, or "".
def spdx_problem(data) -> str:
    if not isinstance(data, dict) or not str(data.get("spdxVersion", "")).startswith("SPDX-") \
            or not isinstance(data.get("packages", []), list):
        return f"{SPDX} is not an SPDX JSON document"
    return ""


def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class _Runner:

    def prepare(self, ctx):
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "syft", REFUSED + (() if own else CHECK_REFUSED))
        extra = extra_outputs(ctx)
        controls: list[str] = []
        if not own:
            config = ctx.scratch / "syft.yaml"
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text("", encoding="utf-8")
            controls = ["-c", str(config)]
        options, settled = settings(options, own)
        env = scanner.env(ctx, SYFT_CHECK_FOR_APP_UPDATE="false", **settled)
        chdir = ctx.workspace if own else ctx.scratch
        point = getattr(getattr(ctx, "entry_point", None), "id", "scan")
        if point == "convert":
            sbom = library_one(ctx, "SBOM to convert (Syft JSON, SPDX, CycloneDX)")
            argv = [scanner.program(ctx), "convert", str(sbom), *controls, "--quiet",
                    *options, "-o", f"spdx-json={ctx.outputs_dir / SPDX}",
                    "-o", f"cyclonedx-json={ctx.outputs_dir / CYCLONEDX}", *extra]
            return said.plan(scanner.plan(ctx, argv, env, ro=(sbom.parent,), chdir=chdir),
                             ["Syft reads the SBOM"], CATALOGED[1:])
        if point == "attest":
            return self._attest(ctx, options, controls, env, chdir)
        if point == "image":
            from adapters.trivy_adapter.runner import (
                image_ref,
                library_file,
                registry_of,
                task_text,
            )

            ref = image_ref(task_text(ctx))
            ro: tuple[Path, ...] = ()
            if ref:
                # Pulled from its registry (syft's registry: source, which reads no daemon
                # and no local path), on the person's login for that registry alone.
                source = f"registry:{ref}"
                env.update(registry_env(ctx, registry_of(ref)))
            else:
                image = library_file(ctx, IMAGE_SUFFIXES, "image archive (docker save, OCI)")
                kind = "oci-archive" if image.suffix == ".oci" else "docker-archive"
                source, ro = f"{kind}:{image}", (image.parent,)
            argv = [scanner.program(ctx), "scan", source, *controls, "--quiet",
                    *options, *named(options, env, "image"),
                    "-o", f"spdx-json={ctx.outputs_dir / SPDX}",
                    "-o", f"cyclonedx-json={ctx.outputs_dir / CYCLONEDX}", *extra]
            return said.plan(scanner.plan(ctx, argv, env, ro=ro, chdir=chdir),
                             ["Syft reads the image"], CATALOGED)
        # And the person's Library files when given (one source a run of its): each its own
        # SBOMs, the Library's as sbom-library.spdx.json and sbom-library.cdx.json.
        argv, ro = scanner.each_target(ctx, [
            scanner.program(ctx), "scan", "dir:{target}", *controls,
            "--quiet", *options, *named(options, env, "{name}"),
            "-o", f"spdx-json={ctx.outputs_dir / SPDX.replace('sbom', 'sbom{tag}', 1)}",
            "-o", f"cyclonedx-json={ctx.outputs_dir / CYCLONEDX.replace('sbom', 'sbom{tag}', 1)}",
            *extra])
        return said.plan(scanner.plan(ctx, argv, env, ro=ro, chdir=chdir),
                         ["Syft reads your files"], CATALOGED)

    # Returns: The plan of `syft attest <image>` (its attest entry point: this module's header).
    def _attest(self, ctx, options, controls, env, chdir):
        from adapters._shared.jail_path import jail_path
        from adapters.trivy_adapter.runner import (
            image_ref,
            registry_login,
            registry_of,
            task_text,
        )
        from harness.entries import accounts

        if getattr(ctx, "as_check", False):
            raise ValueError("syft attest pushes to a registry, which a check never does")
        # Said first, before it asks for a key or a login it could not then use.
        if no_cosign(ctx):
            raise ValueError(no_cosign(ctx))
        kms = kms_key(options)
        ref = image_ref(task_text(ctx))
        if not ref:
            raise ValueError("syft attest needs the image it attaches its SBOM to (an image: "
                             "line, ghcr.io/<owner>/<image>:<tag>), in its registry")
        saved = accounts.env_for(ctx.entry.manifest)
        if kms:
            # A key in the person's key management service (on its syft: line, as given):
            # its account's own variables, for this run alone.
            account, names = KMS_ACCOUNT[kms.split("://", 1)[0]]
            have = {**saved, **accounts.files_for(ctx.entry.manifest)}
            if not all(have.get(f.env) for f in accounts.ACCOUNTS[account].fields
                       if f.required):
                name = accounts.ACCOUNTS[account].name
                raise ValueError(f"syft attest signs with {kms} on your {name} account, "
                                 "which is not connected")
            env.update({k: saved[k] for k in names if saved.get(k)})
            if sys.platform == "win32" and account == "hashicorp-vault":
                # Windows' jail reaches nothing but through its way out, and Go never sends a
                # request for a loopback address through the proxy variables: a Vault on this
                # computer (vault server -dev's http://127.0.0.1:8200) would be dialled
                # directly and never reached. Vault's own client takes every request through
                # the proxy VAULT_PROXY_ADDR names, loopback included: the way out (named where
                # the jail has it listen), whose gate lets it reach the Vault its account names.
                env["VAULT_PROXY_ADDR"] = f"http://127.0.0.1:{ctx.proxy_port}"
        key = None if kms else library_one(ctx, "cosign private key (cosign.key)",
                                           is_private_key)
        fmt = attest_format(ctx)
        registry = registry_of(ref)
        cosign = cosign_program(ctx, ctx.scratch / "cosign")
        # The cosign syft finds first: a launcher of the shim, in the run's scratch.
        launcher = shim_launcher(ctx.scratch / "cosign-bin")
        env.update(registry_env(ctx, registry))
        env.update({k: v for k, v in registry_login(ctx, registry).items()
                    if k == "DOCKER_CONFIG"})
        env.update({"PATH": jail_path(launcher.parent), "HASKAP_COSIGN": str(cosign),
                    "HASKAP_ATTEST_OUT": str(ctx.outputs_dir), "HASKAP_INJAIL": str(INJAIL),
                    # Its key's password (syft gives cosign COSIGN_PASSWORD from it), "" for
                    # a key made with none.
                    "SYFT_ATTEST_PASSWORD": saved.get("SYFT_ATTEST_PASSWORD", "")})
        argv = [scanner.program(ctx), "attest", ref, *controls, "--quiet", *options,
                "-o", fmt, *(("--key", str(key)) if key else ())]
        # (The shim, which a Windows launcher carries in itself; cosign where it was fetched,
        # when it is not the run's own copy.)
        ro = (*((key.parent,) if key else ()), *(() if sys.platform == "win32" else (SHIM,)),
              INJAIL, *(() if cosign.is_relative_to(ctx.scratch) else (cosign.parent,)))
        return said.plan(scanner.plan(ctx, argv, env, ro=ro, chdir=chdir),
                         ["Syft lists the image's packages"])

    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "attest":
            return self._attested(ctx, returncode, outputs, problems)
        if returncode != 0:
            why = FAILED.get(returncode, "")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"syft exited with status {returncode}"
                           + (f": {why}" if why else "."))
        bad = list(problems)
        counts = []
        # The working copy's SBOMs, and the Library's when it was given.
        # (An image's or a converted SBOM's own Library file is what it read, not more.)
        single = getattr(getattr(ctx, "entry_point", None), "id", "scan") in ("image",
                                                                              "convert")
        tags = ("", "-library") if (ctx.inputs or {}).get("library") is not None \
            and not single else ("",)
        for tag in tags:
            cdx = CYCLONEDX.replace("sbom", f"sbom{tag}", 1)
            n = count_packages(_load(ctx.outputs_dir / cdx))
            if n is None:
                bad.append(f"{cdx} is not a CycloneDX JSON document")
            counts.append(n or 0)
            why = spdx_problem(_load(ctx.outputs_dir / SPDX.replace("sbom", f"sbom{tag}", 1)))
            if why:
                bad.append(why)
        if bad:
            return Outcome(status="failed", outputs=outputs, problems=tuple(bad),
                           detail="syft ran but its SBOM is not usable.")
        n = counts[0]
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "convert":
            return Outcome(status="completed", outputs=outputs,
                           detail=f"syft converted the SBOM ({n} package"
                           f"{'s' if n != 1 else ''}) to SPDX JSON and CycloneDX JSON"
                           + (" and the formats asked for" if (ctx.outputs_dir / "formats")
                              .is_dir() else "") + ".")
        return Outcome(status="completed", outputs=outputs,
                       detail=f"syft listed {n} package{'s' if n != 1 else ''} "
                       "(SPDX JSON and CycloneDX JSON)"
                       + (f", and {counts[1]} in your Library files" if len(counts) > 1
                          else "") + ".")


    # Returns: How `syft attest` ended, from the shim's record (OUT/attest/attestation.json).
    def _attested(self, ctx, returncode, outputs, problems):
        record = _load(ctx.outputs_dir / "attest" / "attestation.json")
        record = record if isinstance(record, dict) else {}
        image, decision = record.get("image", "the image"), record.get("decision")
        if decision in ("declined", "unanswered"):
            return Outcome(status="completed", outputs=outputs, problems=problems,
                           detail=f"syft made the SBOM of {image}; nothing was attached: "
                           + ("you chose not to." if decision == "declined" else
                              "the question was not answered."))
        if returncode == 0 and decision == "attached":
            n = record.get("packages")
            return Outcome(status="completed", outputs=outputs, problems=problems,
                           detail=f"syft attached a signed SBOM ({record.get('format')}"
                           + (f", {n} packages" if n is not None else "")
                           + f") to {image}, signed with {record.get('key')} (cosign's own "
                           "account in attest/cosign.log).")
        why = ("cosign failed (attest/cosign.log)" if decision == "failed"
               else FAILED.get(returncode, ""))
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"syft attest exited with status {returncode}"
                       + (f": {why}." if why else "."))


RUNNER = _Runner()
