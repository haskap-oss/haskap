# tests/entries/test_install_environments.py
# Purpose: Checks an entry's other Python environments (install.environments): each is built
#   at install time into envs/<name>/ from its own hash-locked lockfile and is part of the pin;
#   a package published only as source is fetched by its sha256 and built into a wheel in a
#   jail with no network on the pinned Zig (harness.entries.py_source_build), then installed into
#   the environment, which holds no build tool; an archive whose sha256 differs installs
#   nothing.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No real package index is reached: the local index stand-in serves a tiny wheel, the release
# stand-in the source archive (an in-tree build backend that compiles one C file with $CC).

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import tarfile

import pytest
import yaml

from harness.entries import install, manifest, registry, py_source_build
from harness.runtime import toolchains
from harness.runtime.toolchain_install import InstallError
from tests.entries.test_install import _can_install, entry_with_index  # noqa: F401
from tests.support.release_standin import Releases

SDIST_URL = "https://files.pythonhosted.org/packages/source/z/zigdemo/zigdemo-1.0.tar.gz"

BACKEND = r'''
import os, socket, subprocess, zipfile, base64, hashlib

def get_requires_for_build_wheel(config_settings=None):
    return []

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    cc = os.environ["CC"]
    subprocess.run([cc, "-shared", "-fPIC", "-o", "_hello.so", "hello.c"], check=True)
    version = subprocess.run([cc, "--version"], capture_output=True, text=True).stdout
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=2).close()
        net = "yes"
    except OSError:
        net = "no"
    init = f"CC = {cc!r}\nVERSION = {version!r}\nNETWORK = {net!r}\n"
    name = "zigdemo-1.0-py3-none-any.whl"
    files = {"zigdemo/__init__.py": init.encode(),
             "zigdemo/_hello.so": open("_hello.so", "rb").read(),
             "zigdemo-1.0.dist-info/METADATA": b"Metadata-Version: 2.1\nName: zigdemo\nVersion: 1.0\n",
             "zigdemo-1.0.dist-info/WHEEL": b"Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    rec = []
    with zipfile.ZipFile(os.path.join(wheel_directory, name), "w") as z:
        for path, data in files.items():
            z.writestr(path, data)
            d = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            rec.append(f"{path},sha256={d},{len(data)}")
        rec.append("zigdemo-1.0.dist-info/RECORD,,")
        z.writestr("zigdemo-1.0.dist-info/RECORD", "\n".join(rec) + "\n")
    return name
'''

PYPROJECT = b'''[build-system]
requires = []
build-backend = "backend"
backend-path = ["."]

[project]
name = "zigdemo"
version = "1.0"
'''


def _sdist() -> bytes:
    files = {"zigdemo-1.0/pyproject.toml": PYPROJECT,
             "zigdemo-1.0/backend.py": BACKEND.encode(),
             "zigdemo-1.0/hello.c": b"int hello(void) { return 42; }\n",
             "zigdemo-1.0/PKG-INFO": b"Metadata-Version: 2.1\nName: zigdemo\nVersion: 1.0\n"}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# Rewrites the entry's manifest with ``environments`` and returns the entry as listed now.
def _with_envs(entry, environments: dict):
    path = entry.adapter_dir / "manifest.yaml"
    doc = yaml.safe_load(path.read_text())
    doc["install"]["environments"] = environments
    path.write_text(yaml.safe_dump(doc))
    return registry.entries(entry.adapter_dir.parent.parent)["echo-agent"]


def _python(dest, name: str, code: str) -> str:
    return subprocess.run([str(dest / install.ENVS / name / "bin" / "python"), "-c", code],
                          capture_output=True, text=True, check=True, timeout=60).stdout


def test_an_environment_names_its_lockfile_inside_its_adapter():
    assert manifest.PyEnvironment(lockfile="envs/a.lock").python == ""
    for bad in ({"lockfile": "../a.lock"}, {"lockfile": "a.lock", "python": "three"},
                {"lockfile": "a.lock", "build_requirements": "b.lock"}):
        with pytest.raises(ValueError):
            manifest.PyEnvironment(**bad)


def test_an_other_environment_is_installed_and_part_of_the_pin(entry_with_index):  # noqa: F811
    entry, url, _, lock = entry_with_index
    bare = install.lock_sha256(entry)
    (entry.adapter_dir / "extra.lock").write_text(lock.read_text())
    entry = _with_envs(entry, {"extra": {"lockfile": "extra.lock"}})
    assert install.lock_sha256(entry) != bare
    install.install(entry, index_url=url)
    dest = install.installed(entry)
    assert dest is not None
    assert "echodep" in _python(dest, "extra", "import echodep, sys; print(echodep.__name__)")
    assert install.interpreter_roots(dest)[:1] == [install.interpreter_root(dest)]
    moved = install.install_dir(entry)
    (entry.adapter_dir / "extra.lock").write_text(lock.read_text() + "\n")
    assert install.install_dir(entry) != moved


