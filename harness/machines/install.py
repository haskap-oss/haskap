# harness/machines/install.py
# Purpose: Installs the machines layer's two pinned programs into their own folders under the
#   toolchains, each checked before it is used:
#   * the Incus client (config/toolchains.yaml incus:): the release's static binary for this
#     machine, its size and sha256 checked while it is downloaded (from Haskap's mirror only
#     when the original cannot serve it, by the same sha256), then the marker written and the
#     folder renamed into place;
#   * Ansible (ansible:): uv makes an environment on the pinned CPython (which uv checks against
#     the digests built into it) and installs config/machines/ansible-requirements.txt into it
#     with --require-hashes, wheels only; the marker is the lockfile's sha256.
#   Neither updates itself; a new pin is a change in config/toolchains.yaml.
# Used by: harness.runtime.toolchain_install (INSTALLERS "incus", "ansible": `./setup.sh install
#   incus` / `ansible`), harness.machines.setup, tests/machines.

from __future__ import annotations

import hashlib
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from harness.machines import incus
from harness.runtime import file_lock, toolchains
from harness.runtime.toolchain_install import (
    InstallError,
    _note_fetched,
    _original_or_mirror,
    _refuse,
    _require_pin,
)


# Installs the pinned Incus client unless incus.client() reports it.
# Returns: A line for the person.
# Errors: InstallError when it is not pinned for this machine or the download is not the pinned
#   file (nothing installed then).
def install_incus(*, opener=urllib.request.urlopen) -> str:
    decl = incus.decl()
    found = incus.client()
    if found is not None:
        return f"Incus client {decl['version']} is installed at {found}"
    if toolchains.is_darwin():
        _refuse("refused: Haskap's Incus client is pinned for Linux only")
    _require_pin("incus", decl)
    dest = incus.home()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        new = Path(tmp) / "incus"
        new.mkdir()
        binary = new / str(decl.get("binary") or "incus")

        def attempt(url: str) -> None:
            size, h = 0, hashlib.sha256()
            with opener(url, timeout=300) as resp, open(binary, "wb") as fh:
                for chunk in iter(lambda: resp.read(1 << 20), b""):
                    size += len(chunk)
                    if size > int(decl.get("size") or 0):
                        _refuse(f"refused: {url} is larger than its pinned size")
                    h.update(chunk)
                    fh.write(chunk)
            if size != int(decl.get("size") or 0) or h.hexdigest() != decl["sha256"]:
                _refuse(f"refused: {Path(url).name} is not the pinned Incus client "
                        f"(sha256 {h.hexdigest()})")

        came = _original_or_mirror(decl["url"], decl["sha256"], attempt)
        binary.chmod(0o755)
        (new / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
        _note_fetched(new, decl["url"], came)
        file_lock.rmtree(dest, ignore_errors=True)
        new.rename(dest)
    return (f"Incus client {decl['version']} installed at {dest} (its size and sha256 "
            "checked)")


# Returns: The Ansible declaration (config/toolchains.yaml ansible:).
def ansible_decl() -> dict:
    return dict(toolchains.declared().get("ansible") or {})


# Returns: The lockfile's path and sha256.
def _lock() -> tuple[Path, str]:
    from harness.paths import harness_root

    p = harness_root() / str(ansible_decl().get("requirements") or "")
    if not p.is_file():
        raise InstallError("refused: config/toolchains.yaml (ansible) names no lockfile")
    return p, hashlib.sha256(p.read_bytes()).hexdigest()


# Returns: The folder Ansible is installed in.
def ansible_home() -> Path:
    d = ansible_decl()
    return toolchains.install_root() / f"ansible-{d.get('version', '')}-{toolchains.machine()}"


# Returns: The pinned ansible-playbook when it is installed from the current lockfile, else None.
def ansible_playbook() -> Path | None:
    try:
        _p, digest = _lock()
    except InstallError:
        return None
    home = ansible_home()
    exe = home / "env" / "bin" / "ansible-playbook"
    try:
        marker = (home / toolchains.MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return exe if exe.is_file() and marker == digest else None


# Returns: The argv of the two uv calls making the environment ``env`` on ``python`` and
#   installing ``lock`` into it (hash-checked, wheels only).
def ansible_calls(uv: Path, python: str, env: Path, lock: Path) -> list[list[str]]:
    return [[str(uv), "venv", "--python", f"cpython@{python}", "--no-config",
             "--managed-python", "--relocatable", str(env)],
            [str(uv), "pip", "install", "--no-config", "--python", str(env / "bin" / "python"),
             "--require-hashes", "--only-binary", ":all:", "--no-deps", "-r", str(lock)]]


# Installs the pinned Ansible unless ansible_playbook() reports it.
# Returns: A line for the person.
# Errors: InstallError when uv is not installed or either uv call fails.
def install_ansible(*, runner=subprocess.run) -> str:
    found = ansible_playbook()
    d = ansible_decl()
    if found is not None:
        return f"Ansible {d['version']} is installed at {found}"
    uv = toolchains.pinned_uv()
    if uv is None:
        _refuse("refused: Ansible is installed with Haskap's pinned uv, which is not installed "
                "(./setup.sh install uv)")
    lock, digest = _lock()
    dest = ansible_home()
    dest.parent.mkdir(parents=True, exist_ok=True)
    from harness.runtime.run_env import subprocess_env

    env = subprocess_env(harness_tools=False)
    env.pop("VIRTUAL_ENV", None)
    env["UV_PYTHON_DOWNLOADS"] = "automatic"
    env["UV_PYTHON_INSTALL_DIR"] = str(toolchains.install_root() / "uv-python")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        # uv's cache in this folder, not the person's ~/.cache/uv: removed with it.
        env["UV_CACHE_DIR"] = str(Path(tmp) / "uv-cache")
        new = Path(tmp) / "ansible"
        new.mkdir()
        for argv in ansible_calls(uv, str(d.get("python") or ""), new / "env", lock):
            p = runner(argv, env=env, capture_output=True, text=True, timeout=1200, check=False)
            if p.returncode != 0:
                err = [ln for ln in (p.stderr or "").splitlines() if ln.strip()][-1:]
                _refuse(f"refused: installing Ansible failed: {err[0] if err else 'uv failed'}")
        (new / toolchains.MARKER).write_text(digest + "\n", encoding="utf-8")
        if not (new / "env" / "bin" / "ansible-playbook").is_file():
            _refuse("refused: the Ansible environment has no ansible-playbook")
        file_lock.rmtree(dest, ignore_errors=True)
        # Made --relocatable, so it runs from its final folder.
        new.rename(dest)
    return f"Ansible {d['version']} installed at {dest} (every package's sha256 checked)"

