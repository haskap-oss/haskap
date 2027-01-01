# tests/entries/test_sandbox_needs.py
# Purpose: Checks, without starting any sandbox, what a catalog entry's sandbox needs add
#   to its jail, the same for every entry: the manifest's needs, image and hosts are
#   validated; the support matrix names exactly what this computer lacks; the GPU's
#   device nodes (and only those) are found; a container's image is the jail's root with
#   the forwarder started by the host's loader; an image is pulled by digest only, every
#   blob's sha256 checked, and unpacked rootless with whiteouts applied and nothing written
#   outside its root; the way out with hosts relays model requests to the proxy and lets
#   only allow-listed CONNECTs through, refusals recorded and reported; the broker adds
#   each need from the manifest, refusing one this computer cannot give.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import shutil
import socket
import sys
import tarfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared.injail import unix_client
from harness.entries import broker, install, manifest, needs, registry, support, way_out
from harness.entries import run as entry_run
from harness.machines import local_vm
from harness.platform.macos import macos_jail
from harness.runtime import (
    confine_check,
    container,
    display,
    gpu,
    host_view,
    jail,
    jail_tie,
)
from tests.entries.test_manifest_and_registry import _m

BWRAP = "/usr/bin/bwrap"
DIGEST = "sha256:" + "b" * 64
IMAGE = {"ref": "docker.io/library/python", "digest": DIGEST, "tag": "3.12-slim"}


def _manifest(**changes) -> manifest.EntryManifest:
    return manifest.EntryManifest.model_validate(_m(**changes))


# A container's image is a Linux root, run only by Linux's jail: Windows refuses the container
# need (needs.WINDOWS_REFUSALS), so it never pulls or unpacks one.
LINUX_CONTAINER = pytest.mark.skipif(sys.platform == "win32",
                                     reason="a container image is a Linux root, run only in "
                                            "Linux's jail (Windows refuses the container need)")


# ---------------------------------------------------------------------------------------
# The manifest
# ---------------------------------------------------------------------------------------

def test_a_container_need_names_its_pinned_image_and_only_then():
    m = _manifest(sandbox={"needs": ["container"], "image": IMAGE})
    assert m.sandbox.image.digest == DIGEST
    with pytest.raises(ValueError, match="names its pinned sandbox.image"):
        _manifest(sandbox={"needs": ["container"]})
    with pytest.raises(ValueError, match="only for an entry that needs a container"):
        _manifest(sandbox={"image": IMAGE})
    with pytest.raises(ValueError, match="names a need twice"):
        _manifest(sandbox={"needs": ["gpu", "gpu"]})


def test_the_container_engine_need_names_its_allowed_images_and_only_then():
    m = _manifest(sandbox={"needs": ["container-engine"], "engine_images": [IMAGE]})
    assert m.sandbox.engine_images[0].digest == DIGEST
    with pytest.raises(ValueError, match="names its allowed sandbox.engine_images"):
        _manifest(sandbox={"needs": ["container-engine"]})
    with pytest.raises(ValueError, match="only for an entry that needs the container engine"):
        _manifest(sandbox={"engine_images": [IMAGE]})
    # An entry runs on a container image itself, or starts containers of its own, not both.
    with pytest.raises(ValueError, match="not both"):
        _manifest(sandbox={"needs": ["container", "container-engine"], "image": IMAGE,
                           "engine_images": [IMAGE]})


@pytest.mark.parametrize("ref", ["docker.io/library/python:3.12", "library/python",
                                 "https://docker.io/library/python", "docker.io/"])
def test_an_image_ref_is_registry_and_repository_without_a_tag(ref):
    with pytest.raises(ValueError, match="registry/repository"):
        _manifest(sandbox={"needs": ["container"], "image": {**IMAGE, "ref": ref}})


@pytest.mark.parametrize("digest", ["latest", "sha256:abc", "sha512:" + "a" * 128])
def test_an_image_is_pinned_by_its_sha256_digest(digest):
    with pytest.raises(ValueError, match="sha256:<64 hex digits>"):
        _manifest(sandbox={"needs": ["container"], "image": {**IMAGE, "digest": digest}})


def test_network_hosts_are_distinct_plain_names_and_never_a_model_providers():
    assert _manifest(network={"hosts": ["api.osv.dev", "pypi.org"]}).network.hosts == (
        "api.osv.dev", "pypi.org")
    with pytest.raises(ValueError, match="model provider"):
        _manifest(network={"hosts": ["api.openai.com"]})
    with pytest.raises(ValueError, match="twice"):
        _manifest(network={"hosts": ["pypi.org", "pypi.org"]})
    with pytest.raises(ValueError, match="more than"):
        _manifest(network={"hosts": [f"h{i}.example.org" for i in range(40)]})
    with pytest.raises(ValueError, match="plain host names"):
        _manifest(network={"hosts": ["*.example.org"]})


def test_the_gpu_is_required_by_the_need_or_compute_and_optional_only_by_compute():
    assert needs.gpu_mode(_manifest()) == "none"
    assert needs.gpu_mode(_manifest(compute={"gpu": "optional"})) == "optional"
    assert needs.gpu_mode(_manifest(compute={"gpu": "required"})) == "required"
    assert needs.gpu_mode(_manifest(sandbox={"needs": ["gpu"]})) == "required"


# ---------------------------------------------------------------------------------------
# The support matrix: built, and available only where this computer can give it
# ---------------------------------------------------------------------------------------

