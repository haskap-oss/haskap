# tests/entries/test_syft_attest.py
# Purpose: Checks Syft's convert and attest entry points (adapters/syft_adapter): `syft convert`
#   of one SBOM from the Library to SPDX JSON, CycloneDX JSON and the formats the task names,
#   its config-only settings as SYFT_*=value on syft: lines (never as a check); `syft attest`
#   of the image the task's image: line names, signed with the person's cosign key from their
#   Library (its password from their cosign-key account), its pull and push on their
#   container-registry login for that registry alone, the pinned cosign (an optional download)
#   found by syft behind the shim that asks the person first, run only on their yes (on Windows
#   cosign.exe, Haskap's launcher of the shim, asking through the run's ask socket by Winsock,
#   and the pinned cosign.exe run where it was fetched). Jailed, through Haskap's real run path
#   (bubblewrap, or Windows' AppContainer): a converted SBOM; an attestation signed and pushed
#   to a
#   stand-in registry (TLS, Basic login) as an OCI referrer of the image, its DSSE signature
#   checked against the key's public half, with Sigstore's TUF repository stood in for by one
#   whose signing configuration names no transparency log (as cosign itself suggests for a
#   run without one); answered no, nothing pushed.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where syft
#   (or its cosign) is not installed or no sandbox can start here.

from __future__ import annotations

import base64
import dataclasses
import gzip
import hashlib
import http.server
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar
from urllib.parse import parse_qs, urlparse

import pytest

from adapters._shared import said
from adapters.syft_adapter import runner as syft
from harness.entries import accounts, broker, install, registry
from harness.entries.contract import RunContext
from harness.runtime import toolchains
from tests.entries.test_run_entry import _bwrap_works

SHA256 = re.compile(r"^[0-9a-f]{64}$")
SHIM = Path(syft.__file__).resolve().parent / "shim" / "haskap_cosign.py"


def _entry():
    return registry.entries()["syft"]


def _ctx(tmp_path: Path, point: str, *, task: str | None = None, library: Path | None = None,
         as_check: bool = False) -> RunContext:
    # A launch context over a stand-in installation (the program is only named, never run).
    e = _entry()
    inst = tmp_path / "install"
    prog = install.program(e, inst)
    prog.parent.mkdir(parents=True, exist_ok=True)
    prog.write_text("#!/bin/sh\n", encoding="utf-8")
    inputs: dict[str, Path] = {}
    if task is not None:
        (tmp_path / "task.md").write_text(task, encoding="utf-8")
        inputs["task"] = tmp_path / "task.md"
    if library is not None:
        inputs["library"] = library
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return RunContext(entry=e, entry_point=next(p for p in e.manifest.entry_points
                                                if p.id == point),
                      install_dir=inst, workspace=ws, outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs=inputs, connection="api_key",
                      model="", proxy_port=broker.PROXY_PORT, proxy_token="",
                      as_check=as_check)


def _keys(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "cosign.key").write_text("-----BEGIN ENCRYPTED SIGSTORE PRIVATE KEY-----\nx\n"
                                       "-----END ENCRYPTED SIGSTORE PRIVATE KEY-----\n", encoding="utf-8")
    (folder / "cosign.pub").write_text("-----BEGIN PUBLIC KEY-----\nx\n-----END PUBLIC KEY-----\n", encoding="utf-8")
    return folder


# ------------------------------------------------------------------ manifest

def test_its_convert_and_attest_entry_points_and_its_pinned_cosign():
    m = _entry().manifest
    assert [p.id for p in m.entry_points] == ["sbom", "image", "convert", "attest"]
    convert = next(p for p in m.entry_points if p.id == "convert")
    attest = next(p for p in m.entry_points if p.id == "attest")
    assert [o.glob for o in convert.outputs] == [syft.SPDX, syft.CYCLONEDX, "formats/*"]
    assert [o.glob for o in attest.outputs] == ["attest/attestation.json", "attest/sbom.*",
                                                "attest/cosign.log"]
    # cosign v3.1.4's own builds, for each platform the shim runs on, fetched only to attest.
    assert set(m.install.optional_data) == set(syft.COSIGN.values())
    for name, d in m.install.optional_data.items():
        [f] = d.files
        arch = name.removeprefix("cosign-").replace("x64", "amd64")
        exe = ".exe" if name.startswith("cosign-windows") else ""
        assert f.url == ("https://github.com/sigstore/cosign/releases/download/v3.1.4/"
                         f"cosign-{arch}{exe}")
        assert SHA256.match(f.sha256) and f.size > 50_000_000 and f.unpack == "file"
        assert f.to == f"cosign{exe}"
        # (On Windows run where it was fetched: a program of its set, read-only.)
        assert d.programs == ((f.to,) if exe else ())
    # Windows': its cosign_checksums.txt line and GitHub's digest and size of the asset; Windows
    # on Arm, for which cosign has no build, runs the x64 one.
    [win] = m.install.optional_data["cosign-windows-x64"].files
    assert (win.sha256, win.size) == (
        "cbe953787074611f1334cbf37dc1cf953995bb8c45398eb4fc7bb781d29c1f2a", 191066624)
    assert syft.COSIGN["windows-x64"] == syft.COSIGN["windows-arm64"] == "cosign-windows-x64"
    # The person's login and key password, for this entry; it pushes only on their yes.
    assert m.accounts == ("container-registry", "cosign-key", "aws-kms",
                          "google-service-account", "azure-key-vault", "hashicorp-vault")
    assert "cosign-key" in accounts.ACCOUNTS
    assert [f.env for f in accounts.ACCOUNTS["cosign-key"].fields] == ["SYFT_ATTEST_PASSWORD"]
    assert m.risk.tier == "R1" and any("says yes" in r for r in m.risk.reasons)
    assert m.network.web == "public"
    # On Windows the folders above its places are listed for its directory source's root
    # (Go's filepath.EvalSymlinks looks each up in its parent's listing).
    assert m.sandbox.windows_lists_above


# ------------------------------------------------------------------ convert

def test_convert_writes_both_sboms_and_the_formats_asked_from_one_library_file(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "app.syft.json").write_text("{}", encoding="utf-8")
    ctx = _ctx(tmp_path, "convert", library=lib,
               task="formats: cyclonedx-xml, spdx-json@2.2\n"
                    "syft: SYFT_CONVERT_PASSTHROUGH_EXACT_FORMAT=true\n")
    plan = syft.RUNNER.prepare(ctx)
    argv = list(said.command(plan.argv))
    assert argv[1:4] == ["convert", str(lib / "app.syft.json"), "--quiet"]
    assert f"spdx-json={ctx.outputs_dir / syft.SPDX}" in argv
    assert f"cyclonedx-json={ctx.outputs_dir / syft.CYCLONEDX}" in argv
    assert f"cyclonedx-xml={ctx.outputs_dir / 'formats' / 'sbom.cdx.xml'}" in argv
    assert f"spdx-json@2.2={ctx.outputs_dir / 'formats' / 'sbom-2.2.spdx.json'}" in argv
    # Its config-only setting as its own variable, not an argument.
    assert plan.env["SYFT_CONVERT_PASSTHROUGH_EXACT_FORMAT"] == "true"
    assert not any(a.startswith("SYFT_") for a in argv)
    assert lib in plan.ro and plan.chdir == ctx.workspace