def _real_tool_homes() -> dict | None:
    root = os.environ.get("HASKAP_TEST_ISOLATED_TOOLCHAINS") or ""
    if not root:
        return None
    decl = toolchains.declared()
    homes = {t: toolchains.Path(root) / f"{t}-{decl[t]['version']}-{toolchains.platform_tag()}"
             for t in py_source_build.TOOLS}
    return homes if all((h / decl[t]["binary"]).exists() for t, h in homes.items()) else None


@pytest.fixture
def sdist_served(tmp_path):
    data = _sdist()
    with Releases(tmp_path / "served") as rel:
        rel.put("/packages/source/z/zigdemo/zigdemo-1.0.tar.gz", data)
        yield rel, hashlib.sha256(data).hexdigest()


def test_a_source_only_package_is_built_in_a_jail_with_no_network_on_the_pinned_zig(
        entry_with_index, sdist_served, monkeypatch):  # noqa: F811
    homes = _real_tool_homes()
    if homes is None:
        pytest.skip("needs the pinned Zig, CMake and Ninja (HASKAP_TEST_ISOLATED_TOOLCHAINS)")
    monkeypatch.setattr(py_source_build, "tool_homes", lambda: homes)
    entry, url, _, lock = entry_with_index
    rel, digest = sdist_served
    (entry.adapter_dir / "built.lock").write_text(lock.read_text())
    (entry.adapter_dir / "built.builds").write_text(
        f"# zigdemo: an in-tree backend compiling one C file\n{SDIST_URL} --hash=sha256:{digest}\n")
    entry = _with_envs(entry, {"built": {"lockfile": "built.lock", "builds": "built.builds"}})
    install.install(entry, index_url=url, data_url=rel.url)
    dest = install.installed(entry)
    assert dest is not None
    out = json.loads(_python(dest, "built", (
        "import json, zigdemo, pathlib; "
        "print(json.dumps({'cc': zigdemo.CC, 'version': zigdemo.VERSION, "
        "'net': zigdemo.NETWORK, 'elf': (pathlib.Path(zigdemo.__file__).parent / "
        "'_hello.so').read_bytes()[:4].hex()}))")))
    # Built by Zig's cc (Clang inside), in a jail with no network.
    assert out["net"] == "no" and out["elf"] == "7f454c46"
    assert "clang" in out["version"].lower() and out["cc"].endswith("/bin/cc")
    # The environment kept holds no compiler program.
    assert not (dest / install.ENVS / "built" / "bin" / "cc").exists()
    assert "echodep" in _python(dest, "built", "import echodep; print(echodep.__name__)")


def test_a_source_archive_whose_sha256_differs_installs_nothing(
        entry_with_index, sdist_served):  # noqa: F811
    entry, url, _, lock = entry_with_index
    rel, _digest = sdist_served
    (entry.adapter_dir / "built.lock").write_text(lock.read_text())
    (entry.adapter_dir / "built.builds").write_text(f"{SDIST_URL} --hash=sha256:{'0' * 64}\n")
    entry = _with_envs(entry, {"built": {"lockfile": "built.lock", "builds": "built.builds"}})
    with pytest.raises(InstallError):
        install.install(entry, index_url=url, data_url=rel.url)
    assert install.installed(entry) is None


def test_a_builds_file_refuses_what_is_not_a_pinned_archive(tmp_path):
    f = tmp_path / "b"
    for bad in ("http://example.org/a.tar.gz --hash=sha256:" + "a" * 64,
                "https://example.org/a.tar.gz",
                "https://example.org/a.tar.gz --hash=sha256:" + "a" * 64 + " --env PATH=/x"):
        f.write_text(bad + "\n")
        with pytest.raises(py_source_build.BuildError):
            py_source_build.read_builds(f)
    f.write_text("https://example.org/a.tar.gz --hash=sha256:" + "a" * 64
                 + " --env FOO_BUILD=0  # a note\n")
    (a,) = py_source_build.read_builds(f)
    assert a.filename == "a.tar.gz" and a.env == {"FOO_BUILD": "0"}


WHEEL_URL = "https://vendor.example/sdk.whl#vendorsdk-2.0-py3-none-any.whl"


def _wheel() -> bytes:
    import base64
    import zipfile

    files = {"vendorsdk/__init__.py": b"NAME = 'vendorsdk'\n",
             "vendorsdk-2.0.dist-info/METADATA": b"Metadata-Version: 2.1\nName: vendorsdk\n"
                                                 b"Version: 2.0\n",
             "vendorsdk-2.0.dist-info/WHEEL": b"Wheel-Version: 1.0\nGenerator: t\n"
                                              b"Root-Is-Purelib: true\nTag: py3-none-any\n"}
    buf = io.BytesIO()
    rec = []
    with zipfile.ZipFile(buf, "w") as z:
        for path, data in files.items():
            z.writestr(path, data)
            d = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            rec.append(f"{path},sha256={d},{len(data)}")
        rec.append("vendorsdk-2.0.dist-info/RECORD,,")
        z.writestr("vendorsdk-2.0.dist-info/RECORD", "\n".join(rec) + "\n")
    return buf.getvalue()