@pytest.fixture
def probes(monkeypatch):
    if sys.platform == "win32":
        # The stand-in entry names no platforms, so it is built for Linux and macOS: on Windows
        # the matrix is read as on x64 Linux, each need as this computer gives it.
        monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    found = {"display": "", "container": "", "gpu": ""}
    monkeypatch.setattr(needs, "problem", lambda need: found[need])
    return found


@pytest.mark.parametrize("need", ["display", "container", "gpu"])
def test_a_need_is_supported_exactly_where_this_computer_can_give_it(probes, need,
                                                                    monkeypatch):
    extra = {"image": IMAGE} if need == "container" else {}
    m = _manifest(sandbox={"needs": [need], **extra})
    if sys.platform == "darwin" and need != "gpu":
        # On a Mac a display and a container are given by this Mac's Linux VM
        # (harness.machines.local_vm.reason): supported exactly when it is set up, else
        # refused saying so and how.
        monkeypatch.setattr(local_vm, "state", lambda: {"ready": True})
        assert support.refusal(m, "api_key") == ""
        monkeypatch.setattr(local_vm, "state", dict)
        why = support.refusal(m, "api_key")
        assert why.startswith(f"Echo agent {local_vm.reason(m)}, which on a Mac runs in this "
                              "Mac's Linux VM"), why
        assert all(support.refusal(m, "api_key", k) for k in support.COMPUTE)
        return
    if sys.platform == "win32" and need == "container":
        # On Windows a container is given by this PC's Linux VM (harness.machines.windows_vm
        # .reason): supported exactly when it is set up, else refused saying so and how.
        from harness.machines import windows_vm

        monkeypatch.setattr(windows_vm, "state", lambda: {"ready": True})
        assert support.refusal(m, "api_key") == ""
        monkeypatch.setattr(windows_vm, "state", dict)
        monkeypatch.setattr(windows_vm, "unavailable", lambda: "")
        why = support.refusal(m, "api_key")
        assert why.startswith(f"Echo agent {windows_vm.reason(m)}, which on Windows runs in "
                              "this PC's Linux VM"), why
        assert all(support.refusal(m, "api_key", k) for k in support.COMPUTE)
        return
    assert support.refusal(m, "api_key") == ""
    probes[need] = f"needs {need}, and this computer lacks the piece"
    assert support.refusal(m, "api_key") == f"Echo agent needs {need}, and this computer lacks the piece"
    assert all(support.refusal(m, "api_key", k) for k in support.COMPUTE)


def test_a_required_gpu_in_compute_is_checked_like_the_need(probes):
    m = _manifest(compute={"gpu": "required"})
    probes["gpu"] = "needs a GPU, and there is none"
    assert "needs a GPU" in support.refusal(m, "api_key")
    assert support.refusal(_manifest(compute={"gpu": "optional"}), "api_key") == ""


def test_hosts_are_supported_and_reported_per_host(probes):
    m = _manifest(network={"hosts": ["api.osv.dev"]}, sandbox={"needs": ["display"]})
    probes["display"] = "needs a virtual display, and Xvfb is not installed here"
    assert needs.report(m) == {"display": probes["display"], "host:api.osv.dev": ""}
    assert support.refusal(_manifest(network={"hosts": ["api.osv.dev"]}), "api_key") == ""


def test_needs_are_refused_off_linux_macos_and_windows(monkeypatch):
    monkeypatch.setattr(needs.sys, "platform", "freebsd14")
    assert "only on Linux and macOS" in needs.problem("container")
    monkeypatch.setattr(needs.sys, "platform", "win32")
    assert "this PC's Linux VM" in needs.problem("container")


# ---------------------------------------------------------------------------------------
# The GPU
# ---------------------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform == "win32",
                    reason="a PCI device's folder is named with a colon, which Windows does not "
                           "allow in a file name; a GPU is passed into Linux's jail only")
def test_gpu_device_nodes_and_their_sys_folders_are_found(tmp_path):
    dev, sys_ = tmp_path / "dev", tmp_path / "sys"
    (dev / "dri").mkdir(parents=True)
    (dev / "dri" / "renderD128").touch()
    (dev / "kfd").touch()
    (dev / "nvidia0").touch()
    (dev / "null").touch()
    pci = sys_ / "devices" / "pci0000:00" / "0000:c4:00.0"
    (pci / "drm" / "card1").mkdir(parents=True)
    (sys_ / "dev" / "char").mkdir(parents=True)
    (sys_ / "class" / "drm" / "renderD128").mkdir(parents=True)
    (sys_ / "class" / "drm" / "renderD128" / "device").symlink_to(pci)
    (sys_ / "class" / "drm" / "card1-eDP-1").mkdir()
    (sys_ / "class" / "drm" / "card1-eDP-1" / "device").symlink_to(pci / "drm" / "card1")
    found = gpu.devices(dev, sys_)
    assert found.nodes == (dev / "dri", dev / "kfd", dev / "nvidia0")
    assert found.sys == (sys_ / "dev" / "char", sys_ / "class" / "drm", pci)
    assert ("--dev-bind", str(dev / "kfd"), str(dev / "kfd")) in found.mounts()
    assert ("--ro-bind", str(pci), str(pci)) in found.mounts()
    assert gpu.problem(found) == ""


def test_no_gpu_is_refused_by_name(tmp_path):
    (tmp_path / "dev").mkdir()
    found = gpu.devices(tmp_path / "dev", tmp_path / "sys")
    assert found.mounts() == ()
    assert "no /dev/dri render node" in gpu.problem(found)


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root may open any node")
def test_a_gpu_node_this_user_cannot_open_is_not_shown(tmp_path):
    (tmp_path / "dev").mkdir()
    node = tmp_path / "dev" / "kfd"
    node.touch()
    node.chmod(0)
    assert gpu.devices(tmp_path / "dev", tmp_path / "sys").nodes == ()