def test_convert_takes_one_sbom_and_no_setting_haskap_sets_or_any_as_a_check(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    with pytest.raises(ValueError, match="none given"):
        syft.RUNNER.prepare(_ctx(tmp_path, "convert", library=lib))
    (lib / "a.json").write_text("{}", encoding="utf-8")
    (lib / "b.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="2 given"):
        syft.RUNNER.prepare(_ctx(tmp_path, "convert", library=lib))
    (lib / "b.json").unlink()
    with pytest.raises(ValueError, match="from your Library"):
        syft.RUNNER.prepare(_ctx(tmp_path, "convert"))
    for setting in ("SYFT_CHECK_FOR_APP_UPDATE=true", "SYFT_ATTEST_KEY=/x",
                    "SYFT_REGISTRY_AUTH_PASSWORD=x", "SYFT_OUTPUT=table"):
        with pytest.raises(ValueError, match="Haskap sets"):
            syft.RUNNER.prepare(_ctx(tmp_path, "convert", library=lib,
                                     task=f"syft: {setting}\n"))
    with pytest.raises(ValueError, match="a check does not take"):
        syft.RUNNER.prepare(_ctx(tmp_path, "convert", library=lib, as_check=True,
                                 task="syft: SYFT_FORMAT_PRETTY=true\n"))
    # As a check it reads no configuration of the working copy.
    plan = syft.RUNNER.prepare(_ctx(tmp_path, "convert", library=lib, as_check=True))
    assert "-c" in plan.argv and plan.chdir == tmp_path / "scratch"


def test_a_converted_sbom_is_read_for_its_packages(tmp_path):
    ctx = _ctx(tmp_path, "convert")
    ctx.outputs_dir.mkdir(parents=True)
    (ctx.outputs_dir / syft.CYCLONEDX).write_text(json.dumps(
        {"bomFormat": "CycloneDX", "components": [{"type": "library", "name": "a"}]}), encoding="utf-8")
    (ctx.outputs_dir / syft.SPDX).write_text(json.dumps({"spdxVersion": "SPDX-2.3",
                                                          "packages": []}), encoding="utf-8")
    got = syft.RUNNER.interpret(ctx, 0, (), ())
    assert got.status == "completed" and "converted the SBOM (1 package)" in got.detail


# ------------------------------------------------------------------ its own Go template

def test_formats_template_writes_the_sbom_through_a_working_copy_template(tmp_path):
    # formats: template, with a template: line naming the Go template, writes it through -t
    # (its output under formats/, its extension from the template's name), as Trivy does.
    ctx = _ctx(tmp_path, "sbom", task="formats: template\ntemplate: sbom.csv.tmpl\n")
    (ctx.workspace / "sbom.csv.tmpl").write_text("{{range .Artifacts}}{{.Name}}\n{{end}}")
    argv = list(said.command(syft.RUNNER.prepare(ctx).argv))
    template = str((ctx.workspace / "sbom.csv.tmpl").resolve())
    assert f"template={ctx.outputs_dir / 'formats' / 'sbom.csv'}" in argv
    assert argv[argv.index("-t") + 1] == template
    # template: must name a file of the working copy, and the line is required for the format.
    (tmp_path / "task.md").write_text("formats: template\ntemplate: ../outside.tmpl\n")
    with pytest.raises(ValueError, match="not a file of the working copy"):
        syft.RUNNER.prepare(ctx)
    (tmp_path / "task.md").write_text("formats: template\n")
    with pytest.raises(ValueError, match="needs a template: line"):
        syft.RUNNER.prepare(ctx)
    # Haskap sets -t for the run, so a syft: line may not.
    (tmp_path / "task.md").write_text("syft: -t sbom.csv.tmpl\n")
    with pytest.raises(ValueError, match="Haskap sets"):
        syft.RUNNER.prepare(ctx)


# ------------------------------------------------------------------ attest: its plan

# A plan writes the shim's launcher: on Windows a program of Haskap's pinned launcher, which
# setup installs with BusyBox.
needs_launcher = pytest.mark.skipif(
    sys.platform == "win32" and toolchains.windows_launcher() is None,
    reason="Haskap's Windows launcher is not installed here")


# Checks that ``folder`` holds the `cosign` syft finds first: on Linux and macOS a #! script
# running the shim on the system Python; on Windows cosign.exe, Haskap's launcher carrying the
# shim's own source as its __main__.py, run on Haskap's own interpreter with -I.
def _launches_the_shim(folder: Path) -> None:
    if sys.platform != "win32":
        launcher = folder / "cosign"
        assert launcher.read_text(encoding="utf-8") == (
            f"#!/bin/sh\nexec /usr/bin/python3 -I {SHIM} \"$@\"\n")
        assert launcher.stat().st_mode & 0o111
        return
    import zipfile

    from harness.platform.windows import windows_launcher
    from harness.subscription import codex_runtime

    exe = folder / "cosign.exe"
    data = exe.read_bytes()
    shebang = "#!" + subprocess.list2cmdline([codex_runtime.system_python(), "-I"])
    assert data.startswith(windows_launcher.launcher_bytes() + shebang.encode() + b"\r\n")
    with zipfile.ZipFile(exe) as z:
        assert z.read("__main__.py").decode("utf-8") == SHIM.read_text(encoding="utf-8")
    assert not (folder / "cosign").exists()


@needs_launcher
def test_attest_signs_with_the_library_key_on_the_persons_login_for_that_registry_only(
        tmp_path, monkeypatch):
    lib = _keys(tmp_path / "lib")
    monkeypatch.setattr(syft, "cosign_program", lambda ctx, folder: folder / "cosign")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "SYFT_REGISTRY_AUTH_AUTHORITY": "ghcr.io", "SYFT_REGISTRY_AUTH_USERNAME": "octo",
        "SYFT_REGISTRY_AUTH_PASSWORD": "push-token", "SYFT_ATTEST_PASSWORD": "pw"})
    ctx = _ctx(tmp_path, "attest", library=lib,
               task="image: ghcr.io/octo/berries:1.0\nformats: cyclonedx-json\n"
                    "syft: --platform linux/arm64\n")
    plan = syft.RUNNER.prepare(ctx)
    argv = list(said.command(plan.argv))
    assert argv[1:3] == ["attest", "ghcr.io/octo/berries:1.0"]
    assert argv[argv.index("-o") + 1] == "cyclonedx-json"
    assert argv[argv.index("--key") + 1] == str(lib / "cosign.key")
    assert "--platform" in argv and "linux/arm64" in argv
    # syft finds the shim's launcher first, which runs the pinned cosign on a yes.
    folder = Path(plan.env["PATH"].split(os.pathsep)[0])
    assert folder == tmp_path / "scratch" / "cosign-bin"
    _launches_the_shim(folder)
    assert plan.env["HASKAP_COSIGN"] == str(tmp_path / "scratch" / "cosign" / "cosign")
    assert plan.env["SYFT_ATTEST_PASSWORD"] == "pw"
    # syft's pull and cosign's push, on the person's login for this registry.
    assert plan.env["SYFT_REGISTRY_AUTH_AUTHORITY"] == "ghcr.io"
    config = json.loads((Path(plan.env["DOCKER_CONFIG"]) / "config.json").read_text(encoding="utf-8"))
    assert config == {"auths": {"ghcr.io": {"auth": base64.b64encode(
        b"octo:push-token").decode()}}}
    assert lib in plan.ro and "GITHUB_TOKEN" not in plan.env
    # The shim asks through Haskap's ask tool, read-only (a Windows launcher carries the shim).
    assert syft.INJAIL in plan.ro and plan.env["HASKAP_INJAIL"] == str(syft.INJAIL)
    assert (syft.INJAIL / "haskap_ask_mcp.py").is_file()
    assert (SHIM in plan.ro) == (sys.platform != "win32")
    # Another registry's image is given neither.
    other = _ctx(tmp_path / "o", "attest", library=lib, task="image: quay.io/octo/b:1\n")
    plan = syft.RUNNER.prepare(other)
    assert "DOCKER_CONFIG" not in plan.env and "SYFT_REGISTRY_AUTH_PASSWORD" not in plan.env