# A layer over the main environment finds the main one's packages after its own, wherever the
# installation is; a vendor's wheel published away from the index is installed as it is (no
# build tools needed), by the name its URL's fragment gives it.
def test_a_layered_environment_sees_the_main_one_and_takes_a_vendors_wheel(
        entry_with_index, tmp_path):  # noqa: F811
    entry, url, _, lock = entry_with_index
    data = _wheel()
    (entry.adapter_dir / "layer.lock").write_text(lock.read_text())
    (entry.adapter_dir / "layer.builds").write_text(
        f"{WHEEL_URL} --hash=sha256:{hashlib.sha256(data).hexdigest()}\n")
    entry = _with_envs(entry, {"svc": {"lockfile": "layer.lock", "builds": "layer.builds",
                                       "layered": True}})
    with Releases(tmp_path / "vendor") as rel:
        rel.put("/sdk.whl", data)
        install.install(entry, index_url=url, data_url=rel.url)
    dest = install.installed(entry)
    assert dest is not None
    pth = next((dest / install.ENVS / "svc").glob("lib/python3*/site-packages/"
                                                     "_haskap_main_environment.pth"))
    assert not pth.read_text().startswith("/")
    paths = json.loads(_python(dest, "svc", "import json, sys, vendorsdk; "
                                            "print(json.dumps(sys.path))"))
    main = str(next((dest / "venv").glob("lib/python3*/site-packages")).resolve())
    own = str(pth.parent.resolve())
    resolved = [str(toolchains.Path(p).resolve()) for p in paths]
    assert own in resolved and main in resolved
    assert resolved.index(own) < resolved.index(main)
    # And the main environment's python imports what the layer holds, after its own.
    out = subprocess.run([str(dest / "venv" / "bin" / "python"), "-c",
                          "import vendorsdk, echodep; print(vendorsdk.NAME)"],
                         capture_output=True, text=True, check=True).stdout
    assert out.strip() == "vendorsdk"
    with pytest.raises(ValueError):
        manifest.PyEnvironment(lockfile="a.lock", layered=True, python="3.11")


# An environment's preloaded library is loaded by its full path as its Python starts (so a
# package that asks for it by name finds it), and the preload is part of the pin.
def test_an_environments_preload_is_loaded_as_its_python_starts(entry_with_index):  # noqa: F811
    entry, url, _, lock = entry_with_index
    (entry.adapter_dir / "pre.lock").write_text(lock.read_text())
    plain = _with_envs(entry, {"pre": {"lockfile": "pre.lock"}})
    bare = install.lock_sha256(plain)
    lib = "{prefix}/lib/libpython3.12.so.1.0"
    entry = _with_envs(entry, {"pre": {"lockfile": "pre.lock", "preload": [lib]}})
    assert install.lock_sha256(entry) != bare
    install.install(entry, index_url=url)
    dest = install.installed(entry)
    maps = _python(dest, "pre", "print(open('/proc/self/maps').read())")
    assert "libpython3.12.so.1.0" in maps
    for bad in ("/usr/lib/libx.so", "{site}/../x.so", "{prefix}/lib/notalib"):
        with pytest.raises(ValueError):
            manifest.PyEnvironment(lockfile="a.lock", preload=(bad,))


# The main environment's own source builds (install.source_builds) land in it, built the same
# way, and pin the installation.
def test_the_main_environments_source_builds_are_built_into_it(
        entry_with_index, sdist_served, monkeypatch):  # noqa: F811
    homes = _real_tool_homes()
    if homes is None:
        pytest.skip("needs the pinned Zig, CMake and Ninja (HASKAP_TEST_ISOLATED_TOOLCHAINS)")
    monkeypatch.setattr(py_source_build, "tool_homes", lambda: homes)
    entry, url, _, _lock = entry_with_index
    rel, digest = sdist_served
    bare = install.lock_sha256(entry)
    (entry.adapter_dir / "main.builds").write_text(f"{SDIST_URL} --hash=sha256:{digest}\n")
    path = entry.adapter_dir / "manifest.yaml"
    doc = yaml.safe_load(path.read_text())
    doc["install"]["source_builds"] = "main.builds"
    path.write_text(yaml.safe_dump(doc))
    entry = registry.entries(entry.adapter_dir.parent.parent)["echo-agent"]
    assert install.lock_sha256(entry) != bare
    install.install(entry, index_url=url, data_url=rel.url)
    dest = install.installed(entry)
    assert dest is not None
    out = subprocess.run([str(dest / "venv" / "bin" / "python"), "-c",
                          "import zigdemo, echodep; print(zigdemo.NETWORK)"],
                         capture_output=True, text=True, check=True).stdout
    assert out.strip() == "no"
    with pytest.raises(ValueError):
        manifest.Install(method="pip-venv", lockfile="a.lock", python="3.12",
                         source_build_requirements="b.lock")