# ---------------------------------------------------------------------------------------
# The container's jail: the image as the root, the forwarder through the host's loader
# ---------------------------------------------------------------------------------------

@pytest.fixture
def host(monkeypatch, tmp_path):
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    real_which = shutil.which
    monkeypatch.setattr(shutil, "which",
                        lambda name, *a, **k: BWRAP if name == "bwrap" else real_which(name))
    monkeypatch.setattr(host_view, "runtime_args", lambda: ["--ro-bind", "/usr", "/usr"])
    monkeypatch.setattr(confine_check, "jailed", lambda argv: argv)
    return home


@LINUX_CONTAINER
def test_a_container_jail_has_the_image_as_root_and_the_same_controls(host, tmp_path):
    rootfs = tmp_path / "rootfs"
    root = jail.Root(rootfs=rootfs, loader="/usr/lib/x-test/ld.so",
                     libdirs=("/usr/lib/x-test", "/usr/lib"))
    fwd = jail.Forward(socket=tmp_path / "relay.sock", forwarder=tmp_path / "fwd.py",
                       port=18080, python="/usr/bin/python3-x-test",
                       inside="/run/haskap-proxy.sock")
    layout = jail.JailSpec(chdir=tmp_path, mounts=(jail.rw(tmp_path / "ws"),), forward=fwd,
                           root=root)
    if sys.platform == "darwin":
        # A container entry runs in this Mac's Linux VM, whose Haskap builds this jail; the
        # Mac's own sandbox refuses an image as its root rather than run without it.
        with pytest.raises(macos_jail.Unsupported, match="container's image as the jail's root"):
            jail.argv(layout, ["/bin/sh", "-c", "true"], missing=RuntimeError("no sandbox"))
        return
    argv = jail.argv(layout, ["/bin/sh", "-c", "true"], missing=RuntimeError("no bwrap"))
    assert argv == [
        BWRAP, "--unshare-user", "--uid", "0", "--gid", "0", "--overlay-src", str(rootfs),
        "--tmp-overlay", "/", *jail.BASE_FLAGS,
        "--ro-bind", "/usr", "/run/haskap-host/usr", "--tmpfs", str(host),
        "--bind", str(tmp_path / "ws"), str(tmp_path / "ws"),
        "--unshare-net", "--bind", str(tmp_path / "relay.sock"), "/run/haskap-proxy.sock",
        "--ro-bind", str(tmp_path / "fwd.py"), "/run/haskap-forward.py",
        *jail_tie.bind(), "--chdir", str(tmp_path), "--", *root.through_host(jail_tie.started(())),
        "/run/haskap-host/usr/lib/x-test/ld.so", "--library-path",
        "/run/haskap-host/usr/lib/x-test:/run/haskap-host/usr/lib",
        "/run/haskap-host/usr/bin/python3-x-test", "-I", "/run/haskap-forward.py", "18080",
        "/run/haskap-proxy.sock", "--", "/bin/sh", "-c", "true"]
    # The host's own places are not the root's: only its /usr, at the side.
    assert "--overlay-src" in argv and argv.index("--overlay-src") < argv.index("--proc")


def test_a_host_program_outside_usr_cannot_be_started_in_a_container():
    root = jail.Root(rootfs=Path("/r"), loader="/usr/lib/ld.so", libdirs=("/usr/lib",))
    with pytest.raises(ValueError, match="not in the host's /usr"):
        root.through_host(["/opt/python/bin/python3"])


@pytest.mark.skipif(not os.path.isfile("/usr/bin/python3"), reason="no system python3")
def test_the_hosts_loader_is_found_for_its_python(tmp_path):
    try:
        root = container.root_for(tmp_path)
    except container.ImageError as exc:
        pytest.skip(str(exc))
    assert root.loader.startswith("/usr/") and os.path.isfile(root.loader)
    assert root.libdirs and all(d.startswith("/usr/") for d in root.libdirs)


# ---------------------------------------------------------------------------------------
# Unpacking a layer rootless
# ---------------------------------------------------------------------------------------

def _layer(path: Path, members: list[tuple]) -> Path:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for kind, name, *rest in members:
            info = tarfile.TarInfo(name)
            data = b""
            if kind == "dir":
                info.type, info.mode = tarfile.DIRTYPE, rest[0] if rest else 0o755
            elif kind == "file":
                data = rest[0]
                info.size, info.mode = len(data), rest[1] if len(rest) > 1 else 0o644
            elif kind == "sym":
                info.type, info.linkname = tarfile.SYMTYPE, rest[0]
            elif kind == "hard":
                info.type, info.linkname = tarfile.LNKTYPE, rest[0]
            elif kind == "chr":
                info.type, info.devmajor, info.devminor = tarfile.CHRTYPE, 1, 3
            tar.addfile(info, io.BytesIO(data) if data else None)
    path.write_bytes(gzip.compress(buf.getvalue()))
    return path


GZ = "application/vnd.oci.image.layer.v1.tar+gzip"