@needs_launcher
def test_attest_without_a_password_gives_cosign_an_empty_one(tmp_path, monkeypatch):
    monkeypatch.setattr(syft, "cosign_program", lambda ctx, folder: folder / "cosign")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    plan = syft.RUNNER.prepare(_ctx(tmp_path, "attest", library=_keys(tmp_path / "lib"),
                                    task="image: alpine:3.20\n"))
    assert plan.env["SYFT_ATTEST_PASSWORD"] == "" and "-o" in plan.argv
    assert plan.argv[plan.argv.index("-o") + 1] == "syft-json"


@pytest.mark.parametrize("task,why", [
    ("formats: syft-json\n", "needs the image"),
    ("image: alpine:3.20\nformats: syft-json, spdx-json\n", "one SBOM format"),
    ("image: alpine:3.20\nformats: table\n", "not 'table'"),
    ("image: alpine:3.20\nsyft: --key /etc/other.key\n", "gives --key"),
    ("image: alpine:3.20\nsyft: -k/etc/other.key\n", "gives --key"),
])
def test_attest_refuses_what_it_cannot_sign(tmp_path, monkeypatch, task, why):
    monkeypatch.setattr(syft, "cosign_program", lambda ctx, folder: folder / "cosign")
    with pytest.raises(ValueError, match=why):
        syft.RUNNER.prepare(_ctx(tmp_path, "attest", library=_keys(tmp_path / "lib"),
                                 task=task))


# A key in the person's key management service, named as cosign names it on a syft: line: no
# Library key, and only that service's account variables, for that run alone.
@pytest.mark.parametrize("key,saved,given", [
    ("awskms:///arn:aws:kms:eu-west-1:111122223333:key/abcd",
     {"AWS_ACCESS_KEY_ID": "AKIDEXAMPLE", "AWS_SECRET_ACCESS_KEY": "sk", "AWS_REGION": "eu-west-1"},
     {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_REGION"}),
    ("azurekms://berries.vault.azure.net/sbom",
     {"AZURE_TENANT_ID": "t", "AZURE_CLIENT_ID": "c", "AZURE_CLIENT_SECRET": "s"},
     {"AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"}),
    ("hashivault://berry", {"VAULT_ADDR": "https://vault.lan:8200", "VAULT_TOKEN": "hvs.x"},
     {"VAULT_ADDR", "VAULT_TOKEN"}),
])
@needs_launcher
def test_attest_signs_with_a_key_in_the_persons_key_management_service(
        tmp_path, monkeypatch, key, saved, given):
    monkeypatch.setattr(syft, "cosign_program", lambda ctx, folder: folder / "cosign")
    every = {"AWS_ACCESS_KEY_ID": "a", "AWS_SECRET_ACCESS_KEY": "b", "AWS_REGION": "r",
             "AZURE_TENANT_ID": "t",
             "AZURE_CLIENT_ID": "c", "AZURE_CLIENT_SECRET": "s", "VAULT_ADDR": "http://v:8200",
             "VAULT_TOKEN": "t"}
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        **{k: v for k, v in every.items() if k not in given}, **saved})
    monkeypatch.setattr(accounts, "files_for", lambda _m: {})
    lib = tmp_path / "empty-lib"
    lib.mkdir()
    plan = syft.RUNNER.prepare(_ctx(tmp_path, "attest", library=lib,
                                    task=f"image: ghcr.io/octo/berries:1.0\nsyft: --key {key}\n"))
    argv = list(said.command(plan.argv))
    assert argv[argv.index("--key") + 1] == key and argv.count("--key") == 1
    assert {k for k in every if k in plan.env} == given
    assert all(plan.env[k] == saved[k] for k in given)
    # On Windows a Vault is reached through the way out even on this computer's loopback
    # (Vault's own proxy setting: Go takes none for loopback from the proxy variables).
    vault = sys.platform == "win32" and key.startswith("hashivault://")
    assert plan.env.get("VAULT_PROXY_ADDR") == (
        f"http://127.0.0.1:{broker.PROXY_PORT}" if vault else None)
    # Google Cloud KMS signs on the service account's JSON (Haskap's run gives it as a file).
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    with pytest.raises(ValueError, match="Google service account account, which is not"):
        syft.RUNNER.prepare(_ctx(tmp_path, "attest", library=lib,
                                 task="image: alpine\nsyft: --key gcpkms://projects/p/x\n"))
    monkeypatch.setattr(accounts, "files_for",
                        lambda _m: {"GOOGLE_APPLICATION_CREDENTIALS": "{}"})
    plan = syft.RUNNER.prepare(_ctx(tmp_path, "attest", library=lib,
                                    task="image: alpine\nsyft: --key gcpkms://projects/p/x\n"))
    assert "gcpkms://projects/p/x" in plan.argv
    # Not connected: refused, naming the account; a key management service cosign has not.
    with pytest.raises(ValueError, match="HashiCorp Vault account, which is not connected"):
        syft.RUNNER.prepare(_ctx(tmp_path, "attest", library=lib,
                                 task="image: alpine\nsyft: --key hashivault://berry\n"))
    with pytest.raises(ValueError, match="gives --key"):
        syft.RUNNER.prepare(_ctx(tmp_path, "attest", library=lib,
                                 task="image: alpine\nsyft: --key pkcs11:token=x\n"))


def test_attest_needs_a_private_key_and_never_runs_as_a_check(tmp_path, monkeypatch):
    monkeypatch.setattr(syft, "cosign_program", lambda ctx, folder: folder / "cosign")
    lib = _keys(tmp_path / "lib")
    (lib / "cosign.key").unlink()
    with pytest.raises(ValueError, match="cosign private key.*none given"):
        syft.RUNNER.prepare(_ctx(tmp_path, "attest", library=lib, task="image: alpine\n"))
    with pytest.raises(ValueError, match="a check never does"):
        syft.RUNNER.prepare(_ctx(tmp_path, "attest", library=_keys(tmp_path / "l2"),
                                 task="image: alpine\n", as_check=True))


def test_cosign_is_this_platforms_pinned_build_made_runnable_for_the_run(
        tmp_path, monkeypatch):
    windows = sys.platform == "win32"
    name = "cosign.exe" if windows else "cosign"
    store = tmp_path / "store"
    store.mkdir()
    (store / name).write_bytes(b"MZ" if windows else b"\x7fELF")
    (store / name).chmod(0o444)
    asked: list[str] = []
    monkeypatch.setattr(install, "optional_ready", lambda e, n: asked.append(n) or store)
    ctx = _ctx(tmp_path, "attest")
    prog = syft.cosign_program(ctx, tmp_path / "scratch" / "cosign")
    assert asked == [syft.COSIGN[install.platform_key()]]
    if windows:
        # Run where it was fetched (Windows has no permission bits; the jail's read grant lets
        # it run): no copy of its 191 MB in the run.
        assert prog == store / "cosign.exe" and not (tmp_path / "scratch" / "cosign").exists()
    else:
        # Copied into the scratch, executable there (the store's is not).
        assert prog == tmp_path / "scratch" / "cosign" / "cosign"
        assert prog.read_bytes() == b"\x7fELF" and prog.stat().st_mode & 0o111
    monkeypatch.setattr(install, "platform_key", lambda: "freebsd-x64")
    with pytest.raises(ValueError, match="Linux, macOS and Windows, not for freebsd-x64"):
        syft.cosign_program(ctx, tmp_path / "scratch" / "cosign")


