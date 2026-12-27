# tests/entries/test_install_environments.py
# Purpose: Checks an entry's other Python environments (install.environments): each is built
#   at install time into envs/<name>/ from its own hash-locked lockfile and is part of the pin;
#   a package published only as source is fetched by its sha256 and built into a wheel in a
#   jail with no network on the pinned Zig (harness.entries.py_source_build), then installed into
#   the environment, which holds no build tool; an archive whose sha256 differs installs
#   nothing; a web client its package carries (--npm: viser's) built first on the pinned Node,
#   its packages by npm ci from its own lock, its build offline in the jail.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No real package index is reached: the local index stand-in serves a tiny wheel, the release
# stand-in the source archive (an in-tree build backend that compiles one C file with $CC).

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
import yaml

from harness.entries import install, manifest, py_source_build, registry
from harness.runtime import toolchains
from harness.runtime.toolchain_install import InstallError
from tests.entries.test_install import _can_install, entry_with_index  # noqa: F401
from tests.support.release_standin import Releases

# Where a venv keeps its packages (install.venv_site_packages): Lib\site-packages on Windows.
SITE = "Lib/site-packages" if sys.platform == "win32" else "lib/python3*/site-packages"
SDIST_URL = "https://files.pythonhosted.org/packages/source/z/zigdemo/zigdemo-1.0.tar.gz"

