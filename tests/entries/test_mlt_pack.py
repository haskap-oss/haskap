# tests/entries/test_mlt_pack.py
# Purpose: Checks the MLT entry ("Edit my footage on a timeline"): a pack giving its host MLT
#   7.42.0's melt (LGPL-2.1) at its release tag, with the FFmpeg its build made, all running on
#   MLT's official image pinned by digest through Haskap's container engine (nothing else
#   installed: no Shotcut bundle); and, where it is installed with Codex, the real jail against
#   a stand-in model following the brief: two clips of footage in the working copy, an MLT XML
#   project joining them with a dissolve and a Qt title, rendered by melt in a container of the
#   pinned image (its command checked by Haskap first, no network), and the MP4 and its still
#   in the outputs, offline.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py mlt
#   claude-code/<model> edit.

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry


def _entry() -> registry.Entry:
    e = registry.get("mlt")
    assert e is not None, "mlt is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_of_the_pinned_release_and_image():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "11e84ecf42e1a7bc885953afa58ba35d228a76ad"
    assert m.upstream.tag == "v7.42.0"
    assert m.upstream.licence == "LGPL-2.1" and e.source_refusal() == ""
    assert packs.problems(e) == [] and list(m.pack.hosts) == ["claude-code", "codex", "opencode"]
    assert (m.shelf, m.group) == ("content", "video")
    # Nothing installs but its image: the MLT project's own, by digest.
    assert m.install.method == "none" and m.sandbox.needs == ("container-engine",)
    img, = m.sandbox.engine_images
    assert (img.ref, img.tag) == ("docker.io/mltframework/melt", "v7.42.0")
    assert img.digest == ("sha256:37c16601f0870721d778fb3e0e24a507577fb15879097610bd8345ed7a"
                          "5dd55d")
    tools = packs.container_tools(e)
    assert set(tools) == {"melt", "ffmpeg", "ffprobe"}
    assert all(t["image"] == img.ref for t in tools.values())
    # melt as the image's own entrypoint runs it (catalog_upstream/mlt/Dockerfile).
    assert tools["melt"]["argv"] == ["/usr/bin/dumb-init", "--", "/usr/bin/xvfb-run", "-a",
                                     "/usr/local/bin/melt"]
    assert 'ENTRYPOINT ["/usr/bin/dumb-init", "--", "/usr/bin/xvfb-run", "-a", ' \
           '"/usr/local/bin/melt"]' in (e.source_dir / "Dockerfile").read_text(encoding="utf-8")
    # On a machine too: its engine runs there (harness.entries.remote).
    assert m.compute.machine and m.exceptions == ()


def test_its_brief_says_how_to_edit_in_its_container():
    e = _entry()
    text = packs.brief(e, Path("/out"))
    assert "no network" in text and "never change" in text and "movit" in text
    assert "melt -query filter=<name>" in text and "/out/edit.mp4" in text
    assert "/out/still.png" in text and f"{e.source_dir}/src/modules" in text


def _ready() -> bool:
    from harness.runtime import container, memory_limit, toolchains
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("mlt")
    img = e.manifest.sandbox.engine_images[0]
    return (install.installed(e) is not None and toolchains.codex() is not None
            and _bwrap_works() and not container.problem() and not memory_limit.problem()
            and container.installed(container.pin_of(img)) is not None)


PROJECT = """<?xml version="1.0" encoding="utf-8"?>
<mlt LC_NUMERIC="C" version="7.42.0">
  <profile width="640" height="360" progressive="1" sample_aspect_num="1"
    sample_aspect_den="1" display_aspect_num="16" display_aspect_den="9" frame_rate_num="25"
    frame_rate_den="1" colorspace="709"/>
  <producer id="a"><property name="resource">a.mp4</property></producer>
  <producer id="b"><property name="resource">b.mp4</property></producer>
  <producer id="title" in="0" out="24">
    <property name="mlt_service">qtext</property>
    <property name="text">Haskap</property>
    <property name="fgcolour">#ffffffff</property>
    <property name="bgcolour">#00000000</property>
    <property name="size">64</property>
  </producer>
  <playlist id="v1"><entry producer="a" in="0" out="49"/></playlist>
  <playlist id="v2"><blank length="40"/><entry producer="b" in="0" out="49"/></playlist>
  <playlist id="v3"><entry producer="title" in="0" out="24"/></playlist>
  <tractor id="main">
    <multitrack><track producer="v1"/><track producer="v2"/><track producer="v3"/></multitrack>
    <transition in="40" out="49"><property name="mlt_service">luma</property>
      <property name="a_track">0</property><property name="b_track">1</property></transition>
    <transition><property name="mlt_service">qtblend</property>
      <property name="a_track">0</property><property name="b_track">2</property></transition>
  </tractor>
</mlt>
"""