@LINUX_CONTAINER
def test_layers_unpack_rootless_with_whiteouts_and_nothing_outside_the_root(tmp_path):
    rootfs = tmp_path / "img" / "rootfs"
    rootfs.mkdir(parents=True)
    container.apply_layer(rootfs, _layer(tmp_path / "l1", [
        ("dir", "etc/"), ("dir", "usr/bin/", 0o555), ("file", "usr/bin/tool", b"t", 0o4755),
        ("sym", "bin", "usr/bin"), ("sym", "etc/escape", "/"),
        ("sym", "etc/out", "../../../../outside"), ("chr", "dev/null"),
        ("file", "etc/keep", b"k"), ("file", "etc/gone", b"g"),
        ("dir", "opt/d/"), ("file", "opt/d/a", b"a"), ("file", "opt/d/b", b"b")]), GZ)
    container.apply_layer(rootfs, _layer(tmp_path / "l2", [
        ("file", "etc/.wh.gone", b""), ("file", "opt/d/.wh..wh..opq", b""),
        ("file", "opt/d/c", b"c"), ("file", "etc/escape/pwned", b"p"),
        ("file", "etc/out/x", b"x"), ("hard", "etc/hl", "usr/bin/tool"),
        ("file", "bin/through-link", b"l")]), GZ)
    assert (rootfs / "etc" / "keep").read_bytes() == b"k"
    assert not (rootfs / "etc" / "gone").exists()
    assert sorted(p.name for p in (rootfs / "opt" / "d").iterdir()) == ["c"]
    # Written through links as the container would see them: inside the root, never out.
    assert (rootfs / "pwned").read_bytes() == b"p"
    assert (rootfs / "outside" / "x").read_bytes() == b"x"
    assert not (tmp_path / "outside").exists() and not Path("/pwned").exists()
    assert (rootfs / "usr" / "bin" / "through-link").read_bytes() == b"l"
    # No setuid; the owner can always change what a later layer replaces; no devices.
    mode = (rootfs / "usr" / "bin" / "tool").stat().st_mode
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert mode & 0o7000 == 0 and mode & 0o600 == 0o600
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (rootfs / "usr" / "bin").stat().st_mode & 0o700 == 0o700
    assert not (rootfs / "dev" / "null").exists()
    assert os.path.samefile(rootfs / "etc" / "hl", rootfs / "usr" / "bin" / "tool")


ZSTD = "application/vnd.oci.image.layer.v1.tar+zstd"


@LINUX_CONTAINER
def test_a_zstd_layer_unpacks_without_the_systems_zstd(tmp_path, monkeypatch):
    import zstandard

    # No zstd program anywhere: the decoder is Haskap's own pinned one.
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    plain = gzip.decompress(_layer(tmp_path / "l1", [
        ("dir", "etc/"), ("file", "etc/zstd-layer", b"z")]).read_bytes())
    blob = tmp_path / "layer.zst"
    blob.write_bytes(zstandard.ZstdCompressor().compress(plain))
    rootfs = tmp_path / "rootfs"
    rootfs.mkdir()
    container.apply_layer(rootfs, blob, ZSTD)
    assert (rootfs / "etc" / "zstd-layer").read_bytes() == b"z"
    # A layer that is not zstd is refused, and nothing is kept of it.
    bad = tmp_path / "bad.zst"
    bad.write_bytes(b"not zstd at all")
    with pytest.raises(container.ImageError, match="zstd layer could not be read"):
        container.apply_layer(rootfs, bad, ZSTD)
    assert not bad.with_suffix(".tar").exists()


@pytest.mark.parametrize("members", [[("file", "../evil", b"e")],
                                     [("hard", "etc/hl", "../../outside")],
                                     [("hard", "etc/hl", "nothing/here")]])
def test_a_layer_member_climbing_out_or_linking_to_nothing_is_refused(tmp_path, members):
    rootfs = tmp_path / "rootfs"
    rootfs.mkdir()
    with pytest.raises(container.ImageError, match="refused"):
        container.apply_layer(rootfs, _layer(tmp_path / "bad", members), GZ)
    assert not (tmp_path / "evil").exists()


# ---------------------------------------------------------------------------------------
# Pulling: by digest only, anonymously, every blob checked
# ---------------------------------------------------------------------------------------

def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


# A registry in memory that asks for an anonymous token first, as Docker Hub does.
class _FakeRegistry:

    def __init__(self, layer: bytes, *, arch: str = "amd64", realm: str = "https://auth.example/token"):
        self.layer = layer
        self.config = json.dumps({"config": {"Env": ["PATH=/opt/bin:/usr/bin", "LANG=C"]}}).encode()
        self.manifest = json.dumps({
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"digest": _digest(self.config), "size": len(self.config)},
            "layers": [{"mediaType": GZ, "digest": _digest(layer), "size": len(layer)}]}).encode()
        self.index = json.dumps({
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [{"digest": _digest(self.manifest),
                           "platform": {"os": "linux", "architecture": arch}}]}).encode()
        self.realm = realm
        self.calls: list[tuple[str, dict]] = []

    def blobs(self) -> dict[str, bytes]:
        return {_digest(b): b for b in (self.index, self.manifest, self.config, self.layer)}

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        if url.startswith(self.realm):
            return 200, {}, io.BytesIO(json.dumps({"token": "anon"}).encode())
        if headers.get("Authorization") != "Bearer anon":
            return 401, {"www-authenticate": f'Bearer realm="{self.realm}",'
                         'service="registry.example",scope="repository:library/python:pull"'}, \
                io.BytesIO(b"")
        digest = url.rsplit("/", 1)[1]
        data = self.blobs().get(digest)
        return (200, {}, io.BytesIO(data)) if data is not None else (404, {}, io.BytesIO(b""))


@pytest.fixture
def images(tmp_path, monkeypatch):
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    return tmp_path / "images"