BACKEND = r'''
import os, shlex, socket, subprocess, zipfile, base64, hashlib

def get_requires_for_build_wheel(config_settings=None):
    return []

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    cc = os.environ["CC"]
    # A program, or on Windows a quoted program and its command (Zig's: "zig.exe" cc).
    argv = shlex.split(cc)
    subprocess.run([*argv, "-shared", "-fPIC", "-o", "_hello.so", "hello.c"], check=True)
    version = subprocess.run([*argv, "--version"], capture_output=True, text=True).stdout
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
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["install"]["environments"] = environments
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return registry.entries(entry.adapter_dir.parent.parent)["echo-agent"]


def _python(dest, name: str, code: str) -> str:
    return subprocess.run([str(install.venv_python(dest / install.ENVS / name)), "-c", code],
                          capture_output=True, text=True, check=True, timeout=60).stdout


def test_an_environment_names_its_lockfile_inside_its_adapter():
    assert manifest.PyEnvironment(lockfile="envs/a.lock").python == ""
    for bad in ({"lockfile": "../a.lock"}, {"lockfile": "a.lock", "python": "three"},
                {"lockfile": "a.lock", "build_requirements": "b.lock"}):
        with pytest.raises(ValueError):
            manifest.PyEnvironment(**bad)


def test_an_other_environment_is_installed_and_part_of_the_pin(entry_with_index):  # noqa: F811
    if not _can_install():
        pytest.skip("needs uv and Haskap's own Python 3.12")
    entry, url, _, lock = entry_with_index
    bare = install.lock_sha256(entry)
    (entry.adapter_dir / "extra.lock").write_text(lock.read_text(encoding="utf-8"), encoding="utf-8")
    entry = _with_envs(entry, {"extra": {"lockfile": "extra.lock"}})
    assert install.lock_sha256(entry) != bare
    install.install(entry, index_url=url)
    dest = install.installed(entry)
    assert dest is not None
    assert "echodep" in _python(dest, "extra", "import echodep, sys; print(echodep.__name__)")
    assert install.interpreter_roots(dest)[:1] == [install.interpreter_root(dest)]
    moved = install.install_dir(entry)
    (entry.adapter_dir / "extra.lock").write_text(lock.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert install.install_dir(entry) != moved


def _real_tool_homes() -> dict | None:
    root = os.environ.get("HASKAP_TEST_ISOLATED_TOOLCHAINS") or ""
    if not root:
        return None
    decl = toolchains.declared()
    if any("binary" not in decl[t] for t in py_source_build.TOOLS):
        return None  # no build of them is pinned for this platform (none for Windows)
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
    (entry.adapter_dir / "built.lock").write_text(lock.read_text(encoding="utf-8"), encoding="utf-8")
    (entry.adapter_dir / "built.builds").write_text(
        f"# zigdemo: an in-tree backend compiling one C file\n{SDIST_URL} --hash=sha256:{digest}\n", encoding="utf-8")
    entry = _with_envs(entry, {"built": {"lockfile": "built.lock", "builds": "built.builds"}})
    install.install(entry, index_url=url, data_url=rel.url)
    dest = install.installed(entry)
    assert dest is not None
    out = json.loads(_python(dest, "built", (
        "import json, zigdemo, pathlib; "
        "print(json.dumps({'cc': zigdemo.CC, 'version': zigdemo.VERSION, "
        "'net': zigdemo.NETWORK, 'elf': (pathlib.Path(zigdemo.__file__).parent / "
        "'_hello.so').read_bytes()[:4].hex()}))")))
    # Built by Zig's cc (Clang inside), in a jail with no network: on Windows Zig itself, its
    # library a Windows one (MZ), in Windows' sandbox.
    assert out["net"] == "no" and "clang" in out["version"].lower()
    if sys.platform == "win32":
        assert out["elf"].startswith("4d5a") and out["cc"].endswith('zig.exe" cc')
    else:
        assert out["elf"] == "7f454c46" and out["cc"].endswith("/bin/cc")
    # The environment kept holds no compiler program.
    assert not (dest / install.ENVS / "built" / "bin" / "cc").exists()
    assert "echodep" in _python(dest, "built", "import echodep; print(echodep.__name__)")


def test_a_source_archive_whose_sha256_differs_installs_nothing(
        entry_with_index, sdist_served):  # noqa: F811
    entry, url, _, lock = entry_with_index
    rel, _digest = sdist_served
    (entry.adapter_dir / "built.lock").write_text(lock.read_text(encoding="utf-8"), encoding="utf-8")
    (entry.adapter_dir / "built.builds").write_text(f"{SDIST_URL} --hash=sha256:{'0' * 64}\n", encoding="utf-8")
    entry = _with_envs(entry, {"built": {"lockfile": "built.lock", "builds": "built.builds"}})
    with pytest.raises(InstallError):
        install.install(entry, index_url=url, data_url=rel.url)
    assert install.installed(entry) is None


def test_a_builds_file_refuses_what_is_not_a_pinned_archive(tmp_path):
    f = tmp_path / "b"
    for bad in ("http://example.org/a.tar.gz --hash=sha256:" + "a" * 64,
                "https://example.org/a.tar.gz",
                "https://example.org/a.tar.gz --hash=sha256:" + "a" * 64 + " --env PATH=/x"):
        f.write_text(bad + "\n", encoding="utf-8")
        with pytest.raises(py_source_build.BuildError):
            py_source_build.read_builds(f)
    f.write_text("https://example.org/a.tar.gz --hash=sha256:" + "a" * 64
                 + " --env FOO_BUILD=0  # a note\n", encoding="utf-8")
    (a,) = py_source_build.read_builds(f)
    assert a.filename == "a.tar.gz" and a.env == {"FOO_BUILD": "0"}



# Writes a source archive of ``files`` ({path under its top folder: text}) at ``path`` (.tar.gz).
def _archive_of(path, files: dict[str, str]) -> None:
    with tarfile.open(path, "w:gz") as t:
        for name, text in files.items():
            info = tarfile.TarInfo(name if name.startswith("../") else f"pkg-1.0/{name}")
            info.size = len(text.encode("utf-8"))
            t.addfile(info, io.BytesIO(text.encode("utf-8")))


# Plain Python (`--pure`) becomes a wheel Haskap writes itself: the named folders and modules as
# the archive has them, with its own metadata, and nothing of it run (its setup.py would fail
# here), on a Mac too, where a build is refused.
def test_plain_python_is_put_in_place_and_nothing_of_it_runs(tmp_path, monkeypatch):
    f = tmp_path / "b"
    line = "https://example.org/pkg-1.0.tar.gz --hash=sha256:" + "a" * 64
    f.write_text(line + " --pure src/pkg,one.py\n", encoding="utf-8")
    (a,) = py_source_build.read_builds(f)
    assert a.pure == ("src/pkg", "one.py") and not a.is_built and not a.is_wheel
    ran = tmp_path / "ran"
    _archive_of(tmp_path / "pkg-1.0.tar.gz", {
        "PKG-INFO": "Metadata-Version: 2.1\nName: my.pkg\nVersion: 1.0\n\nName: other\n",
        "setup.py": f"open({str(ran)!r}, 'w')\nraise SystemExit(1)\n", "LICENSE": "MIT",
        "src/pkg/__init__.py": "X = 1\n", "src/pkg/data/words.txt": "a\n",
        "src/pkgs/no.py": "", "one.py": "Y = 2\n", "tests/test_pkg.py": ""})
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(py_source_build, "_install", lambda *a, **k: None)
    (wheel,) = py_source_build.build_into(tmp_path / "venv", [a], tmp_path, uv=Path("uv"),
                                          interpreter=None, tmp=tmp_path)
    monkeypatch.undo()
    assert wheel.name == "my.pkg-1.0-py3-none-any.whl" and not ran.exists()
    with zipfile.ZipFile(wheel) as z:
        info = "my.pkg-1.0.dist-info"
        assert set(z.namelist()) == {
            "pkg/__init__.py", "pkg/data/words.txt", "one.py", f"{info}/METADATA",
            f"{info}/WHEEL", f"{info}/RECORD", f"{info}/licenses/LICENSE"}
        assert z.read("pkg/__init__.py") == b"X = 1\n"
    # A command it names, the packages it needs and its entry points are in the wheel too, as a
    # build writes them (fitparse's fitdump, bayespy's entry points).
    f.write_text(line + " --pure one.py,scripts/dump\n", encoding="utf-8")
    _archive_of(tmp_path / "pkg-1.0.tar.gz", {
        "PKG-INFO": "Metadata-Version: 2.1\nName: pkg\nVersion: 1.0\n\nWords.\n", "one.py": "",
        "scripts/dump": "#!/usr/bin/env python\nprint(1)\n",
        "pkg.egg-info/requires.txt": 'six\n\n[:python_version < "3"]\nold\n\n[my_x]\nh5py>=2\n',
        "pkg.egg-info/entry_points.txt": "[console_scripts]\none = one:main\n"})
    wheel = py_source_build.pure_wheel(py_source_build.read_builds(f)[0],
                                       tmp_path / "pkg-1.0.tar.gz", tmp_path)
    with zipfile.ZipFile(wheel) as z:
        assert z.read("pkg-1.0.data/scripts/dump") == b"#!python\nprint(1)\n"
        assert z.read("pkg-1.0.dist-info/METADATA").decode() == (
            "Metadata-Version: 2.1\nName: pkg\nVersion: 1.0\nRequires-Dist: six\n"
            'Requires-Dist: old; python_version < "3"\n'
            'Requires-Dist: h5py>=2; extra == "my-x"\n\nWords.\n')
        assert b"one:main" in z.read("pkg-1.0.dist-info/entry_points.txt")
    f.write_text(line + " --pure src/pkg,one.py\n", encoding="utf-8")
    # What is not there, holds something to compile, or leaves its archive is refused.
    for files, why in (({"PKG-INFO": "Name: p\nVersion: 1\n"}, "has no src/pkg"),
                       ({"PKG-INFO": "Name: p\nVersion: 1\n", "one.py": "",
                         "src/pkg/fast.c": ""}, "not plain Python alone"),
                       ({"one.py": "", "src/pkg/a.py": ""}, "does not say its name"),
                       ({"../out.py": ""}, "outside it")):
        _archive_of(tmp_path / "pkg-1.0.tar.gz", files)
        with pytest.raises(py_source_build.BuildError, match=why):
            py_source_build.pure_wheel(a, tmp_path / "pkg-1.0.tar.gz", tmp_path)
    for bad in (" --pure ../pkg", " --pure /pkg", " --env A=1 --pure pkg", " --sub x --pure pkg"):
        f.write_text(line + bad + "\n", encoding="utf-8")
        with pytest.raises(py_source_build.BuildError):
            py_source_build.read_builds(f)


# A '+' line under a source archive is a file its setup.py would download, fetched by sha256
# and unpacked into its source folder before the build; "{install}" is the only placeholder a
# build's setting may name, filled with the installation being made.
def test_a_builds_files_extras_and_install_placeholder(tmp_path):
    h = " --hash=sha256:" + "b" * 64
    f = tmp_path / "b"
    f.write_text("https://example.org/a.tar.gz --hash=sha256:" + "a" * 64
                 + " --env JAVA_HOME={install}/jdk\n+ https://example.org/raylib.zip" + h + "\n", encoding="utf-8")
    (a,) = py_source_build.read_builds(f)
    assert [x.filename for x in a.extras] == ["raylib.zip"]
    assert py_source_build._placed(a, tmp_path) == {"JAVA_HOME": f"{tmp_path}/jdk"}
    with pytest.raises(py_source_build.BuildError):
        py_source_build._placed(a, None)
    for bad in ("+ https://example.org/raylib.zip" + h,
                "https://example.org/a.tar.gz --hash=sha256:" + "a" * 64
                + "\n+ https://example.org/raylib.exe" + h,
                "https://example.org/a.tar.gz --hash=sha256:" + "a" * 64 + " --env X={home}/y"):
        f.write_text(bad + "\n", encoding="utf-8")
        with pytest.raises(py_source_build.BuildError):
            py_source_build.read_builds(f)
    # The extra lands inside the archive's one source folder.
    src = tmp_path / "src"
    src.mkdir()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        info = tarfile.TarInfo("a-1.0/setup.py")
        info.size = 2
        t.addfile(info, io.BytesIO(b"#\n"))
    (src / "a.tar.gz").write_bytes(buf.getvalue())
    import zipfile

    with zipfile.ZipFile(src / "raylib.zip", "w") as z:
        z.writestr("raylib-5.5/lib/libraylib.a", b"x")
    top = py_source_build._with_extras(a, src, tmp_path / "out")
    assert (top / "setup.py").is_file() and (top / "raylib-5.5/lib/libraylib.a").is_file()


def _tgz(path, files: dict[str, bytes], dirs: tuple[str, ...] = ()) -> None:
    with tarfile.open(path, "w:gz") as t:
        for d in dirs:
            info = tarfile.TarInfo(d)
            info.type = tarfile.DIRTYPE
            t.addfile(info)
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))


# A '+' line's `--to <folder>` unpacks a submodule's archive (its one top folder) at that
# folder of the source, which may be there empty (CuMesh's third_party/cubvh, then cubvh's own
# third_party/eigen inside it); `--sub <folder>` builds that folder of an archive (TRELLIS.2's
# o-voxel), its extras still placed from the top; "{source}" is the unpacked source folder.
def test_a_submodules_archive_lands_in_its_folder_and_a_subfolder_is_built(tmp_path):
    h = " --hash=sha256:"
    f = tmp_path / "b"
    f.write_text(
        "https://example.org/repo.tar.gz" + h + "a" * 64 + " --sub pkg --env X={source}/y\n"
        "+ https://example.org/sub.tar.gz" + h + "b" * 64 + " --to pkg/third_party/sub\n"
        "+ https://example.org/inner.tar.gz" + h + "c" * 64 + " --to pkg/third_party/sub/deep\n", encoding="utf-8")
    (a,) = py_source_build.read_builds(f)
    assert a.sub == "pkg" and [x.to for x in a.extras] == ["pkg/third_party/sub",
                                                           "pkg/third_party/sub/deep"]
    src = tmp_path / "src"
    src.mkdir()
    _tgz(src / "repo.tar.gz", {"repo-1/pkg/setup.py": b"#\n"},
         dirs=("repo-1/pkg/third_party/sub",))
    _tgz(src / "sub.tar.gz", {"sub-abc/x.h": b"x"}, dirs=("sub-abc/deep",))
    _tgz(src / "inner.tar.gz", {"inner-def/y.h": b"y"})
    target = py_source_build._with_extras(a, src, tmp_path / "out")
    assert target.name == "pkg" and (target / "setup.py").is_file()
    assert (target / "third_party/sub/x.h").read_bytes() == b"x"
    assert (target / "third_party/sub/deep/y.h").read_bytes() == b"y"
    assert py_source_build._placed(a, None, target) == {"X": f"{target}/y"}
    with pytest.raises(py_source_build.BuildError):
        py_source_build._placed(a, None)
    for bad in (" --to ../out", " --to /abs"):
        f.write_text("https://example.org/repo.tar.gz" + h + "a" * 64 + "\n"
                     "+ https://example.org/sub.tar.gz" + h + "b" * 64 + bad + "\n", encoding="utf-8")
        with pytest.raises(py_source_build.BuildError):
            py_source_build.read_builds(f)


# `--npm <folder> [--legacy-peer-deps] --npx <command...>` last on a source archive's line
# names a web client its package carries built (viser's src/viser/client): the folder, its npm
# ci flag and the command; refused for a folder outside the package, a wheel, or without its
# command; a '+' line under it keeps them; a builds file with one has the pinned Node among
# its build tools.
def test_a_builds_line_names_a_web_client_built_first(tmp_path):
    h = " --hash=sha256:" + "a" * 64
    f = tmp_path / "b"
    f.write_text("https://example.org/v.tar.gz" + h + " --env X_BUILD=1 --npm src/v/client "
                 "--legacy-peer-deps --npx vite build --base ./ --outDir build\n"
                 "+ https://example.org/e.tar.gz --hash=sha256:" + "b" * 64 + " --to third\n", encoding="utf-8")
    (a,) = py_source_build.read_builds(f)
    assert a.npm == "src/v/client" and a.npm_legacy_peer_deps and a.env == {"X_BUILD": "1"}
    assert a.npx == ("vite", "build", "--base", "./", "--outDir", "build")
    assert a.unpacked and [x.filename for x in a.extras] == ["e.tar.gz"]
    assert py_source_build.uses_node(f)
    f.write_text("https://example.org/v.tar.gz" + h + " --npm web --npx node b.mjs\n", encoding="utf-8")
    (a,) = py_source_build.read_builds(f)
    assert a.npm == "web" and not a.npm_legacy_peer_deps and a.npx == ("node", "b.mjs")
    for bad in (" --npm ../web --npx node b.mjs", " --npm /web --npx node b.mjs",
                " --npm web", " --npx node b.mjs", " --npm web --npx 'node b.mjs'",
                " --npm web --npx node b.mjs; curl x"):
        f.write_text("https://example.org/v.tar.gz" + h + bad + "\n", encoding="utf-8")
        with pytest.raises(py_source_build.BuildError):
            py_source_build.read_builds(f)
    f.write_text("https://example.org/w.whl" + h + " --npm web --npx node b.mjs\n", encoding="utf-8")
    with pytest.raises(py_source_build.BuildError):
        py_source_build.read_builds(f)
    f.write_text("https://example.org/v.tar.gz" + h + "\n", encoding="utf-8")
    assert not py_source_build.uses_node(f) and not py_source_build.read_builds(f)[0].unpacked


# Returns: The pinned Node's home where ./setup.sh installed it, or None.
def _pinned_node_home(monkeypatch):
    from tests.support.claude_fixture import _ROOT

    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(_ROOT))
    found = toolchains.node()
    monkeypatch.delenv("HASKAP_TOOLCHAINS")
    return found["home"] if found else None


BUILD_MJS = b"""import fs from "node:fs";
import net from "node:net";
let done = false;
const s = net.connect({host: "1.1.1.1", port: 53, timeout: 2000});
const end = (net) => {
  if (done) return;
  done = true;
  s.destroy();
  fs.mkdirSync("build", {recursive: true});
  fs.mkdirSync("node_modules/tool", {recursive: true});
  fs.writeFileSync("build/index.html", `net=${net} node=${process.version}`);
};
s.on("connect", () => end("yes"));
s.on("error", () => end("no"));
s.on("timeout", () => end("no"));
"""


# The web client is built in the package's unpacked copy before the package: npm ci from its
# own lock (given --legacy-peer-deps when named), then its command by `npm exec` on the pinned
# Node in a jail with no network; its node_modules removed; a command that fails is refused.
@pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap is not installed")
def test_a_web_client_is_built_offline_in_the_jail_on_the_pinned_node(tmp_path, monkeypatch):
    from harness.runtime import sandbox, toolchain_install

    node = _pinned_node_home(monkeypatch)
    if node is None:
        pytest.skip("needs the pinned Node (./setup.sh installs it)")
    build = tmp_path / "build"
    client = build / "src" / "pkg" / "web"
    client.mkdir(parents=True)
    (client / "package.json").write_text('{"name": "web", "version": "1.0.0", "private": true}', encoding="utf-8")
    (client / "package-lock.json").write_text(json.dumps(
        {"name": "web", "version": "1.0.0", "lockfileVersion": 3, "requires": True,
         "packages": {"": {"name": "web", "version": "1.0.0"}}}), encoding="utf-8")
    (client / "build.mjs").write_bytes(BUILD_MJS)
    calls: list[dict] = []
    real = toolchain_install.npm_ci
    monkeypatch.setattr(toolchain_install, "npm_ci",
                        lambda *a, **k: calls.append(k) or real(*a, **k))
    f = tmp_path / "b"
    f.write_text("https://example.org/pkg.tar.gz --hash=sha256:" + "a" * 64
                 + " --npm web --legacy-peer-deps --npx node build.mjs\n", encoding="utf-8")
    (a,) = py_source_build.read_builds(f)

    def jail():
        binds = sandbox.Binds()
        binds.add_ro(node)
        binds.writable.append(build)
        private = build / "jail-tmp"
        private.mkdir(exist_ok=True)
        return binds, private

    py_source_build._web_client(a, build / "src" / "pkg", build, node, *jail())
    assert calls == [{"optional": True, "legacy_peer_deps": True}]
    made = (client / "build" / "index.html").read_text(encoding="utf-8")
    assert made.startswith("net=no node=v") and not (client / "node_modules").exists()
    broken = py_source_build.Archive(a.url, a.sha256, npm="web", npx=("node", "missing.mjs"))
    with pytest.raises(py_source_build.BuildError, match="web client"):
        py_source_build._web_client(broken, build / "src" / "pkg", build, node, *jail())
    (client / "package-lock.json").unlink()
    with pytest.raises(py_source_build.BuildError, match="no web client"):
        py_source_build._web_client(a, build / "src" / "pkg", build, node, *jail())


# A script uv's relocatable launcher breaks (a docstring, then `from __future__`) is given a
# launcher that runs its own text, unchanged, as __main__; every other script is left alone.
def test_a_script_with_a_future_import_after_its_docstring_still_runs(tmp_path):
    import sys

    env = tmp_path / "env"
    (env / "bin").mkdir(parents=True)
    os.symlink(sys.executable, env / "bin" / "python")
    head = install.UV_TRAMPOLINE + 'exec\' "$(dirname -- "$(realpath -- "$0")")"/\'python\' "$0" "$@"\n\' \'\'\'\n'
    broken = head + '"""Its tool."""\nfrom __future__ import annotations\nimport sys\nprint("ran", sys.argv[1:], __name__)\n'
    fine = head + 'print("fine")\n'
    (env / "bin" / "tool").write_text(broken, encoding="utf-8")
    (env / "bin" / "other").write_text(fine, encoding="utf-8")
    for n in ("tool", "other"):
        (env / "bin" / n).chmod(0o755)
    install._future_safe_scripts(env)
    assert (env / "bin" / "other").read_text(encoding="utf-8") == fine
    text = (env / "bin" / "tool").read_text(encoding="utf-8")
    assert text.endswith(broken.split("\n\' \'\'\'\n", 1)[1])
    out = subprocess.run([str(env / "bin" / "tool"), "x"], capture_output=True, text=True, check=False)
    assert out.stdout.strip() == "ran ['x'] __main__", out.stderr


# A release's tar.bz2 download (bcftools' release archive) is unpacked as its tar.gz ones are.
def test_a_tar_bz2_download_is_unpacked(tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as t:
        info = tarfile.TarInfo("bcftools-1.24/configure")
        info.size = 3
        t.addfile(info, io.BytesIO(b"#!\n"))
    got = tmp_path / "got"
    got.write_bytes(buf.getvalue())
    d = manifest.Download(url="https://example.org/b.tar.bz2", sha256="c" * 64,
                          unpack="tar.bz2", to="src", strip=1)
    work = tmp_path / "work"
    work.mkdir()
    install._place(d, got, work)
    assert (work / "src" / "configure").read_bytes() == b"#!\n"


# A tar.zst download (an MSYS2 package for Windows) is unpacked as a tar.gz one is, only the
# members it names kept; one that decompresses to more than the cap, or is not zstd, is refused.
def test_a_tar_zst_download_is_unpacked(tmp_path, monkeypatch):
    import zstandard

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:") as t:
        for name, data in (("ucrt64/bin/libz-1.dll", b"MZ-dll"), ("ucrt64/bin/zlib.exe", b"MZ"),
                           (".PKGINFO", b"pkgname = zlib\n")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    got = tmp_path / "got"
    got.write_bytes(zstandard.ZstdCompressor().compress(buf.getvalue()))
    d = manifest.Download(url="https://repo.msys2.org/mingw/ucrt64/z-any.pkg.tar.zst",
                          sha256="c" * 64, unpack="tar.zst", to="tools/msys2", strip=2,
                          only=("ucrt64/bin/libz-1.dll",))
    work = tmp_path / "work"
    work.mkdir()
    install._place(d, got, work)
    assert [p.name for p in (work / "tools" / "msys2").iterdir()] == ["libz-1.dll"]
    assert (work / "tools" / "msys2" / "libz-1.dll").read_bytes() == b"MZ-dll"
    monkeypatch.setattr(install, "MAX_DEB_DATA", 100)
    with pytest.raises(InstallError, match="decompresses to more than"):
        install._place(d, got, tmp_path / "work2")
    monkeypatch.undo()
    got.write_bytes(buf.getvalue())
    with pytest.raises(InstallError, match="could not be decompressed"):
        install._place(d, got, tmp_path / "work3")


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
    if not _can_install():
        pytest.skip("needs uv and Haskap's own Python 3.12")
    entry, url, _, lock = entry_with_index
    data = _wheel()
    (entry.adapter_dir / "layer.lock").write_text(lock.read_text(encoding="utf-8"), encoding="utf-8")
    (entry.adapter_dir / "layer.builds").write_text(
        f"{WHEEL_URL} --hash=sha256:{hashlib.sha256(data).hexdigest()}\n", encoding="utf-8")
    entry = _with_envs(entry, {"svc": {"lockfile": "layer.lock", "builds": "layer.builds",
                                       "layered": True}})
    with Releases(tmp_path / "vendor") as rel:
        rel.put("/sdk.whl", data)
        install.install(entry, index_url=url, data_url=rel.url)
    dest = install.installed(entry)
    assert dest is not None
    pth = next((dest / install.ENVS / "svc").glob(f"{SITE}/_haskap_main_environment.pth"))
    assert not pth.read_text(encoding="utf-8").startswith("/")
    paths = json.loads(_python(dest, "svc", "import json, sys, vendorsdk; "
                                            "print(json.dumps(sys.path))"))
    main = str(next((dest / "venv").glob(SITE)).resolve())
    own = str(pth.parent.resolve())
    resolved = [str(toolchains.Path(p).resolve()) for p in paths]
    assert own in resolved and main in resolved
    assert resolved.index(own) < resolved.index(main)
    # And the main environment's python imports what the layer holds, after its own.
    out = subprocess.run([str(install.venv_python(dest / "venv")), "-c",
                          "import vendorsdk, echodep; print(vendorsdk.NAME)"],
                         capture_output=True, text=True, check=True).stdout
    assert out.strip() == "vendorsdk"
    with pytest.raises(ValueError):
        manifest.PyEnvironment(lockfile="a.lock", layered=True, python="3.11")


# An environment's preloaded library is loaded by its full path as its Python starts (so a
# package that asks for it by name finds it), and the preload is part of the pin.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="a preload is a Linux shared library (libpython3.12.so), seen "
                           "loaded in /proc/self/maps")
def test_an_environments_preload_is_loaded_as_its_python_starts(entry_with_index):  # noqa: F811
    if not _can_install():
        pytest.skip("needs uv and Haskap's own Python 3.12")
    entry, url, _, lock = entry_with_index
    (entry.adapter_dir / "pre.lock").write_text(lock.read_text(encoding="utf-8"), encoding="utf-8")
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
    (entry.adapter_dir / "main.builds").write_text(f"{SDIST_URL} --hash=sha256:{digest}\n", encoding="utf-8")
    path = entry.adapter_dir / "manifest.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["install"]["source_builds"] = "main.builds"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    entry = registry.entries(entry.adapter_dir.parent.parent)["echo-agent"]
    assert install.lock_sha256(entry) != bare
    install.install(entry, index_url=url, data_url=rel.url)
    dest = install.installed(entry)
    assert dest is not None
    out = subprocess.run([str(install.venv_python(dest / "venv")), "-c",
                          "import zigdemo, echodep; print(zigdemo.NETWORK)"],
                         capture_output=True, text=True, check=True).stdout
    assert out.strip() == "no"
    with pytest.raises(ValueError):
        manifest.Install(method="pip-venv", lockfile="a.lock", python="3.12",
                         source_build_requirements="b.lock")


# On Windows Zig is named to setuptools as its mingw32 compiler (never Visual C++): CC and CXX
# Zig's program, quoted with "/" as setuptools splits them, and the setuptools configuration
# DIST_EXTRA_CONFIG names choosing that compiler; no shell script stands in for it there.
def test_on_windows_zig_is_setuptools_mingw32_compiler(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    homes = {t: tmp_path / t for t in py_source_build.TOOLS}
    folders, env = py_source_build.toolchain_env(tmp_path, homes)
    decl = toolchains.declared()
    zig = (homes["zig"] / decl["zig"]["binary"]).as_posix()
    assert env["CC"] == f'"{zig}" cc' and env["CXX"] == f'"{zig}" c++'
    cfg = (tmp_path / "setuptools-mingw.cfg").read_text(encoding="utf-8")
    assert env["DIST_EXTRA_CONFIG"] == str(tmp_path / "setuptools-mingw.cfg")
    assert "[build_ext]\ncompiler = mingw32" in cfg and "[build]\ncompiler = mingw32" in cfg
    assert "CMAKE_TOOLCHAIN_FILE" not in env and "LDSHARED" not in env
    assert env["ZIG_GLOBAL_CACHE_DIR"].startswith(str(tmp_path))
    assert folders[0] == str((homes["zig"] / decl["zig"]["binary"]).parent)
    assert not (tmp_path / "bin").exists()