def test_attest_where_haskap_carries_no_cosign_says_so_before_asking_for_a_key(
        tmp_path, monkeypatch):
    monkeypatch.setattr(install, "platform_key", lambda: "freebsd-x64")
    # No key in the Library and no image: the platform is what it names, first.
    with pytest.raises(ValueError, match="cosign, which Haskap carries for Linux, macOS and "
                                         "Windows, not for freebsd-x64"):
        syft.RUNNER.prepare(_ctx(tmp_path, "attest", task=""))


# On Windows (x64, and on Arm, which runs the x64 build): syft finds cosign.exe, the shim's
# launcher, first; the pinned cosign.exe is run where it was fetched, read-only to the run.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' cosign and launcher")
@needs_launcher
@pytest.mark.parametrize("platform", ["windows-x64", "windows-arm64"])
def test_attest_on_windows_runs_the_fetched_cosign_behind_the_shims_launcher(
        tmp_path, monkeypatch, platform):
    store = tmp_path / "store"
    store.mkdir()
    (store / "cosign.exe").write_bytes(b"MZ")
    asked: list[str] = []
    monkeypatch.setattr(install, "platform_key", lambda: platform)
    monkeypatch.setattr(install, "optional_ready", lambda e, n: asked.append(n) or store)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"SYFT_ATTEST_PASSWORD": "pw"})
    plan = syft.RUNNER.prepare(_ctx(tmp_path, "attest", library=_keys(tmp_path / "lib"),
                                    task="image: ghcr.io/octo/berries:1.0\n"))
    assert asked == ["cosign-windows-x64"]
    assert plan.env["HASKAP_COSIGN"] == str(store / "cosign.exe")
    assert store in plan.ro and all(not store.is_relative_to(w) for w in plan.rw)
    folder = Path(plan.env["PATH"].split(os.pathsep)[0])
    assert folder == tmp_path / "scratch" / "cosign-bin"
    _launches_the_shim(folder)
    # (The shim asks through Haskap's ask tool, read-only.)
    assert plan.env["HASKAP_INJAIL"] == str(syft.INJAIL) and syft.INJAIL in plan.ro


# ------------------------------------------------------------------ attest: the shim