@LINUX_CONTAINER
def test_an_image_is_pulled_by_digest_checked_and_unpacked(tmp_path, images):
    layer = _layer(tmp_path / "l", [("dir", "etc/"), ("file", "etc/os-release", b"ID=test\n")])
    reg = _FakeRegistry(layer.read_bytes())
    pin = container.Pin(ref="docker.io/library/python", digest=_digest(reg.index))
    assert container.installed(pin) is None
    line = container.pull(pin, fetch=reg, machine="x86_64")
    assert "every sha256 checked" in line
    rootfs, config = container.installed(pin)
    assert (rootfs / "etc" / "os-release").read_bytes() == b"ID=test\n"
    assert container.image_env(config) == {"PATH": "/opt/bin:/usr/bin", "LANG": "C"}
    urls = [u for u, _h in reg.calls]
    assert urls[0] == f"https://registry-1.docker.io/v2/library/python/manifests/{pin.digest}"
    assert all("Authorization" not in h or h["Authorization"] == "Bearer anon"
               for _u, h in reg.calls)
    assert [p.name for p in images.iterdir()] == [pin.digest.removeprefix("sha256:")]
    # Pulled once: a second pull asks nothing.
    n = len(reg.calls)
    assert "already pulled" in container.pull(pin, fetch=reg)
    assert len(reg.calls) == n


def test_a_changed_blob_is_refused_and_nothing_is_kept(tmp_path, images):
    layer = _layer(tmp_path / "l", [("file", "x", b"x")])
    reg = _FakeRegistry(layer.read_bytes())
    good = _digest(reg.layer)
    reg.layer = reg.layer + b"tampered"
    reg.blobs = lambda: {_digest(reg.index): reg.index, _digest(reg.manifest): reg.manifest,
                         _digest(reg.config): reg.config, good: reg.layer}
    pin = container.Pin(ref="docker.io/library/python", digest=_digest(reg.index))
    with pytest.raises(container.ImageError, match="refused: blob"):
        container.pull(pin, fetch=reg, machine="x86_64")
    assert container.installed(pin) is None
    assert list(images.iterdir()) == []


def test_a_manifest_not_matching_its_pinned_digest_is_refused(tmp_path, images):
    reg = _FakeRegistry(_layer(tmp_path / "l", [("file", "x", b"x")]).read_bytes())
    real = reg.blobs
    reg.blobs = lambda: {DIGEST: reg.index, **real()}
    with pytest.raises(container.ImageError, match="refused: the registry's"):
        container.pull(container.Pin(ref="docker.io/library/python", digest=DIGEST),
                       fetch=reg, machine="x86_64")


def test_an_image_without_this_machines_platform_is_refused(tmp_path, images):
    reg = _FakeRegistry(_layer(tmp_path / "l", [("file", "x", b"x")]).read_bytes(),
                        arch="riscv64")
    with pytest.raises(container.ImageError, match="no linux/amd64 manifest"):
        container.pull(container.Pin(ref="docker.io/library/python",
                                     digest=_digest(reg.index)), fetch=reg, machine="x86_64")


def test_a_registry_asking_for_a_sign_in_elsewhere_is_refused(tmp_path, images):
    reg = _FakeRegistry(_layer(tmp_path / "l", [("file", "x", b"x")]).read_bytes(),
                        realm="http://auth.example/token")
    with pytest.raises(container.ImageError, match="only public images"):
        container.pull(container.Pin(ref="ghcr.io/example/tool",
                                     digest=_digest(reg.index)), fetch=reg, machine="x86_64")


def test_only_https_is_fetched():
    with pytest.raises(container.ImageError, match="not https"):
        container._urlopen("http://registry.example/v2/", {})


# ---------------------------------------------------------------------------------------
# The display's own jail, and finding its server
# ---------------------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform == "darwin",
                    reason="a Mac refuses a display natively (display.problem): it runs in "
                           "this Mac's Linux VM")
@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows refuses a virtual display (needs.WINDOWS_REFUSALS): Xvfb "
                           "runs in Linux's jail only")
def test_the_display_server_runs_in_a_jail_of_its_own_on_a_private_socket(host, tmp_path):
    pinned = tmp_path / "xvfb"
    d = display.Display(display.Server(binary=pinned / "usr/bin/Xvfb", binds=(pinned,)),
                        parent=tmp_path)
    try:
        argv = d.argv()
        assert "--unshare-net" in argv
        assert ["--bind", str(d.dir), "/tmp/.X11-unix"] == argv[argv.index(str(d.dir)) - 1:
                                                                argv.index(str(d.dir)) + 2]
        assert ["--ro-bind", str(pinned), str(pinned)] == argv[argv.index(str(pinned)) - 1:
                                                              argv.index(str(pinned)) + 2]
        inner = argv[argv.index("--") + 1:]
        assert inner == [*jail_tie.started(()), str(pinned / "usr/bin/Xvfb"), ":99", "-screen", "0", display.SCREEN,
                         "-nolisten", "tcp", "-nolisten", "local", "-noreset"]
        assert d.mounts() == (("--bind", str(d.dir), "/tmp/.X11-unix"),)
        assert d.env() == {"DISPLAY": ":99"}
        if os.name != "nt":  # Windows has no permission bits: its access lists decide
            assert d.dir.stat().st_mode & 0o777 == 0o700
    finally:
        d.close()
    assert not d.dir.exists()


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Xvfb is looked for on Linux only: Windows refuses a virtual display "
                           "before (needs.WINDOWS_REFUSALS)")