@pytest.mark.skipif(not _ready(), reason="MLT's image, Codex, bubblewrap or a memory limit "
                                         "is missing")
# Here, and on a machine (this computer through harness.entries.remote's LocalTransport): there
# its engine is the machine's own, its image found in the pack's own store there (seeded with
# this computer's copy: a pull through the pull gate home is tests/entries/test_remote_entry's),
# its containers given the machine's copies of the run's places.
@pytest.mark.parametrize("where", ["here", "machine"])
def test_codex_edits_footage_in_its_container_as_the_brief_says(tmp_path, where, monkeypatch):
    from harness.entries import kinds as artifacts
    from harness.entries import remote
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "out"
    clip = ("ffmpeg -loglevel error -y -f lavfi -i {src}=size=640x360:rate=25:duration=2 -f "
            "lavfi -i sine=frequency={hz}:duration=2 -c:v libx264 -pix_fmt yuv420p -c:a aac "
            "-shortest {name}\n")
    cmd = ("set -e\n" + clip.format(src="testsrc", hz=440, name="a.mp4")
           + clip.format(src="smptebars", hz=660, name="b.mp4")
           + "ffprobe -hide_banner a.mp4\n"
           + f"cat > edit.mlt <<'HASKAP_EOF'\n{PROJECT}HASKAP_EOF\n"
           + f"melt -quiet edit.mlt -consumer avformat:{out}/edit.mp4 vcodec=libx264 "
           "acodec=aac\n"
           + f"ffmpeg -loglevel error -y -ss 0.5 -i {out}/edit.mp4 -frames:v 1 "
           f"{out}/still.png\n"
           # Its container sees nothing of this computer outside the run's own places.
           + f"ffprobe {_entry().source_dir}/demo/watermark1.png || touch {out}/hidden.txt\n"
           + "echo ok")
    steps = [call("exec_command", {"cmd": cmd}), text("Done: two clips with a dissolve.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Join the two clips with a dissolve and a title.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    rroot = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp"))
    on = {}
    if where == "machine":
        from harness.entries import remote_agent
        from harness.runtime import container

        if not remote_agent._scope_works()[0]:
            pytest.skip("no systemd user scope can be made here")
        img = _entry().manifest.sandbox.engine_images[0]
        store = rroot / "container-images" / "mlt"
        store.mkdir(parents=True)
        (store / img.digest.removeprefix("sha256:")).symlink_to(
            container.image_dir(container.pin_of(img)))
        monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
        on = {"machine": "m1"}
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path],
                      machines=lambda _mid: remote.LocalTransport(),
                      remote_root=str(rroot)).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "mlt", "edit", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, **on)
        # On a machine its installation was shipped there and its run's folder is gone.
        ran_there = (rroot / "trees").is_dir() and not any((rroot / "runs").iterdir())
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
        shutil.rmtree(rroot, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail[-4000:]
    assert ran_there == (where == "machine")
    assert artifacts.check_file("video", out / "edit.mp4") == ""
    assert artifacts.check_file("image", out / "still.png") == ""
    assert (out / "edit.mp4").stat().st_size > 5_000
    assert (out / "hidden.txt").is_file()
    assert any(c.startswith("/usr/bin/dumb-init -- /usr/bin/xvfb-run -a /usr/local/bin/melt "
                            "-quiet edit.mlt") for c in Checker.asked)
    assert not any((tmp_path / "container-engine" / "mlt").glob("c-*"))
    assert _entry().source_refusal() == ""


# ------------------------------------------------------------------ Linux arm64

SNAPSHOT = "https://snapshot.debian.org/archive/debian/20261122T203011Z/"
LOCK = Path(__file__).resolve().parents[2] / "adapters" / "mlt_adapter" / "debian-arm64.json"


# On Linux arm64, where MLT publishes no image, its image is the one Haskap assembles from its
# lock: Debian's pinned multi-arch base (its index by digest) and Debian's own arm64 build of
# this release with what it needs, each package from snapshot.debian.org at one snapshot, its
# sha256 and size those of the package index InRelease signs; the tools run on it unchanged
# (melt, ffmpeg and ffprobe linked where MLT's image has them). Linux x86-64 keeps MLT's own.
def test_on_linux_arm64_its_image_is_assembled_from_debians_build_at_one_snapshot():
    import json

    from harness.runtime import deb_image

    m = _entry().manifest
    img, = m.sandbox.engine_images
    assert set(m.compute.platforms) == {"linux-x64", "linux-arm64"}
    assert dict(img.assembled) == {"linux-arm64": "adapters/mlt_adapter/debian-arm64.json"}
    assert deb_image.lock_for(img, "linux-arm64") == LOCK
    assert deb_image.lock_for(img, "linux-x64") is None
    lock = deb_image.load_lock(LOCK)
    assert lock["platform"] == "linux-arm64" and lock["snapshot"] == "20261122T203011Z"
    assert lock["base"] == {"ref": "docker.io/library/debian", "tag": "sid-20261123-slim",
                            "digest": "sha256:221cb1673dc474811ff69c5d40750ad1c7043b45df5530"
                                      "72709a58328b6a156e"}
    assert lock["index"] == {
        "main/binary-arm64/Packages.xz":
            "19ed29f177bb5150c6edd4ffb2c4e19191552313d654715e5b978e9669b52ef2",
        "main/binary-all/Packages.xz":
            "4f20ef994921c115cbeac6db09bf04882b507a1b9fa60b963cca4ab1831a879c"}
    assert lock["inrelease"]["signed"].startswith("gpgv against debian-archive-keyring")
    debs = {d["package"]: d for d in lock["debs"]}
    assert len(debs) == len(lock["debs"]) == 427
    assert all(d["url"].startswith(SNAPSHOT + "pool/") for d in debs.values())
    for name in ("melt", "libmlt7", "libmlt++7", "libmlt-data"):
        assert debs[name]["version"] == "7.42.0-1", name
    assert {"ffmpeg", "dumb-init", "xvfb", "xauth", "frei0r-plugins", "swh-plugins",
            "fonts-liberation", "qt6-image-formats-plugins"} <= set(debs)
    assert set(lock["licences"]) == set(debs)
    links = lock["links"]
    for tool in ("melt", "ffmpeg", "ffprobe"):
        assert links[f"usr/local/bin/{tool}"] == f"/usr/bin/{tool}"
    # (update-alternatives' links from the packages' own postinst: BLAS for OpenCV.)
    assert links["usr/lib/aarch64-linux-gnu/libblas.so.3"] == \
        "/usr/lib/aarch64-linux-gnu/blas/libblas.so.3"
    tools = packs.container_tools(_entry())
    assert tools["melt"]["argv"][-1] == "/usr/local/bin/melt"
    assert json.loads(LOCK.read_text(encoding="utf-8"))["roots"][:2] == ["melt", "libmlt-data"]


# Returns: A Debian package (an ar archive) whose data archive holds ``files`` and ``links``.
def _deb(files: dict[str, bytes], links: dict[str, str] | None = None) -> bytes:
    import io
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo("./" + name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo("./" + name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    out = b"!<arch>\n"
    for name, body in (("debian-binary", b"2.0\n"), ("data.tar.xz", buf.getvalue())):
        out += f"{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(body):<10}`\n".encode() + body
        out += b"\n" if len(body) % 2 else b""
    return out


# The assembly itself, offline: the base image's root (already pulled as pinned), each package's
# data archive over it, then the lock's links; kept under the project image's digest with its
# lock named, and assembled again when the lock changes. A lock with a package from anywhere
# but its snapshot, or a link out of the root, is refused.
def test_an_image_is_assembled_from_its_base_and_packages_and_follows_its_lock(tmp_path,
                                                                                monkeypatch):
    import hashlib
    import json

    from harness.runtime import container, deb_image

    monkeypatch.setattr(container, "IMAGES_ROOT", tmp_path / "images")
    base = container.Pin(ref="docker.io/library/debian", digest="sha256:" + "b" * 64)
    broot = container.image_dir(base) / "rootfs"
    (broot / "usr" / "bin").mkdir(parents=True)
    (broot / "usr" / "bin" / "sh").write_text("base sh", encoding="utf-8")
    (broot / "bin").symlink_to("usr/bin")
    (container.image_dir(base) / container.MARKER).write_text(json.dumps({
        "ref": base.ref, "digest": base.digest, "config": {"config": {"Env": ["PATH=/usr/bin"]}}}), encoding="utf-8")
    cache = tmp_path / "cache"
    cache.mkdir()
    debs = []
    for name, data in (("melt", _deb({"usr/bin/melt": b"melt", "bin/melt-old": b"old"})),
                       ("libx", _deb({"usr/lib/aarch64-linux-gnu/x/libx.so.1": b"x"},
                                     {"usr/lib/libx-link": "aarch64-linux-gnu/x/libx.so.1"}))):
        sha = hashlib.sha256(data).hexdigest()
        (cache / f"{sha}.deb").write_bytes(data)
        debs.append({"package": name, "version": "1", "url": f"{SNAPSHOT}pool/main/{name}.deb",
                     "sha256": sha, "size": len(data)})
    lock = {"platform": "linux-arm64", "snapshot": "20261122T203011Z",
            "base": {"ref": base.ref, "digest": base.digest}, "debs": debs,
            "links": {"usr/local/bin/melt": "/usr/bin/melt",
                      "usr/lib/aarch64-linux-gnu/libx.so.1":
                          "/usr/lib/aarch64-linux-gnu/x/libx.so.1"}}
    path = tmp_path / "adapters" / "lock.json"
    path.parent.mkdir()
    path.write_text(json.dumps(lock), encoding="utf-8")
    pin = container.Pin(ref="docker.io/mltframework/melt", digest="sha256:" + "c" * 64)
    said = deb_image.assemble(pin, path, cache=cache)
    assert "2 Debian packages of snapshot 20261122T203011Z" in said
    rootfs, cfg = container.installed(pin)
    assert (rootfs / "usr" / "bin" / "sh").read_text(encoding="utf-8") == "base sh"
    assert (rootfs / "usr" / "bin" / "melt").read_bytes() == b"melt"
    # (A package's /bin is the base's /usr/bin, as in Debian's merged /usr.)
    assert (rootfs / "usr" / "bin" / "melt-old").read_bytes() == b"old"
    assert (rootfs / "bin").is_symlink()
    assert (rootfs / "usr" / "lib" / "libx-link").is_symlink()
    assert str((rootfs / "usr" / "local" / "bin" / "melt").readlink()) == "/usr/bin/melt"
    assert container.image_env(cfg) == {"PATH": "/usr/bin"}
    assert "already assembled" in deb_image.assemble(pin, path, cache=cache)
    # The base image is kept as it was.
    assert not (broot / "usr" / "bin" / "melt").exists()
    # A changed lock: the image is no longer the one installed, and is assembled again.
    lock["links"]["usr/local/bin/ffmpeg"] = "/usr/bin/ffmpeg"
    path.write_text(json.dumps(lock), encoding="utf-8")
    assert container.installed(pin) is None
    deb_image.assemble(pin, path, cache=cache)
    assert (container.installed(pin)[0] / "usr" / "local" / "bin" / "ffmpeg").is_symlink()
    for bad in ({"debs": [{**debs[0], "url": "https://example.invalid/melt.deb"}]},
                {"debs": [{**debs[0], "url": SNAPSHOT.replace("20261122", "20260101")
                           + "pool/m.deb"}]},
                {"links": {"../escape": "/x"}}, {"links": {"/abs": "/x"}},
                {"base": {"ref": base.ref, "digest": "latest"}}):
        path.write_text(json.dumps({**lock, **bad}), encoding="utf-8")
        with pytest.raises(deb_image.LockError):
            deb_image.load_lock(path)


# On Linux x86-64 an image is pulled as pinned, as before: its lock is for arm64 only.
def test_on_linux_x64_its_own_image_is_pulled_as_before(monkeypatch):
    from harness.runtime import container, deb_image

    img, = _entry().manifest.sandbox.engine_images
    calls = []
    monkeypatch.setattr(deb_image, "this_platform", lambda: "linux-x64")
    monkeypatch.setattr(container, "pull", lambda pin, **k: calls.append(pin) or "pulled")
    monkeypatch.setattr(deb_image, "assemble", lambda *a, **k: pytest.fail("assembled"))
    assert deb_image.pull_for(img) == "pulled" and calls == [container.pin_of(img)]
    monkeypatch.setattr(deb_image, "this_platform", lambda: "linux-arm64")
    monkeypatch.setattr(deb_image, "assemble", lambda pin, lock, **k: f"assembled {lock.name}")
    assert deb_image.pull_for(img) == "assembled debian-arm64.json"


# Its arm64 image assembled by Haskap's own code from the real lock (every package downloaded
# and checked, or read from HASKAP_DEB_CACHE by sha256), then MLT's melt run in it as its tool
# runs it (dumb-init, xvfb-run) under aarch64 emulation (HASKAP_QEMU_AARCH64, a static
# qemu-aarch64, registered in a binfmt_misc of a user namespace of its own): two clips made by
# its FFmpeg, joined with a dissolve and a Qt title, rendered to an MP4 of the edit's length.
# Skipped without the emulator, a kernel that gives a namespace its own binfmt_misc (Linux 6.7),
# or snapshot.debian.org and Docker Hub for its downloads (HASKAP_NETWORK_ALLOW).
@pytest.mark.skipif(not (__import__("os").environ.get("HASKAP_QEMU_AARCH64")
                         and {"snapshot.debian.org", "registry-1.docker.io"} <= set(
                             __import__("os").environ.get("HASKAP_NETWORK_ALLOW", "").split(
                                 ","))),
                    reason="no arm64 emulator (HASKAP_QEMU_AARCH64), or not its download hosts "
                           "(HASKAP_NETWORK_ALLOW)")
def test_its_arm64_image_renders_an_edit_under_emulation(tmp_path, monkeypatch):
    import json
    import os
    import subprocess

    from harness.runtime import container, deb_image

    monkeypatch.setattr(container, "IMAGES_ROOT", tmp_path / "images")
    img, = _entry().manifest.sandbox.engine_images
    cache = Path(os.environ.get("HASKAP_DEB_CACHE") or tmp_path / "debs")
    deb_image.assemble(container.pin_of(img), LOCK, cache=cache)
    rootfs, _cfg = container.installed(container.pin_of(img))
    (rootfs / "mnt" / "edit.mlt").write_text(PROJECT, encoding="utf-8")
    # The emulator registered for aarch64 programs in a binfmt_misc of the namespace's own, then
    # each line run in the image's root, as its container would (a fresh /tmp, its own /proc).
    jail = r'''
set -e
mount -t binfmt_misc binfmt_misc /proc/sys/fs/binfmt_misc
printf "%s" ":qemu-aarch64:M::\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\xb7\x00:\xff\xff\xff\xff\xff\xff\xff\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff:$1:FPC" > /proc/sys/fs/binfmt_misc/register
mount -t proc proc "$2/proc"; mount --rbind /dev "$2/dev"; mount -t tmpfs tmpfs "$2/tmp"
exec chroot "$2" /usr/bin/env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp QT_QPA_PLATFORM=xcb /bin/sh -c "cd /mnt && $3"
'''
    clip = ("/usr/local/bin/ffmpeg -loglevel error -y -f lavfi -i {v} -f "
            "lavfi -i sine -t 2 -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest {o}")

    def run(line: str) -> subprocess.CompletedProcess:
        return subprocess.run(["unshare", "-Urm", "--fork", "--pid", "sh", "-c", jail, "sh",
                               os.environ["HASKAP_QEMU_AARCH64"], str(rootfs), line],
                              capture_output=True, text=True, timeout=1800, check=False)

    for line in (clip.format(v="testsrc=size=640x360:rate=25", o="a.mp4"),
                 clip.format(v="color=c=blue:size=640x360:rate=25", o="b.mp4"),
                 " ".join(tools_argv()) + " -silent edit.mlt -consumer avformat:edit.mp4 "
                 "vcodec=libx264 acodec=aac"):
        done = run(line)
        assert done.returncode == 0, (line, done.stdout[-2000:], done.stderr[-3000:])
    probe = json.loads(run("/usr/local/bin/ffprobe -v error -show_entries format=duration:"
                           "stream=codec_name -of json edit.mp4").stdout)
    assert [s["codec_name"] for s in probe["streams"]] == ["h264", "aac"]
    # (The second clip starts at frame 40 and lasts 50 frames: 90 frames at 25 a second.)
    assert abs(float(probe["format"]["duration"]) - 3.6) < 0.1, probe


# Returns: melt's tool command, as the pack's container tool runs it.
def tools_argv() -> list[str]:
    return list(packs.container_tools(_entry())["melt"]["argv"])