def _shim():
    spec = importlib.util.spec_from_file_location("haskap_cosign", SHIM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Returns: A stand-in for the pinned cosign in ``folder``, which records its arguments and
#   COSIGN_PASSWORD in ``ran`` and prints "pushed": a #! script, or on Windows (where only an
#   .exe runs as a program) one of Haskap's launcher.
def _fake_cosign(folder: Path, ran: Path) -> Path:
    source = ("import json, os, sys\n"
              f"json.dump({{'argv': sys.argv[1:], 'pw': os.environ.get("
              f"'COSIGN_PASSWORD')}}, open({str(ran)!r}, 'w'))\nprint('pushed')\n")
    if sys.platform == "win32":
        from harness.platform.windows import windows_launcher

        return windows_launcher.write_program(folder / "cosign-stand-in.exe", sys.executable,
                                              source)
    fake = folder / "cosign-stand-in"
    fake.write_text("#!/usr/bin/python3\n" + source, encoding="utf-8")
    fake.chmod(0o755)
    return fake


# Returns: An SBOM as syft gives cosign its predicate (CycloneDX: one package, one file).
def _predicate(folder: Path) -> Path:
    predicate = folder / "syft-attest-123"
    predicate.write_text(json.dumps({"bomFormat": "CycloneDX", "components": [
        {"type": "library", "name": "musl"}, {"type": "file", "name": "f"}]}), encoding="utf-8")
    return predicate


@pytest.mark.parametrize("answer,decision", [
    ({"answered": True, "choice": 0}, "attached"),
    ({"answered": True, "choice": 1}, "declined"),
    ({"answered": False, "why": "no answer"}, "unanswered")])
@needs_launcher
def test_the_shim_asks_first_and_runs_cosign_with_syfts_arguments_only_on_a_yes(
        tmp_path, monkeypatch, answer, decision):
    shim = _shim()
    asked: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(shim, "ask_person", lambda q, c: asked.append((q, c)) or answer)
    ran = tmp_path / "ran.json"
    fake = _fake_cosign(tmp_path, ran)
    predicate = _predicate(tmp_path)
    monkeypatch.setenv("HASKAP_COSIGN", str(fake))
    monkeypatch.setenv("HASKAP_ATTEST_OUT", str(tmp_path / "out"))
    monkeypatch.setenv("COSIGN_PASSWORD", "pw")
    args = ["attest", "ghcr.io/octo/berries:1.0", "--predicate", str(predicate), "--type",
            "cyclonedx", "-y", "--key", "/lib/cosign.key"]
    code = shim.main(args)
    out = tmp_path / "out" / "attest"
    record = json.loads((out / "attestation.json").read_text(encoding="utf-8"))
    [(question, choices)] = asked
    assert choices == ["Attach it", "Don't attach"]
    for words in ("ghcr.io/octo/berries:1.0", "(ghcr.io)", "CycloneDX JSON, 1 package",
                  "cosign.key", "public transparency log"):
        assert words in question, question
    assert record["decision"] == decision and record["packages"] == 1
    assert (out / "sbom.cdx.json").read_text(encoding="utf-8") == predicate.read_text(encoding="utf-8")
    if decision != "attached":
        assert code == 3 and not ran.exists()
        return
    assert code == 0 and json.loads(ran.read_text(encoding="utf-8")) == {"argv": args, "pw": "pw"}
    assert (out / "cosign.log").read_text(encoding="utf-8") == "pushed\n"


def test_the_shim_runs_only_cosign_attest(tmp_path, monkeypatch):
    shim = _shim()
    monkeypatch.setenv("HASKAP_ATTEST_OUT", str(tmp_path))
    monkeypatch.setattr(shim, "ask_person", lambda q, c: pytest.fail("asked"))
    assert shim.main(["sign", "x"]) == 2 and shim.main(["attest", "--key"]) == 2


# The shim's own launcher, found by name on the PATH syft is given and run as syft runs it: it
# asks the person through the run's ask socket (Haskap's ask tool over a Unix socket: Winsock's
# on Windows) and runs cosign with syft's arguments only on their yes. Without an ask tool, or
# a socket to ask, nothing is attached.
@needs_launcher
@pytest.mark.parametrize("choice", [0, 1, None])
def test_the_launcher_asks_through_the_runs_socket_and_runs_cosign_on_a_yes(tmp_path,
                                                                           choice):
    from adapters._shared.jail_path import jail_path
    from harness.entries import ask_person

    launcher = syft.shim_launcher(tmp_path / "cosign-bin")
    ran = tmp_path / "ran.json"
    fake, predicate = _fake_cosign(tmp_path, ran), _predicate(tmp_path)
    args = ["attest", "ghcr.io/octo/berries:1.0", "--predicate", str(predicate), "--type",
            "cyclonedx", "-y", "--key", str(tmp_path / "lib" / "cosign.key")]
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    env = {**os.environ, "PATH": jail_path(launcher.parent), "HASKAP_COSIGN": str(fake),
           "HASKAP_ATTEST_OUT": str(tmp_path / "out"), "COSIGN_PASSWORD": "pw",
           "HASKAP_INJAIL": str(syft.INJAIL)}
    env.pop("HASKAP_ASK_SOCKET", None)
    found = shutil.which("cosign", path=env["PATH"])
    assert found is not None and Path(found).parent == launcher.parent
    stop = threading.Event()
    answered = _answering(run_dir, choice or 0, stop)
    try:
        with ask_person.serve(run_dir, entry_id="syft") as svc:
            if choice is not None:
                env["HASKAP_ASK_SOCKET"] = str(svc.path)
            got = subprocess.run([found, *args], env=env, capture_output=True, timeout=120,
                                 check=False)
    finally:
        stop.set()
    record = json.loads((tmp_path / "out" / "attest" / "attestation.json")
                        .read_text(encoding="utf-8"))
    if choice is None:
        # (No socket: the run cannot ask, so nothing is signed or pushed.)
        assert got.returncode == 3 and record["decision"] == "unanswered" and not ran.exists()
        assert "no way to ask" in record["why"] and not answered
        return
    [q] = answered
    assert "ghcr.io/octo/berries:1.0" in q["question"] and "1 package" in q["question"]
    assert [c["label"] for c in q["choices"]] == ["Attach it", "Don't attach"]
    if choice == 1:
        assert got.returncode == 3 and record["decision"] == "declined" and not ran.exists()
        return
    assert got.returncode == 0, got.stderr.decode(errors="replace")
    assert record["decision"] == "attached" and record["cosign_exit"] == 0
    assert json.loads(ran.read_text(encoding="utf-8")) == {"argv": args, "pw": "pw"}


@pytest.mark.parametrize("code,record,status,words", [
    (0, {"decision": "attached", "format": "Syft JSON", "packages": 3, "key": "cosign.key"},
     "completed", "attached a signed SBOM (Syft JSON, 3 packages)"),
    (1, {"decision": "declined"}, "completed", "you chose not to"),
    (1, {"decision": "unanswered"}, "completed", "not answered"),
    (1, {"decision": "failed"}, "failed", "cosign failed"),
    (1, None, "failed", "status 1")])
def test_attest_outcomes(tmp_path, code, record, status, words):
    ctx = _ctx(tmp_path, "attest")
    if record is not None:
        (ctx.outputs_dir / "attest").mkdir(parents=True)
        (ctx.outputs_dir / "attest" / "attestation.json").write_text(json.dumps(
            {"image": "ghcr.io/octo/berries:1.0", **record}), encoding="utf-8")
    got = syft.RUNNER.interpret(ctx, code, (), ())
    assert got.status == status and words in got.detail, got


# ------------------------------------------------------------------ jailed

def _ready() -> bool:
    e = registry.entries().get("syft")
    return e is not None and install.installed(e) is not None and _bwrap_works()


def _cosign_here() -> Path | None:
    name = syft.COSIGN.get(install.platform_key())
    if name is None:
        return None
    where = install.optional_ready(_entry(), name)
    return where / _entry().manifest.install.optional_data[name].files[0].to if where else None


@pytest.mark.skipif(not _ready(), reason="syft is not installed here, or no sandbox")
def test_syft_converts_a_library_sbom_jailed(tmp_path):
    from tests.entries.test_scanner_entries import scan

    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "app.cdx.json").write_text(json.dumps({
        "bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
        "components": [{"type": "library", "name": "left-pad", "version": "1.3.0",
                        "purl": "pkg:npm/left-pad@1.3.0"},
                       {"type": "library", "name": "requests", "version": "2.31.0",
                        "purl": "pkg:pypi/requests@2.31.0"}]}), encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("formats: syft-json, spdx-tag-value\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, out, _gate = scan("syft", ws, tmp_path, point_id="convert",
                               inputs={"task": task, "library": lib})
    assert outcome.status == "completed", outcome
    spdx = json.loads((out / syft.SPDX).read_text(encoding="utf-8"))
    assert {"left-pad", "requests"} <= {p["name"] for p in spdx["packages"]}
    assert syft.count_packages(json.loads((out / syft.CYCLONEDX).read_text(encoding="utf-8"))) == 2
    native = json.loads((out / "formats" / "sbom.syft.json").read_text(encoding="utf-8"))
    assert {a["name"] for a in native["artifacts"]} == {"left-pad", "requests"}
    assert "PackageName: left-pad" in (out / "formats" / "sbom.spdx").read_text(encoding="utf-8")
    assert "converted the SBOM (2 packages)" in outcome.detail


# --- stand-ins: a container registry (TLS, a Basic login) and Sigstore's TUF repository

REG_NAME, REG_ADDR = "registry.haskap-stand-in.org", "203.0.113.20"
TUF_NAME, TUF_ADDR = "tuf.haskap-stand-in.org", "203.0.113.21"
LOGIN = ("octo", "push-token")
REPO, TAG = "octo/berries", "1.0"
OS_RELEASE = 'ID=alpine\nVERSION_ID=3.20.0\nNAME="Alpine Linux"\n'
APK_DB = ("P:musl\nV:1.2.5-r0\nA:x86_64\nL:MIT\no:musl\nT:the musl c library\n\n"
          "P:busybox\nV:1.36.1-r29\nA:x86_64\nL:GPL-2.0-only\no:busybox\nT:Size optimized "
          "toolbox\n\n")


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class _Registry(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    blobs: ClassVar[dict[str, bytes]] = {}
    manifests: ClassVar[dict[tuple[str, str], tuple[bytes, str]]] = {}
    uploads: ClassVar[dict[str, bytearray]] = {}
    log: ClassVar[list[tuple[str, str, bool]]] = []

    def log_message(self, *a) -> None:
        pass

    def _body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            data = b""
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if not size:
                    self.rfile.readline()
                    return data
                data += self.rfile.read(size)
                self.rfile.readline()
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _send(self, code: int, body: bytes = b"", headers: dict | None = None) -> None:
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _handle(self) -> None:
        body = self._body() if self.command in ("PUT", "PATCH", "POST") else b""
        want = "Basic " + base64.b64encode(":".join(LOGIN).encode()).decode()
        authed = self.headers.get("Authorization") == want
        u = urlparse(self.path)
        path, q = u.path, parse_qs(u.query)
        self.log.append((self.command, path, authed))
        if not authed:
            return self._send(401, b'{"errors":[{"code":"UNAUTHORIZED"}]}',
                              {"WWW-Authenticate": 'Basic realm="stand-in"',
                               "Content-Type": "application/json"})
        if path in ("/v2/", "/v2"):
            return self._send(200, b"{}", {"Content-Type": "application/json"})
        m = re.fullmatch(r"/v2/(.+)/blobs/uploads/(.*)", path)
        if m:
            repo, uid = m.groups()
            if self.command == "POST":
                if q.get("digest"):
                    self.blobs[q["digest"][0]] = body
                    return self._send(201, headers={"Docker-Content-Digest": q["digest"][0]})
                uid = f"u{len(self.uploads)}"
                self.uploads[uid] = bytearray(body)
                return self._send(202, headers={"Location": f"/v2/{repo}/blobs/uploads/{uid}",
                                                "Range": "0-0", "Docker-Upload-UUID": uid})
            self.uploads[uid] += body
            if self.command == "PATCH":
                return self._send(202, headers={
                    "Location": f"/v2/{repo}/blobs/uploads/{uid}",
                    "Range": f"0-{max(len(self.uploads[uid]) - 1, 0)}"})
            digest = q["digest"][0]
            data = bytes(self.uploads.pop(uid))
            assert _sha(data) == digest
            self.blobs[digest] = data
            return self._send(201, headers={"Location": f"/v2/{repo}/blobs/{digest}",
                                            "Docker-Content-Digest": digest})
        m = re.fullmatch(r"/v2/(.+)/(manifests|blobs|referrers)/(.+)", path)
        if not m:
            return self._send(404)
        repo, kind, ref = m.groups()
        if kind == "blobs":
            if ref not in self.blobs:
                return self._send(404, b'{"errors":[{"code":"BLOB_UNKNOWN"}]}')
            return self._send(200, self.blobs[ref], {"Docker-Content-Digest": ref,
                                                     "Content-Type": "application/octet-stream"})
        if kind == "referrers":
            found = []
            for (r, key), (data, media) in self.manifests.items():
                doc = json.loads(data)
                if r == repo and key.startswith("sha256:") \
                        and (doc.get("subject") or {}).get("digest") == ref:
                    found.append({"mediaType": media, "digest": key, "size": len(data),
                                  "artifactType": doc.get("artifactType", ""),
                                  "annotations": doc.get("annotations", {})})
            index = json.dumps({"schemaVersion": 2, "manifests": found,
                                "mediaType": "application/vnd.oci.image.index.v1+json"})
            return self._send(200, index.encode(),
                              {"Content-Type": "application/vnd.oci.image.index.v1+json"})
        if self.command == "PUT":
            media = self.headers.get("Content-Type", "")
            digest = _sha(body)
            self.manifests[(repo, ref)] = self.manifests[(repo, digest)] = (body, media)
            subject = (json.loads(body).get("subject") or {}).get("digest")
            return self._send(201, headers={"Docker-Content-Digest": digest,
                                            "Location": f"/v2/{repo}/manifests/{digest}",
                                            **({"OCI-Subject": subject} if subject else {})})
        if (repo, ref) not in self.manifests:
            return self._send(404, b'{"errors":[{"code":"MANIFEST_UNKNOWN"}]}',
                              {"Content-Type": "application/json"})
        data, media = self.manifests[(repo, ref)]
        return self._send(200, data, {"Content-Type": media, "Docker-Content-Digest": _sha(data)})

    do_GET = do_HEAD = do_PUT = do_PATCH = do_POST = _handle


# Returns: The stand-in image's manifest digest, its blobs and manifest put in the registry: an
#   Alpine-like layer (os-release and an apk database of two packages).
def _push_image() -> str:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as t:
        for name, text in (("etc/os-release", OS_RELEASE), ("lib/apk/db/installed", APK_DB)):
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mtime = len(data), 1_700_000_000
            t.addfile(info, io.BytesIO(data))
    layer = gzip.compress(raw.getvalue(), mtime=0)
    config = json.dumps({"architecture": "amd64", "os": "linux", "config": {},
                         "rootfs": {"type": "layers", "diff_ids": [_sha(raw.getvalue())]}
                         }).encode()
    manifest = json.dumps({
        "schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                   "digest": _sha(config), "size": len(config)},
        "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                    "digest": _sha(layer), "size": len(layer)}]}).encode()
    _Registry.blobs.update({_sha(layer): layer, _sha(config): config})
    media = "application/vnd.oci.image.manifest.v1+json"
    _Registry.manifests[(REPO, TAG)] = _Registry.manifests[(REPO, _sha(manifest))] = (
        manifest, media)
    return _sha(manifest)


def _canonical(doc) -> bytes:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


# Returns: {path: bytes} of a TUF repository of one ed25519 key (every role), whose one target
#   is a Sigstore signing configuration that names no service (no transparency log, no
#   timestamp authority, no certificate authority); "root.json" is its trusted root.
def _tuf_repo() -> dict[str, bytes]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(serialization.Encoding.Raw,
                                           serialization.PublicFormat.Raw).hex()
    keydoc = {"keytype": "ed25519", "scheme": "ed25519", "keyval": {"public": public}}
    keyid = hashlib.sha256(_canonical(keydoc)).hexdigest()
    expires = (datetime.now(UTC) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def signed(doc: dict) -> bytes:
        doc = {"spec_version": "1.0.31", "version": 1, "expires": expires, **doc}
        sig = key.sign(_canonical(doc)).hex()
        return json.dumps({"signed": doc, "signatures": [{"keyid": keyid, "sig": sig}]}).encode()

    config = json.dumps({"mediaType": "application/vnd.dev.sigstore.signingconfig.v0.2+json"
                         }).encode()
    targets = {"signing_config.v0.2.json": {"length": len(config), "hashes": {
        "sha256": hashlib.sha256(config).hexdigest()}}}
    role = {"keyids": [keyid], "threshold": 1}
    files = {
        "root.json": signed({"_type": "root", "consistent_snapshot": False,
                             "keys": {keyid: keydoc},
                             "roles": dict.fromkeys(("root", "snapshot", "targets",
                                                     "timestamp"), role)}),
        "targets.json": signed({"_type": "targets", "targets": targets}),
    }
    files["snapshot.json"] = signed({"_type": "snapshot", "meta": {"targets.json": {
        "version": 1}}})
    files["timestamp.json"] = signed({"_type": "timestamp", "meta": {"snapshot.json": {
        "version": 1}}})
    files["targets/signing_config.v0.2.json"] = config
    files[f"targets/{hashlib.sha256(config).hexdigest()}.signing_config.v0.2.json"] = config
    return files


class _Tuf(http.server.BaseHTTPRequestHandler):
    files: ClassVar[dict[str, bytes]] = {}
    paths: ClassVar[list[str]] = []

    def log_message(self, *a) -> None:
        pass

    def do_GET(self) -> None:
        path = urlparse(self.path).path.lstrip("/")
        self.paths.append(path)
        data = self.files.get(path)
        self.send_response(200 if data is not None else 404)
        self.send_header("Content-Length", str(len(data or b"")))
        self.end_headers()
        self.wfile.write(data or b"")


# Returns: (CA bundle path, server SSL context) for a certificate of REG_NAME, made here.
def _tls(folder: Path) -> tuple[Path, ssl.SSLContext]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    now = datetime.now(UTC)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Haskap stand-in CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(1)
          .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .sign(ca_key, hashes.SHA256()))
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, REG_NAME)]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(2)
            .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(REG_NAME)]),
                           critical=False)
            .sign(ca_key, hashes.SHA256()))
    folder.mkdir(parents=True, exist_ok=True)
    bundle = folder / "ca.pem"
    bundle.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (folder / "server.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "server.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "server.pem", folder / "server.key")
    return bundle, context