def test_without_an_x_server_the_display_is_refused_naming_how_to_get_one(monkeypatch):
    if sys.platform == "darwin":
        # macOS has no Xvfb to install as an ordinary user: a display entry runs in this Mac's
        # Linux VM (harness.machines.local_vm), and natively the need is refused saying why.
        assert display.problem() == needs.MAC_REFUSALS["display"]
        assert "XQuartz" in display.problem()
        return
    monkeypatch.setattr(display, "server", lambda: None)
    monkeypatch.setattr(display.shutil, "which",
                        lambda n, *a, **k: BWRAP if n in ("bwrap", "dpkg-deb") else None)
    monkeypatch.setattr(display, "_distro_matches", lambda decl: False)
    assert "install the system's Xvfb package" in display.problem()
    monkeypatch.setattr(display, "_distro_matches", lambda decl: True)
    assert "installs the pinned Xvfb" in display.problem()


def test_the_pinned_xvfb_is_declared_with_its_sha256_and_size():
    decl = display.declared()
    pin = decl["x86_64"]
    assert pin["url"].startswith("https://") and len(pin["sha256"]) == 64
    assert int(pin["size"]) > 0 and decl["version"] and decl["licence"]


def test_a_download_not_matching_its_pin_is_refused(tmp_path):
    def fetch(url):
        return io.BytesIO(b"not the deb")

    dest = tmp_path / "x.deb"
    with pytest.raises(display.DisplayError, match="refused"):
        display._download("https://example.org/x.deb", dest, 11, "0" * 64, fetch=fetch)
    assert not dest.exists()
    with pytest.raises(display.DisplayError, match="larger than pinned"):
        display._download("https://example.org/x.deb", dest, 3, "0" * 64, fetch=fetch)


# ---------------------------------------------------------------------------------------
# The way out with hosts of its own
# ---------------------------------------------------------------------------------------

def _server(handle) -> tuple[socket.socket, int]:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(c,), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return srv, srv.getsockname()[1]


def _pong(c: socket.socket) -> None:
    with c:
        if c.recv(100) == b"ping":
            c.sendall(b"pong")


def _proxy(c: socket.socket) -> None:
    with c:
        head = c.recv(4096)
        c.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 5\r\n\r\nproxy"
                  if head.startswith(b"POST /chat") else b"HTTP/1.0 400 x\r\n\r\n")


def _ask(path: Path, data: bytes) -> tuple[socket.socket, bytes]:
    s = unix_client.connect(str(path), 5)
    s.sendall(data)
    return s, s.recv(4096)


@pytest.fixture
def upstreams():
    a, a_port = _server(_pong)
    p, p_port = _server(_proxy)
    yield a_port, p_port
    a.close()
    p.close()


def test_one_way_out_carries_the_proxy_and_exactly_the_allowed_hosts(tmp_path, upstreams):
    a_port, p_port = upstreams
    g = way_out.HostsGate(("api.osv.dev",), relay_port=p_port, parent=tmp_path,
                          resolve=lambda h, port: ("127.0.0.1", a_port))
    try:
        s, answer = _ask(g.path, b"CONNECT api.osv.dev:443 HTTP/1.1\r\nHost: x\r\n\r\n")
        assert answer.startswith(b"HTTP/1.1 200")
        s.sendall(b"ping")
        assert s.recv(10) == b"pong"
        s.close()
        for target in (b"evil.example:443", b"api.osv.dev:80", b"API.OSV.DEV.evil.example:443"):
            s, answer = _ask(g.path, b"CONNECT " + target + b" HTTP/1.1\r\n\r\n")
            assert answer.startswith(b"HTTP/1.1 403"), target
            s.close()
        s, answer = _ask(g.path, b"POST /chat/completions HTTP/1.0\r\nContent-Length: 0\r\n\r\n")
        assert answer.endswith(b"proxy")
        s.close()
    finally:
        g.close()
    assert g.reached() == ["api.osv.dev:443"]
    assert g.refused() == ["evil.example:443", "api.osv.dev:80",
                           "api.osv.dev.evil.example:443"]


def test_without_a_proxy_a_plain_request_is_refused_and_a_plan_host_follows_its_switch(
        tmp_path, upstreams):
    a_port, _p = upstreams
    g = way_out.HostsGate(("api.osv.dev",), plan_hosts=("api.anthropic.com",),
                          admit=lambda: False, parent=tmp_path,
                          resolve=lambda h, port: ("127.0.0.1", a_port))
    try:
        s, answer = _ask(g.path, b"GET / HTTP/1.0\r\n\r\n")
        assert answer.startswith(b"HTTP/1.1 403")
        s.close()
        s, answer = _ask(g.path, b"CONNECT api.anthropic.com:443 HTTP/1.1\r\n\r\n")
        assert answer.startswith(b"HTTP/1.1 403")
        s.close()
        s, answer = _ask(g.path, b"CONNECT api.osv.dev:443 HTTP/1.1\r\n\r\n")
        assert answer.startswith(b"HTTP/1.1 200")
        s.close()
    finally:
        g.close()
    whys = {x["target"]: x["why"] for x in g.seen if not x["allowed"]}
    assert whys == {"GET / HTTP/1.0": "not a CONNECT",
                    "api.anthropic.com:443": "the connection is turned off"}


def test_the_way_out_is_chosen_by_one_rule_and_refusals_become_events(tmp_path, monkeypatch):
    from harness.runtime import proxy_socket

    monkeypatch.setattr(entry_run, "_plan_switch", lambda c: (lambda: True))
    plain = _manifest()
    hosts = _manifest(network={"hosts": ["api.osv.dev"]})
    relay = object()
    monkeypatch.setattr(proxy_socket, "serve", lambda port, parent: relay)
    assert entry_run._way_out(plain, "api_key", False, tmp_path, None, "g", 1) is relay
    events: list[dict] = []
    with entry_run._way_out(hosts, "api_key", False, tmp_path, events.append, "g", 9) as path:
        s, answer = _ask(Path(path), b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n")
        assert answer.startswith(b"HTTP/1.1 403")
        s.close()
    assert events == [{"event": "adapter_control", "control": "gate_refused",
                       "reason": "evil.example:443: not on the allow-list", "grant_id": "g"}]
    seen: list = []
    real = way_out.HostsGate.__init__

    def spy(self, *a, **k):
        seen.append((a, k))
        real(self, *a, **k)

    monkeypatch.setattr(way_out.HostsGate, "__init__", spy)
    with entry_run._way_out(hosts, "claude_sub", True, tmp_path, events.append, "g", 9):
        pass
    assert seen[0][0] == (("api.osv.dev",),)
    assert seen[0][1]["plan_hosts"] == support.NATIVE_HOSTS["claude_sub"]
    assert "relay_port" not in seen[0][1]
    # A plan's gate with no hosts of the entry's own stays the plan's gate alone.
    gate = entry_run._way_out(plain, "claude_sub", True, tmp_path, events.append, "g", 9)
    with gate as path:
        assert Path(path).exists()
    assert len(seen) == 1


# ---------------------------------------------------------------------------------------
# The broker adds each need from the manifest
# ---------------------------------------------------------------------------------------

@pytest.fixture
def brokered(tmp_path, monkeypatch, host):
    if sys.platform == "win32":
        pytest.skip("checks the broker's bubblewrap (Linux) or Seatbelt (macOS) command; a "
                    "Windows jail's launch is checked by tests/platform/windows/test_windows_jail.py")
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (inst, ws, ptmp):
        d.mkdir(parents=True)
    (ptmp / "relay.sock").touch()
    state = {"manifest": _manifest()}
    monkeypatch.setattr(registry, "get", lambda i, base=None: SimpleNamespace(
        id="echo-agent", source_dir=None, adapter_dir=tmp_path, manifest=state["manifest"]))
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": "echo-agent", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/true"], "env": {"PATH": "/usr/bin"}, "chdir": str(ws),
                    "ro": [], "rw": [str(ws)]}}

    def command(manifest_=None, **kw):
        if manifest_ is not None:
            state["manifest"] = manifest_
        return b.command(req, **kw)

    return command


def test_an_entry_without_needs_gets_none_of_them(brokered):
    cmd, env, _ = brokered()
    assert "--dev-bind" not in cmd and "--overlay-src" not in cmd
    assert "DISPLAY" not in env and "HTTPS_PROXY" not in env


def test_the_gpu_is_bound_when_asked_for_and_refused_when_required_and_absent(brokered,
                                                                              monkeypatch):
    fake = gpu.Devices(nodes=(Path("/dev/dri"),), sys=(Path("/sys/class/drm"),))
    monkeypatch.setattr(gpu, "devices", lambda: fake)
    if sys.platform == "darwin":
        # A Mac's sandbox has no device form: a GPU found is never bound (refused, not left
        # out unseen); with none (as on every Mac) an optional GPU is left out, and a required
        # one refused in the catalog's words (needs.MAC_REFUSALS).
        with pytest.raises(broker.Refused, match="--dev-bind, which has no macOS sandbox form"):
            brokered(_manifest(compute={"gpu": "optional"}))
        monkeypatch.setattr(gpu, "devices", lambda: gpu.Devices())
        cmd, _env, _ = brokered(_manifest(compute={"gpu": "optional"}))
        assert cmd[0] == macos_jail.SANDBOX_EXEC and "--dev-bind" not in cmd
        with pytest.raises(broker.Refused, match="needs a GPU passed into its sandbox"):
            brokered(_manifest(sandbox={"needs": ["gpu"]}))
        return
    cmd, _env, _ = brokered(_manifest(compute={"gpu": "optional"}))
    i = cmd.index("--dev-bind")
    assert cmd[i:i + 3] == ["--dev-bind", "/dev/dri", "/dev/dri"]
    monkeypatch.setattr(gpu, "devices", lambda: gpu.Devices())
    cmd, _env, _ = brokered(_manifest(compute={"gpu": "optional"}))
    assert "--dev-bind" not in cmd
    with pytest.raises(broker.Refused, match="needs a GPU"):
        brokered(_manifest(sandbox={"needs": ["gpu"]}))


def test_a_display_is_bound_in_and_refused_when_none_was_started(brokered):
    m = _manifest(sandbox={"needs": ["display"]})
    screen = SimpleNamespace(mounts=lambda: (("--bind", "/tmp/hx", "/tmp/.X11-unix"),),
                             env=lambda: {"DISPLAY": ":99"})
    if sys.platform == "darwin":
        # macOS has no X display to give: on a Mac a display entry runs in its Linux VM, and
        # the Mac's own broker refuses it, a screen or not.
        for given in (None, screen):
            with pytest.raises(broker.Refused, match="virtual X display, which macOS does not"):
                brokered(m, display=given)
        return
    with pytest.raises(broker.Refused, match="needs a virtual display"):
        brokered(m)
    cmd, env, _ = brokered(m, display=screen)
    assert env["DISPLAY"] == ":99"
    i = cmd.index("/tmp/hx")
    assert cmd[i - 1:i + 2] == ["--bind", "/tmp/hx", "/tmp/.X11-unix"]