# Makes a cosign key pair (cosign.key, encrypted with ``password``, and cosign.pub) in
# ``folder`` with the pinned cosign, in a jail with no network: a copy made executable, or on
# Windows (no permission bits: the jail's read grant lets it run) the fetched one itself.
def _key_pair(cosign: Path, folder: Path, password: str) -> None:
    from harness.runtime import jail

    folder.mkdir(parents=True, exist_ok=True)
    prog = cosign if os.name == "nt" else folder.parent / "cosign-keygen"
    if prog != cosign:
        shutil.copyfile(cosign, prog)
        prog.chmod(0o755)
    spec = jail.JailSpec(chdir=folder, mounts=(jail.ro(prog), jail.rw(folder),
                                               jail.setenv("COSIGN_PASSWORD", password),
                                               jail.setenv("HOME", folder)))
    argv = jail.argv(spec, [str(prog), "generate-key-pair"], missing=RuntimeError())
    got = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False)
    if prog != cosign:
        prog.unlink()
    assert got.returncode == 0 and (folder / "cosign.key").is_file(), got.stderr[-2000:]
    (folder.parent / "pub").mkdir()
    (folder / "cosign.pub").rename(folder.parent / "pub" / "cosign.pub")


def _answering(run_dir: Path, choice: int, stop: threading.Event) -> list[dict]:
    from harness.entries import ask_person

    answered: list[dict] = []

    def loop():
        while not stop.is_set():
            for q in ask_person.pending(run_dir):
                if all(a["id"] != q["id"] for a in answered):
                    ask_person.answer(run_dir, q["id"], choice=choice)
                    answered.append(q)
            time.sleep(0.2)

    threading.Thread(target=loop, daemon=True).start()
    return answered