def test_a_container_runs_on_its_pulled_image_with_the_images_environment(brokered, tmp_path,
                                                                          monkeypatch):
    m = _manifest(sandbox={"needs": ["container"], "image": IMAGE})
    monkeypatch.setattr(container, "problem", lambda: "")
    monkeypatch.setattr(container, "installed", lambda pin: None)
    rootfs = tmp_path / "rootfs"
    pulled = (rootfs, {"config": {"Env": ["PATH=/opt/conda/bin:/usr/bin", "LANG=C.UTF-8"]}})
    if sys.platform == "darwin":
        # macOS runs no Linux container natively: on a Mac a container entry runs in its Linux
        # VM, and the Mac's own broker refuses it, pulled or not.
        for got in (None, pulled):
            monkeypatch.setattr(container, "installed", lambda pin, got=got: got)
            with pytest.raises(broker.Refused, match="macOS cannot run a Linux container"):
                brokered(m)
        return
    with pytest.raises(broker.Refused, match="not pulled as pinned"):
        brokered(m)
    monkeypatch.setattr(container, "installed", lambda pin: pulled)
    monkeypatch.setattr(container, "root_for", lambda r, python: jail.Root(
        rootfs=r, loader="/usr/lib/ld.so", libdirs=("/usr/lib",)))
    cmd, env, _ = brokered(m)
    assert cmd[1:10] == ["--unshare-user", "--uid", "0", "--gid", "0", "--overlay-src",
                         str(rootfs), "--tmp-overlay", "/"]
    # The plan's environment wins over the image's.
    assert env["PATH"] == "/usr/bin" and env["LANG"] == "C.UTF-8"
    monkeypatch.setattr(container, "problem", lambda: "needs a container sandbox, and no")
    with pytest.raises(broker.Refused, match="needs a container sandbox"):
        brokered(m)


def test_hosts_of_its_own_get_the_proxy_variables_of_the_one_way_out(brokered):
    cmd, env, _ = brokered(_manifest(network={"hosts": ["api.osv.dev"]}))
    port = broker.PROXY_PORT
    if sys.platform == "darwin":
        # Two jails on a Mac share its loopback: the way out is a port of this launch's own
        # (macos_jail's relay), the one address its policy lets it reach.
        port = int(env["HTTPS_PROXY"].rsplit(":", 1)[1])
        assert port != broker.PROXY_PORT
        assert f'(allow network-outbound (remote tcp "localhost:{port}"))' in cmd[2]
    assert env["HTTPS_PROXY"] == env["https_proxy"] == f"http://127.0.0.1:{port}"
    assert env["NO_PROXY"] == "127.0.0.1,localhost"


# ---------------------------------------------------------------------------------------
# An entry that calls no model
# ---------------------------------------------------------------------------------------

NO_MODEL = {"models": {"protocol": "none",
                       "connections": dict.fromkeys(manifest.CONNECTIONS, "unsupported")}}


def test_an_entry_that_calls_no_model_works_on_every_connection_but_keeps_its_needs(probes):
    m = _manifest(**NO_MODEL)
    assert {c: support.refusal(m, c) for c in manifest.CONNECTIONS} == dict.fromkeys(
        manifest.CONNECTIONS, "")
    assert "machine" in support.refusal(m, "local", "machine")
    probes["gpu"] = "needs a GPU, and there is none"
    assert "needs a GPU" in support.refusal(_manifest(**NO_MODEL, compute={"gpu": "required"}),
                                            "local")


def test_an_entry_that_calls_no_model_has_no_network_unless_it_has_hosts(brokered, tmp_path):
    cmd, env, tokens = brokered(_manifest(**NO_MODEL))
    if sys.platform == "darwin":
        # The same on a Mac, as a Seatbelt policy: no network at all, then with hosts of its
        # own only its way out's loopback port (a port of this launch's own).
        assert cmd[0] == macos_jail.SANDBOX_EXEC and "network-outbound (remote" not in cmd[2]
        assert cmd[-1] == "/bin/true" and "HTTPS_PROXY" not in env and tokens == {}
        cmd, env, _ = brokered(_manifest(**NO_MODEL, network={"hosts": ["api.osv.dev"]}))
        port = int(env["HTTPS_PROXY"].rsplit(":", 1)[1])
        assert f'(allow network-outbound (remote tcp "localhost:{port}"))' in cmd[2]
        return
    # (The forwarder, as the Python starts it or as its native form does: jail.Forward.)
    def forwarder(cmd):
        return any(a in ("/run/haskap-forward.py", f"{jail.RELAY_DIR}/claude_forward.py")
                   for a in cmd)

    opts = cmd[:cmd.index("--")]
    assert "--unshare-net" in opts and not forwarder(cmd)
    assert cmd[cmd.index("--") + 1:] == jail_tie.started(["/bin/true"]) and tokens == {}
    # With hosts of its own: its gate is its way out, behind the forwarder.
    cmd, env, _ = brokered(_manifest(**NO_MODEL, network={"hosts": ["api.osv.dev"]}))
    assert forwarder(cmd) and env["HTTPS_PROXY"].endswith(":18080")


def test_the_way_out_of_an_entry_that_calls_no_model(tmp_path):
    none = _manifest(**NO_MODEL)
    with entry_run._way_out(none, "api_key", False, tmp_path, None, "", None) as path:
        assert path is None
    hosts = _manifest(**NO_MODEL, network={"hosts": ["api.osv.dev"]})
    with entry_run._way_out(hosts, "api_key", False, tmp_path, lambda e: None, "", None) as p:
        s, answer = _ask(Path(p), b"POST /chat/completions HTTP/1.0\r\n\r\n")
        s.close()
    assert answer.startswith(b"HTTP/1.1 403")