# Returns: ``plan`` trusting the stand-ins, for a test alone: the registry's CA (``trust``'s
#   ca.pem) and the TUF repository cosign reads its signing configuration from (its TUF_MIRROR
#   and TUF_ROOT_JSON, root.json). Go reads a CA from SSL_CERT_FILE on Linux and macOS; on
#   Windows it trusts Windows' certificate store alone, so there syft is given it as its own
#   registry CA (SYFT_REGISTRY_CA_CERT) and the pinned cosign as its --registry-cacert, by a
#   stand-in for it in ``trust`` (Haskap's launcher) that runs it with that option added.
def _trusting(plan, trust: Path):
    ca = str(trust / "ca.pem")
    env = {**plan.env, "SSL_CERT_FILE": ca, "TUF_MIRROR": f"http://{TUF_NAME}",
           "TUF_ROOT_JSON": str(trust / "root.json")}
    if sys.platform == "win32":
        from harness.platform.windows import windows_launcher
        from harness.subscription import codex_runtime

        cosign = windows_launcher.write_program(
            trust / "cosign-trusting.exe", codex_runtime.system_python(),
            "import subprocess, sys\n"
            f"sys.exit(subprocess.call([{plan.env['HASKAP_COSIGN']!r}, *sys.argv[1:], "
            f"'--registry-cacert', {ca!r}]))\n")
        env.update({"SYFT_REGISTRY_CA_CERT": ca, "HASKAP_COSIGN": str(cosign)})
    return dataclasses.replace(plan, ro=(*plan.ro, trust), env=env)


def _serve(handler, context: ssl.SSLContext | None = None):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    if context is not None:
        server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# Its whole attest, jailed through Haskap's real run path: syft pulls the stand-in image on the
# person's login, makes its SBOM, and runs "cosign"; the shim asks the person; on yes the
# pinned cosign signs the SBOM with their key (its password from their cosign-key account)
# and pushes it to the image's repository on their login, as an OCI referrer of the image
# whose bundle's DSSE signature the key's public half verifies; on no, nothing is pushed.
@pytest.mark.skipif(not _ready() or _cosign_here() is None,
                    reason="syft or its cosign is not installed here, or no sandbox")
@pytest.mark.parametrize("choice", [0, 1])
def test_syft_attests_a_registry_image_with_the_persons_key_on_their_yes(
        tmp_path, monkeypatch, choice):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    from harness.entries import run as entry_run
    from harness.entries import way_out
    from harness.runtime import browser_gate, proxy

    _Registry.blobs, _Registry.manifests, _Registry.uploads, _Registry.log = {}, {}, {}, []
    digest = _push_image()
    _Tuf.files, _Tuf.paths = _tuf_repo(), []
    bundle, context = _tls(tmp_path / "tls")
    reg, tuf = _serve(_Registry, context), _serve(_Tuf)
    real = browser_gate.vetted

    # The stand-ins' names (as the jail's TLS server name or Host header gives them) and
    # addresses, each on its one port, reach the stand-ins on loopback.
    def vetted(host, port, *, local):
        if host in (REG_NAME, REG_ADDR) and port == 443:
            return ((socket.AF_INET, ("127.0.0.1", reg.server_address[1])),), ""
        if host in (TUF_NAME, TUF_ADDR) and port == 80:
            return ((socket.AF_INET, ("127.0.0.1", tuf.server_address[1])),), ""
        if host in (REG_NAME, TUF_NAME):
            return ((socket.AF_INET, (REG_ADDR if host == REG_NAME else TUF_ADDR, port)),), ""
        return real(host, port, local=local)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    keys = tmp_path / "library"
    _key_pair(_cosign_here(), keys, "berry-pw")
    trust = tmp_path / "trust"
    trust.mkdir()
    (trust / "root.json").write_bytes(_Tuf.files["root.json"])
    shutil.copyfile(bundle, trust / "ca.pem")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "SYFT_REGISTRY_AUTH_AUTHORITY": REG_NAME, "SYFT_REGISTRY_AUTH_USERNAME": LOGIN[0],
        "SYFT_REGISTRY_AUTH_PASSWORD": LOGIN[1], "SYFT_ATTEST_PASSWORD": "berry-pw"})

    # The stand-ins' trust, for this test alone (_trusting).
    class Runner:
        def prepare(self, ctx):
            return _trusting(syft.RUNNER.prepare(ctx), trust)

        def interpret(self, *a):
            return syft.RUNNER.interpret(*a)

    load = entry_run.load_runner
    monkeypatch.setattr(entry_run, "load_runner",
                        lambda e: Runner() if e.id == "syft" else load(e))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text(f"image: {REG_NAME}/{REPO}:{TAG}\nformats: cyclonedx-json\n", encoding="utf-8")

    class Checker:
        def __init__(self) -> None:
            self.run_dir = run_dir

        async def check(self, action, **kw):
            raise AssertionError("syft runs no command to check")

    stop = threading.Event()
    answered = _answering(run_dir, choice, stop)
    ptmp = Path(tempfile.mkdtemp(prefix="hxy-", dir="/tmp" if os.name != "nt" else None))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "syft", "attest", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=0,
            provider="", workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task, "library": keys},
            connection="api_key", model="", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        stop.set()
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
        reg.shutdown()
        tuf.shutdown()
    out = tmp_path / "out" / "attest"
    log = (out / "cosign.log").read_text(encoding="utf-8") if (out / "cosign.log").is_file() else ""
    assert outcome.status == "completed", (outcome, log, _Registry.log[-5:], _Tuf.paths)
    # The person was asked, with what it would attach; the SBOM it made is kept.
    [q] = answered
    # (Its packages: musl and busybox, and the Alpine release they are of.)
    assert f"{REG_NAME}/{REPO}:{TAG}" in q["question"] and "3 packages" in q["question"]
    sbom = json.loads((out / "sbom.cdx.json").read_text(encoding="utf-8"))
    assert {c["name"] for c in sbom["components"] if c["type"] == "library"} >= {
        "musl", "busybox"}
    # syft pulled the image on the person's login.
    assert ("GET", f"/v2/{REPO}/manifests/{TAG}", True) in _Registry.log or \
        ("GET", f"/v2/{REPO}/manifests/{digest}", True) in _Registry.log
    pushed = [m for m in _Registry.log if m[0] in ("PUT", "POST", "PATCH")]
    record = json.loads((out / "attestation.json").read_text(encoding="utf-8"))
    if choice == 1:
        assert pushed == [] and record["decision"] == "declined" and not log
        assert "you chose not to" in outcome.detail
        return
    assert record["decision"] == "attached" and "attached a signed SBOM" in outcome.detail
    assert all(authed for _m, _p, authed in pushed[1:]) and pushed
    # The attestation is the image's OCI referrer, a Sigstore bundle of a DSSE envelope.
    referrers = [json.loads(data) for (r, k), (data, _m) in _Registry.manifests.items()
                 if r == REPO and k.startswith("sha256:")
                 and (json.loads(data).get("subject") or {}).get("digest") == digest]
    [ref] = referrers
    assert ref["annotations"]["dev.sigstore.bundle.predicateType"] == \
        "https://cyclonedx.org/bom"
    sig_bundle = json.loads(_Registry.blobs[ref["layers"][0]["digest"]])
    envelope = sig_bundle["dsseEnvelope"]
    payload = base64.b64decode(envelope["payload"])
    statement = json.loads(payload)
    assert statement["subject"][0]["digest"]["sha256"] == digest.removeprefix("sha256:")
    assert {c["name"] for c in statement["predicate"]["components"]
            if c["type"] == "library"} >= {"musl", "busybox"}
    # Signed with the person's key: the DSSE signature over its PAE checks with cosign.pub.
    ptype = envelope["payloadType"].encode()
    pae = b"DSSEv1 %d %s %d %s" % (len(ptype), ptype, len(payload), payload)
    public = serialization.load_pem_public_key((tmp_path / "pub" / "cosign.pub").read_bytes())
    public.verify(base64.b64decode(envelope["signatures"][0]["sig"]), pae,
                  ec.ECDSA(hashes.SHA256()))
    # No transparency log in the stand-in's signing configuration, so no entry.
    assert not sig_bundle.get("verificationMaterial", {}).get("tlogEntries")
    # Every connection went through the way out and is in the run's record.
    rows = [r for r in way_out.rows(run_dir) if r["allowed"]]
    assert any(REG_NAME in r["target"] for r in rows) and any(TUF_NAME in r["target"]
                                                              for r in rows), rows


# A stand-in HashiCorp Vault's transit engine (its HTTP API as cosign's hashivault provider
# calls it): one ECDSA P-256 key, "berry", whose public key it gives and with which it signs a
# digest, on its token alone; every request recorded.
class _Vault(http.server.BaseHTTPRequestHandler):
    key = None
    token = "hvs.berry-token"
    log: ClassVar[list] = []

    def log_message(self, *_a):
        pass

    def _send(self, code: int, doc: dict) -> None:
        body = json.dumps(doc).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self) -> None:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, utils

        n = int(self.headers.get("Content-Length") or 0)
        doc = json.loads(self.rfile.read(n) or b"{}")
        authed = self.headers.get("X-Vault-Token") == self.token
        self.log.append((self.command, self.path, authed))
        if not authed:
            return self._send(403, {"errors": ["permission denied"]})
        if self.command == "GET" and self.path == "/v1/transit/keys/berry":
            pem = self.key.public_key().public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo).decode()
            return self._send(200, {"data": {"type": "ecdsa-p256", "latest_version": 1,
                                             "keys": {"1": {"name": "P-256",
                                                            "public_key": pem}}}})
        if self.command in ("PUT", "POST") and self.path == "/v1/transit/sign/berry/sha2-256":
            digest = base64.b64decode(doc["input"])
            sig = self.key.sign(digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
            return self._send(200, {"data": {
                "signature": "vault:v1:" + base64.b64encode(sig).decode(), "key_version": 1}})
        if self.command in ("PUT", "POST") and self.path.startswith(
                "/v1/transit/verify/berry"):
            from cryptography.exceptions import InvalidSignature

            sig = base64.b64decode(doc["signature"].split(":", 2)[2])
            try:
                self.key.public_key().verify(sig, base64.b64decode(doc["input"]),
                                             ec.ECDSA(utils.Prehashed(hashes.SHA256())))
                valid = True
            except InvalidSignature:
                valid = False
            return self._send(200, {"data": {"valid": valid}})
        return self._send(404, {"errors": []})

    do_GET = do_PUT = do_POST = _handle


# Its attest with a key in the person's own HashiCorp Vault (syft: --key hashivault://berry, the
# hashicorp-vault account's address and token), jailed through Haskap's real run path: the
# Vault reached at the address the account names (network.account_ports VAULT_ADDR, here on
# this computer's loopback, listened for in the jail), the SBOM's DSSE envelope signed there,
# pushed to the stand-in registry on the person's yes; checked against the Vault key's public
# half.
@pytest.mark.skipif(not _ready() or _cosign_here() is None,
                    reason="syft or its cosign is not installed here, or no sandbox")
def test_syft_attests_with_a_key_in_the_persons_vault(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    from harness.entries import run as entry_run
    from harness.runtime import browser_gate, proxy

    _Registry.blobs, _Registry.manifests, _Registry.uploads, _Registry.log = {}, {}, {}, []
    digest = _push_image()
    _Tuf.files, _Tuf.paths = _tuf_repo(), []
    _Vault.key, _Vault.log = ec.generate_private_key(ec.SECP256R1()), []
    bundle, context = _tls(tmp_path / "tls")
    reg, tuf, vault = _serve(_Registry, context), _serve(_Tuf), _serve(_Vault)
    real = browser_gate.vetted

    def vetted(host, port, *, local):
        if host in (REG_NAME, REG_ADDR) and port == 443:
            return ((socket.AF_INET, ("127.0.0.1", reg.server_address[1])),), ""
        if host in (TUF_NAME, TUF_ADDR) and port == 80:
            return ((socket.AF_INET, ("127.0.0.1", tuf.server_address[1])),), ""
        if host in (REG_NAME, TUF_NAME):
            return ((socket.AF_INET, (REG_ADDR if host == REG_NAME else TUF_ADDR, port)),), ""
        return real(host, port, local=local)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    trust = tmp_path / "trust"
    trust.mkdir()
    (trust / "root.json").write_bytes(_Tuf.files["root.json"])
    shutil.copyfile(bundle, trust / "ca.pem")
    vault_addr = f"http://127.0.0.1:{vault.server_address[1]}"
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "SYFT_REGISTRY_AUTH_AUTHORITY": REG_NAME, "SYFT_REGISTRY_AUTH_USERNAME": LOGIN[0],
        "SYFT_REGISTRY_AUTH_PASSWORD": LOGIN[1], "VAULT_ADDR": vault_addr,
        "VAULT_TOKEN": _Vault.token})
    monkeypatch.setattr(accounts, "files_for", lambda _m: {})

    class Runner:
        def prepare(self, ctx):
            return _trusting(syft.RUNNER.prepare(ctx), trust)

        def interpret(self, *a):
            return syft.RUNNER.interpret(*a)

    load = entry_run.load_runner
    monkeypatch.setattr(entry_run, "load_runner",
                        lambda e: Runner() if e.id == "syft" else load(e))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text(f"image: {REG_NAME}/{REPO}:{TAG}\nformats: cyclonedx-json\n"
                    "syft: --key hashivault://berry\n", encoding="utf-8")

    class Checker:
        def __init__(self) -> None:
            self.run_dir = run_dir

        async def check(self, action, **kw):
            raise AssertionError("syft runs no command to check")

    stop = threading.Event()
    answered = _answering(run_dir, 0, stop)
    ptmp = Path(tempfile.mkdtemp(prefix="hxy-", dir="/tmp" if os.name != "nt" else None))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "syft", "attest", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=0,
            provider="", workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="", checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        stop.set()
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
        for server in (reg, tuf, vault):
            server.shutdown()
    out = tmp_path / "out" / "attest"
    log = (out / "cosign.log").read_text(encoding="utf-8") if (out / "cosign.log").is_file() else ""
    assert outcome.status == "completed", (outcome, log, _Vault.log, _Registry.log[-5:])
    # The person was asked, naming the Vault's key.
    [q] = answered
    assert "hashivault://berry" in q["question"]
    assert json.loads((out / "attestation.json").read_text(encoding="utf-8"))["key"] == "hashivault://berry"
    # The Vault signed it, on the account's token.
    assert ("PUT", "/v1/transit/sign/berry/sha2-256", True) in _Vault.log or \
        ("POST", "/v1/transit/sign/berry/sha2-256", True) in _Vault.log, _Vault.log
    referrers = [json.loads(data) for (r, k), (data, _m) in _Registry.manifests.items()
                 if r == REPO and k.startswith("sha256:")
                 and (json.loads(data).get("subject") or {}).get("digest") == digest]
    [ref] = referrers
    envelope = json.loads(_Registry.blobs[ref["layers"][0]["digest"]])["dsseEnvelope"]
    payload = base64.b64decode(envelope["payload"])
    ptype = envelope["payloadType"].encode()
    pae = b"DSSEv1 %d %s %d %s" % (len(ptype), ptype, len(payload), payload)
    _Vault.key.public_key().verify(base64.b64decode(envelope["signatures"][0]["sig"]), pae,
                                   ec.ECDSA(hashes.SHA256()))
