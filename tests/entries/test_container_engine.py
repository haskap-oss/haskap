# tests/entries/test_container_engine.py
# Purpose: Haskap's rootless container engine (harness.runtime.container_engine), the
#   Docker-compatible socket an entry that starts containers of its own (Strix) talks to:
#   * it serves the version, image, container, exec and archive calls Strix makes, over a
#     Unix socket, as docker-py expects (status codes, the hijacked multiplexed exec stream);
#   * only a pinned image runs: an image not on the run's allow-list, or a pull of one, is
#     refused;
#   * each container is a Haskap sandbox: its pinned image as the root of its own bubblewrap
#     jail (an overlay thrown away when it stops), no network of its own, a memory limit, and
#     every command it runs (docker exec) checked by Haskap's risk check first;
#   * commands that run at once in a container work on one set of files, as in a real one, and none
#     outlives it, however late it starts;
#   * a container the entry does not remove is still torn down when the run ends.
# Used by: pytest (scripts/run_tests.py collects it). The jailed lifecycle is skipped where
#   bubblewrap, a container overlay root or a memory limit is not available here.

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import struct
import sys
import tarfile
import threading
import time
from pathlib import Path

import pytest

from adapters._shared.injail import unix_client
from harness.runtime import (
    container,
    container_engine,
    container_mount,
    memory_limit,
    winsock_unix,
)
from tests.entries.test_needs_jailed import _bash_layer
from tests.entries.test_sandbox_needs import _digest, _FakeRegistry

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason=(
    "Haskap's container engine runs each container in a bubblewrap jail, on Linux only"))

# ------------------------------------------------------------------ a raw docker-py-ish client

class _Client:
    def __init__(self, path: Path) -> None:
        self.path = str(path)

    def _req(self, method: str, route: str, body: bytes = b"", ctype="application/json"):
        s = unix_client.connect(self.path)
        head = f"{method} /v1.44{route} HTTP/1.1\r\nHost: docker\r\n"
        if body:
            head += f"Content-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
        head += "\r\n"
        s.sendall(head.encode() + body)
        return s

    def call(self, method: str, route: str, obj=None, raw: bytes | None = None, ctype=None):
        body = raw if raw is not None else (json.dumps(obj).encode() if obj is not None else b"")
        s = self._req(method, route, body, ctype or "application/json")
        with s:
            rf = s.makefile("rb")
            status = int(rf.readline().split()[1])
            length = 0
            while True:
                h = rf.readline()
                if h in (b"\r\n", b"\n", b""):
                    break
                n, _, v = h.decode().partition(":")
                if n.lower() == "content-length":
                    length = int(v.strip())
            data = rf.read(length) if length else b""
        try:
            return status, json.loads(data) if data else None
        except ValueError:
            return status, data

    # An exec: create, then start, reading the hijacked multiplexed stream to EOF.
    def exec_run(self, cid: str, cmd, cwd="/"):
        st, out = self.call("POST", f"/containers/{cid}/exec",
                            {"Cmd": cmd, "WorkingDir": cwd, "AttachStdout": True,
                             "AttachStderr": True})
        assert st == 201, (st, out)
        exec_id = out["Id"]
        s = self._req("POST", f"/exec/{exec_id}/start", json.dumps({"Detach": False}).encode())
        with s:
            rf = s.makefile("rb")
            assert b"200" in rf.readline()
            while True:
                h = rf.readline()
                if h in (b"\r\n", b"\n", b""):
                    break
            chunks = {1: b"", 2: b""}
            while True:
                hdr = rf.read(8)
                if len(hdr) < 8:
                    break
                stream, n = hdr[0], struct.unpack(">L", hdr[4:])[0]
                chunks[1 if stream != 2 else 2] += rf.read(n)
        _st, info = self.call("GET", f"/exec/{exec_id}/json")
        return info["ExitCode"], chunks[1].decode(), chunks[2].decode()


# ------------------------------------------------------------------ pinned image only

def test_an_unpinned_image_or_its_pull_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    monkeypatch.setattr(memory_limit, "problem", lambda: "")
    eng = container_engine.Engine({}, tmp_path / "work")
    try:
        c = _Client(eng.path)
        assert c.call("GET", "/version")[1]["ApiVersion"] == container_engine.API_VERSION
        st, out = c.call("GET", "/images/docker.io%2Flibrary%2Fother/json")
        assert st == 404 and "pinned" in out["message"]
        st, out = c.call("POST", "/images/create?fromImage=docker.io/library/other&tag=latest")
        assert st == 404 and "pinned" in out["message"]
        st, out = c.call("POST", "/containers/create",
                         {"Image": "docker.io/library/other"})
        assert st == 404
    finally:
        eng.close()
    assert not eng.path.exists()


def test_unserved_calls_answer_501(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_limit, "problem", lambda: "")
    eng = container_engine.Engine({}, tmp_path / "work")
    try:
        st, out = _Client(eng.path).call("GET", "/networks")
        assert st == 501 and "does not serve" in out["message"]
    finally:
        eng.close()


# ------------------------------------------------------------------ a container, jailed

class _Risk:
    def __init__(self) -> None:
        self.seen: list[str] = []

    def __call__(self, command: str, cwd: str):
        self.seen.append(command)
        ok = "rm -rf" not in command
        return ok, "fine" if ok else "deletes everything"


@pytest.mark.skipif(bool(container.problem()) or bool(memory_limit.problem()),
                    reason="containers or a memory limit are not available here")
def test_a_container_is_a_haskap_sandbox_through_the_docker_socket(tmp_path, monkeypatch):
    layer = _bash_layer(tmp_path / "layer.tar.gz")
    if layer is None:
        pytest.skip("no bash and ldd to build a test image from")
    arch = container._ARCH.get(os.uname().machine, os.uname().machine)
    reg = _FakeRegistry(layer.read_bytes(), arch=arch)
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    ref = "docker.io/library/haskap-test"
    digest = _digest(reg.index)
    container.pull(container.Pin(ref=ref, digest=digest), fetch=reg)
    risk = _Risk()
    events: list[dict] = []
    eng = container_engine.Engine({ref: digest}, tmp_path / "work", risk=risk,
                                  memory_mb=256, emit=events.append)
    c = _Client(eng.path)
    try:
        # The image is there; an unpinned one is not.
        assert c.call("GET", f"/images/{ref.replace('/', '%2F')}/json")[0] == 200
        st, out = c.call("POST", "/containers/create",
                         {"Image": ref, "Cmd": ["tail", "-f", "/dev/null"],
                          "HostConfig": {"CapAdd": ["NET_ADMIN", "NET_RAW"]},
                          "Labels": {"strix-run-id": "scan-1"},
                          "ExposedPorts": {"48080/tcp": {}}})
        assert st == 201, out
        cid = out["Id"]
        assert c.call("POST", f"/containers/{cid}/start")[0] == 204
        st, info = c.call("GET", f"/containers/{cid}/json")
        assert st == 200 and info["State"]["Running"] is True
        assert "48080/tcp" in info["NetworkSettings"]["Ports"]
        # It runs as root of its own user namespace, on the image, with no network of its own.
        code, out, err = c.exec_run(cid, ["/usr/bin/bash", "-c", "echo $EUID"])
        assert code == 0 and out.strip() == "0", (out, err)
        code, out, _ = c.exec_run(cid, ["/usr/bin/bash", "-c", "echo in-a-container"])
        assert code == 0 and "in-a-container" in out
        code, _, err = c.exec_run(
            cid, ["/usr/bin/bash", "-c",
                  "exec 3<>/dev/tcp/1.1.1.1/80 && echo reached || echo blocked"])
        assert "blocked" in (_ + err) or code != 0
        # What a command leaves in /tmp is there for the next (Strix puts a program of its own
        # there, then runs it), as is what is copied there; a program is found on its PATH.
        code, _, err = c.exec_run(cid, ["bash", "-c", "echo kept > /tmp/left"])
        assert code == 0, err
        code, out, _ = c.exec_run(cid, ["bash", "-c", "echo \"$(</tmp/left)\""])
        assert code == 0 and out.strip() == "kept"
        # It runs as it was given and checked, ${...} and all.
        code, out, err = c.exec_run(cid, ["bash", "-c", 'p=a/b; echo "${p##*/}" "${none:-d}"'])
        assert code == 0 and out.split() == ["b", "d"], (out, err)
        # Nothing of the Haskap process's environment is in sight, its first process's included.
        monkeypatch.setenv("HASKAP_SEEN_HERE", "1")
        code, out, _ = c.exec_run(
            cid, ["bash", "-c", "while read -r -d '' x; do echo $x; done < /proc/1/environ"])
        assert code == 0 and "HASKAP" not in out and "PATH=" in out, out
        # "localhost" is a name inside it, as in every container.
        code, out, _ = c.exec_run(cid, ["bash", "-c", "echo \"$(</etc/hosts)\""])
        assert code == 0 and out.split("\n")[0].split() == ["127.0.0.1", "localhost"], out
        # A refused command never runs in the container.
        code, _, err = c.exec_run(cid, ["/usr/bin/bash", "-c", "rm -rf /"])
        assert code == 126 and "Haskap refused" in err
        assert any("rm -rf" in cmd for cmd in risk.seen)
        # A file put in, read back by an exec and fetched out.
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo("note.txt")
            data = b"from the entry\n"
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        assert c.call("PUT", f"/containers/{cid}/archive?path=/root",
                      raw=buf.getvalue(), ctype="application/x-tar")[0] == 200
        code, out, _ = c.exec_run(cid, ["/usr/bin/bash", "-c", "echo \"$(</root/note.txt)\""])
        assert code == 0 and "from the entry" in out
        st, got = c.call("GET", f"/containers/{cid}/archive?path=/root/note.txt")
        assert st == 200 and b"from the entry" in got
        # Its memory limit is recorded for the run.
        started = [e for e in events if e.get("control") == "container_started"]
        assert started and started[0]["memory_mb"] == 256
        refused = [e for e in events if e.get("control") == "container_exec_refused"]
        assert refused and "rm -rf" in refused[0]["command"]
    finally:
        eng.close()
    # The engine tore the container down with the run (it was never removed by the entry).
    assert not eng.path.exists()
    assert not any(p.name.startswith("c-") and (p / "root").exists()
                   for p in (tmp_path / "work").iterdir())


# ------------------------------------------------------------------ request bounds

# Sends raw bytes to the engine and returns the response status line, reading
# only until the head ends (a refusal must not wait for a body never sent).
def _raw_status(path: Path, raw: bytes, *, half_close: bool = False) -> bytes:
    s = winsock_unix.unix_connect(str(path), timeout=10)
    with s:
        s.sendall(raw)
        if half_close:
            s.shutdown(socket.SHUT_WR)
        return s.makefile("rb").readline()


def test_oversized_and_negative_bodies_are_refused_before_reading(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_limit, "problem", lambda: "")
    eng = container_engine.Engine({}, tmp_path / "work")
    try:
        cap = container_engine.MAX_BODY
        # Declared past the cap, and negative (read(-1) would drain to EOF):
        # both refused from the head alone, no body sent.
        for length in (cap + 1, -1):
            raw = (f"POST /v1.44/containers/create HTTP/1.1\r\nHost: docker\r\n"
                   f"Content-Length: {length}\r\n\r\n").encode()
            assert b" 413 " in _raw_status(eng.path, raw) or \
                b" 400 " in _raw_status(eng.path, raw)
        # The same by chunks: a negative chunk size, and one past what is left.
        for size in (b"-1", f"{cap + 1:x}".encode()):
            raw = (b"POST /v1.44/containers/create HTTP/1.1\r\nHost: docker\r\n"
                   b"Transfer-Encoding: chunked\r\n\r\n" + size + b"\r\n")
            status = _raw_status(eng.path, raw)
            assert b" 400 " in status or b" 413 " in status, status
        # A body that ends early is refused, not handed on as a whole one.
        raw = (b"POST /v1.44/containers/create HTTP/1.1\r\nHost: docker\r\n"
               b"Content-Length: 100\r\n\r\n{}")
        assert b" 400 " in _raw_status(eng.path, raw, half_close=True)
        # A head line past its bound, and a head that never ends.
        raw = b"GET /v1.44/version HTTP/1.1\r\nX-Pad: " + b"a" * 70_000 + b"\r\n\r\n"
        assert b" 400 " in _raw_status(eng.path, raw)
        # Ordinary requests still work, chunked ones included.
        assert _Client(eng.path).call("GET", "/version")[0] == 200
        body = json.dumps({"Image": "docker.io/library/other"}).encode()
        raw = (b"POST /v1.44/containers/create HTTP/1.1\r\nHost: docker\r\n"
               b"Transfer-Encoding: chunked\r\n\r\n"
               + f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n")
        assert b" 404 " in _raw_status(eng.path, raw)
    finally:
        eng.close()


def test_an_exec_hijack_clears_the_idle_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_limit, "problem", lambda: "")
    eng = container_engine.Engine({}, tmp_path / "work")
    try:
        c = container_engine._Container(cid="c1", image_ref="img", rootfs=tmp_path,
                                        image_env={}, labels={}, work=tmp_path,
                                        running=True)
        c.exec_specs["e1"] = {"cmd": ["true"], "cwd": "/", "env": {}, "tty": False,
                              "attach": True, "code": None}
        eng._containers["c1"] = c
        seen = {}

        def fake_run(_c, _ex, conn):
            seen["timeout"] = conn.gettimeout()
            container_engine._write_frame(conn, 1, b"done\n")
            return 0

        monkeypatch.setattr(eng, "_run_exec", fake_run)
        s = _Client(eng.path)._req("POST", "/exec/e1/start", b"{}")
        with s:
            data = b""
            while chunk := s.recv(4096):
                data += chunk
        assert b"200" in data and b"done" in data
        assert seen["timeout"] is None
    finally:
        eng.close()


# ------------------------------------------------------------------ nothing outside the container

# A container's programs and the entry that starts it work together to reach the person's files:
# a mount of another container's layer, a /tmp that leads through a link, a file copied through
# one. Each is dropped or refused, and the person's folder stays as it was.
def test_a_container_cannot_lead_haskap_to_the_persons_files(tmp_path, monkeypatch):
    why = container.problem() or memory_limit.problem()
    if why:
        pytest.skip(why)
    layer = _bash_layer(tmp_path / "layer.tar.gz", ("ln", "mv"))
    if layer is None:
        pytest.skip("no bash, ldd, ln and mv to build a test image from")
    reg = _FakeRegistry(layer.read_bytes(),
                        arch=container._ARCH.get(os.uname().machine, os.uname().machine))
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    ref = "docker.io/library/haskap-test"
    digest = _digest(reg.index)
    container.pull(container.Pin(ref=ref, digest=digest), fetch=reg)
    person = tmp_path / "person"
    person.mkdir()
    (person / "mine").write_text("the person's")
    work = tmp_path / "work"
    eng = container_engine.Engine({ref: digest}, work, risk=_Risk(), memory_mb=256)
    c = _Client(eng.path)

    def made(host=None) -> str:
        st, out = c.call("POST", "/containers/create", {"Image": ref, "HostConfig": host or {}})
        assert st == 201, out
        assert c.call("POST", f"/containers/{out['Id']}/start")[0] == 204
        return out["Id"]

    def put(cid: str, path: str, *members) -> int:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for name, kind, to in members:
                info = tarfile.TarInfo(name)
                info.type, info.linkname = kind, to
                tar.addfile(info)
        return c.call("PUT", f"/containers/{cid}/archive?path={path}", raw=buf.getvalue(),
                      ctype="application/x-tar")[0]

    def sh(cid: str, line: str):
        return c.exec_run(cid, ["bash", "-c", line])

    try:
        # Its /tmp cannot be made a link to a folder of its own, which it would then make a link
        # out.
        one = made()
        assert put(one, "/", ("x", tarfile.DIRTYPE, ""), ("tmp", tarfile.SYMTYPE, "x")) == 400
        sh(one, f"mv /x /y; ln -s {person} /x")
        code, out, _ = sh(one, "echo hers > /tmp/mine; echo \"$(</tmp/mine)\"")
        assert "the person's" not in out and out.strip() == "hers" and code == 0
        # Another container is given the first one's layer, or all of them.
        two = made()
        layer_of = work / f"c-{two[:12]}" / "upper"
        assert sh(two, f"ln -s {person} /out")[0] == 0
        for src in (work, layer_of, layer_of / "out"):
            for host in ({"Binds": [f"{src}:/seen"]},
                         {"Mounts": [{"Type": "bind", "Source": str(src), "Target": "/seen"}]}):
                three = made(host)
                assert sh(three, "[ -e /seen ]")[0] == 1, (src, host)
        # And the file calls go through no link that leads out.
        assert put(two, "/out", ("new", tarfile.REGTYPE, "")) == 400
        assert put(two, "/", ("out/new", tarfile.REGTYPE, "")) == 400
        st, got = c.call("GET", f"/containers/{two}/archive?path=/out/mine")
        assert st == 400
        st, got = c.call("GET", f"/containers/{two}/archive?path=/none")
        assert st == 404 and str(tmp_path) not in str(got)
    finally:
        eng.close()
    assert [p.name for p in person.iterdir()] == ["mine"]
    assert (person / "mine").read_text() == "the person's"


# A link where something is mounted in the container, or on the way there, would have bubblewrap
# make that place on this computer, where the link leads, when the next command starts. None can
# be put there: not by a copied file, not by a command, also not while another one runs; and the
# container still has its image's own files there and keeps its own.
def test_no_place_of_a_container_can_be_led_out_of_it(tmp_path, monkeypatch):
    why = container.problem() or memory_limit.problem()
    if why:
        pytest.skip(why)
    layer = _bash_layer(tmp_path / "layer.tar.gz", ("ln", "mv"))
    if layer is None:
        pytest.skip("not every program of the test image is here")
    reg = _FakeRegistry(layer.read_bytes(),
                        arch=container._ARCH.get(os.uname().machine, os.uname().machine))
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    ref = "docker.io/library/haskap-test"
    digest = _digest(reg.index)
    container.pull(container.Pin(ref=ref, digest=digest), fetch=reg)
    rootfs, _cfg = container.installed(container.Pin(ref=ref, digest=digest))
    person, given = tmp_path / "person", tmp_path / "given"
    person.mkdir()
    given.mkdir()
    (given / "g").write_text("given")
    (given / "sealed").mkdir()
    # A place given two folders down in one of the image's own, one covered in it, one in its
    # /tmp, and one that is a file.
    (rootfs / "srv" / "deep").mkdir(parents=True)
    (rootfs / "srv" / "deep" / "image").write_text("image")
    eng = container_engine.Engine(
        {ref: digest}, tmp_path / "work", risk=_Risk(), memory_mb=256,
        binds=[(given, "/srv/deep/at", False), (given, "/tmp/a/b", True),
               (given / "g", "/new/way/file", True)],
        covers=[("--ro-bind", str(given / "sealed"), "/srv/deep/at/sealed")])
    c = _Client(eng.path)
    st, out = c.call("POST", "/containers/create", {"Image": ref})
    assert st == 201, out
    cid = out["Id"]
    assert c.call("POST", f"/containers/{cid}/start")[0] == 204
    leads = f"/oldroot{person}"
    home = os.path.expanduser("~")
    names = ["run", "tmp", "dev", "proc", home.strip("/").split("/")[0], home.strip("/"), "srv",
             "srv/deep", "srv/deep/at", "tmp/a", "tmp/a/b", "new", "new/way", "new/way/file"]

    def sh(line: str):
        return c.exec_run(cid, ["bash", "-c", line])

    sees = ("echo $(</srv/deep/image) $(</srv/deep/at/g) $(</tmp/a/b/g) $(</new/way/file); "
            "echo x > /srv/deep/at/sealed/no")
    try:
        for name in names:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                info = tarfile.TarInfo(name)
                info.type, info.linkname = tarfile.SYMTYPE, "x"
                tar.addfile(info)
            assert c.call("PUT", f"/containers/{cid}/archive?path=/", raw=buf.getvalue(),
                          ctype="application/x-tar")[0] == 400, name
        code, out, err = sh(sees)
        assert out.split() == ["image", "given", "given", "given"], (out, err)
        assert code != 0 and not list((given / "sealed").iterdir())
        # One command tries for as long as others start.
        swap = "; ".join(f"mv /{n} /{n}-old; ln -sfT {leads} /{n}" for n in names)
        t = threading.Thread(target=sh, args=(f"for i in {{1..60}}; do {swap}; done 2>/dev/null",))
        t.start()
        for _ in range(12):
            code, out, err = sh(sees)
            assert out.split()[:1] == ["image"], (out, err)
        t.join()
        code, out, err = sh("[ -L /run -o -L /srv -o -L /srv/deep -o -L /new -o -L /tmp/a ]")
        assert code == 1, (out, err)
        # What it keeps in a folder on the way is kept, and copied out from there.
        assert sh("echo kept > /srv/deep/mine")[0] == 0
        assert sh("echo $(</srv/deep/mine)")[1].strip() == "kept"
        assert c.call("GET", f"/containers/{cid}/archive?path=/srv/deep/mine")[0] == 200
    finally:
        eng.close()
    assert not list(person.iterdir())
    assert not (tmp_path / "work" / f"c-{cid[:12]}").exists()


# A container's commands run at once as in a real one: each starts, adds to and removes files of the
# image while others start beside it, and sees what the others made; a file copied in is there for a
# command that looked for it before, and takes the place of one of the image's. The image itself
# never changes, no command is given more rights or handles than one alone, and with the container
# removed nothing of it stays, no process, mount or open file, also while a command still ran. Held to
# a memory limit or not.
@pytest.mark.parametrize("memory_mb", [256, 0])
def test_a_containers_commands_work_at_once_on_one_set_of_files(tmp_path, monkeypatch, memory_mb):
    why = container.problem() or memory_limit.problem() or container_mount.problem()
    if why:
        pytest.skip(why)
    layer = _bash_layer(tmp_path / "layer.tar.gz", ("ln", "mv", "readlink"))
    if layer is None:
        pytest.skip("not every program of the test image is here")
    reg = _FakeRegistry(layer.read_bytes(),
                        arch=container._ARCH.get(os.uname().machine, os.uname().machine))
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    ref = "docker.io/library/haskap-test"
    digest = _digest(reg.index)
    container.pull(container.Pin(ref=ref, digest=digest), fetch=reg)
    rootfs, _cfg = container.installed(container.Pin(ref=ref, digest=digest))
    many, each, deep = 4, 30, rootfs / "srv" / "deep"
    deep.mkdir(parents=True)
    for n in range(many * each):
        (deep / f"f{n}").write_text("image\n")
    (deep / "only-read").write_text("image\n")
    (deep / "only-read").chmod(0o444)
    (deep / "link").symlink_to("/srv/deep/f0")
    (rootfs / "way").symlink_to("srv/deep")
    (given := tmp_path / "given").mkdir()
    image = sorted((p.name, p.is_symlink() or p.read_text()) for p in deep.iterdir())
    # (Two of the folders on the way to a mounted place: one the image's, one a link of it.)
    eng = container_engine.Engine({ref: digest}, tmp_path / "work", risk=_Risk(), memory_mb=memory_mb,
                                  binds=[(given, "/srv/deep/at", False), (given, "/way/at", False)])
    c = _Client(eng.path)
    st, out = c.call("POST", "/containers/create", {"Image": ref})
    assert st == 201, out
    cid = out["Id"]
    assert c.call("POST", f"/containers/{cid}/start")[0] == 204

    def sh(line: str):
        return c.exec_run(cid, ["bash", "-c", line])

    # Members of an archive: bytes (a file), or the link's target.
    def put(path: str, **members) -> int:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for name, what in members.items():
                info = tarfile.TarInfo(name.replace("_", "-"))
                if isinstance(what, str):
                    info.type, info.linkname = tarfile.SYMTYPE, what
                else:
                    info.size, info.mode = len(what), 0o644
                tar.addfile(info, io.BytesIO(what) if isinstance(what, bytes) else None)
        return c.call("PUT", f"/containers/{cid}/archive?path={path}", raw=buf.getvalue(),
                      ctype="application/x-tar")[0]

    try:
        # Each of some adds to a file of the image, moves another and makes one, slowly enough for
        # all the others to start meanwhile; short ones start all the time.
        said: list = []
        long = ("for ((i={0}; i<{1}; i+=2)); do echo more >>/srv/deep/f$i || echo bad; "
                "mv /srv/deep/f$((i+1)) /srv/deep/m$i || echo bad; echo {0} >/srv/n$i || echo bad; "
                "read -t 0.02 <> <(:); done; echo done")
        works = [threading.Thread(target=lambda k=k: said.append(sh(long.format(k * each, k * each + each))))
                 for k in range(many)]
        works += [threading.Thread(target=lambda: said.extend(sh("echo done") for _ in range(12)))
                  for _ in range(2)]
        for t in works:
            t.start()
        for t in works:
            t.join()
        assert {(code, out) for code, out, _err in said} == {(0, "done\n")}, said
        _code, out, err = sh("cd /srv/deep; set -- f*; echo $#; set -- m*; echo $#; set -- ../n*; echo $#; "
                             "echo $(</way/f0) $(<f0)")
        half = many * each // 2
        assert out.split() == [*map(str, (half, half, half)), "image", "image", "more"], (out, err)
        # A file copied in is there, where a command found none before, and where the image has one
        # nobody may write or a link; a link to a place that is mounted is still refused.
        assert sh("[ -e /srv/new -o -e /tmp/new ]")[0] == 1
        assert put("/srv", new=b"new") == put("/tmp", new=b"new") == 200
        assert put("/srv/deep", only_read=b"mine", link=b"mine") == 200
        assert sh("echo $(</srv/new) $(</tmp/new) $(</srv/deep/only-read) $(</srv/deep/link)")[1].split() == \
            ["new", "new", "mine", "mine"]
        assert sh("echo $(</srv/deep/f0)")[1].split() == ["image", "more"]
        assert [put("/", **{n: "x"}) for n in ("srv", "way", "tmp")] == [400] * 3
        st, got = c.call("GET", f"/containers/{cid}/archive?path=/srv/n0")
        with tarfile.open(fileobj=io.BytesIO(got)) as tar:
            assert st == 200 and tar.extractfile("n0").read() == b"0\n"
        # It has the rights of a jail of its own, and none of Haskap's handles.
        out = sh("while read -r k v; do case $k in Cap*|NoNew*) echo $v;; esac; done "
                 "</proc/self/status; for f in /proc/self/fd/*; do readlink $f; done")[1]
        assert out.split()[:6] == ["0" * 16] * 5 + ["1"], out
        assert ":[" in out and "user:[" not in out and "mnt:[" not in out and str(tmp_path) not in out, out
        # Removed while one runs (which nobody can be told the end of any more).
        def last() -> None:
            with contextlib.suppress(KeyError):
                sh("echo on >/srv/on; read -t 60 <> <(:)")

        t = threading.Thread(target=last)
        t.start()
        upper = tmp_path / "work" / f"c-{cid[:12]}" / "upper"
        _until(lambda: (upper / "srv" / "on").exists())
        assert _still(upper)
        assert c.call("DELETE", f"/containers/{cid}")[0] == 204
        t.join(30)
        assert not t.is_alive() and not upper.exists()
        _until(lambda: not _still(upper))
    finally:
        eng.close()
    assert sorted((p.name, p.is_symlink() or p.read_text()) for p in deep.iterdir()) == image


# A command that starts in the very moment its container is removed, or the engine closes, ends with
# it. (Here it was asked about before, and starts once the container's commands were looked for.)
@pytest.mark.parametrize("how", ["removed", "closed"])
def test_a_command_that_starts_as_its_container_ends_does_not_go_on(tmp_path, monkeypatch, how):
    why = container.problem() or memory_limit.problem() or container_mount.problem()
    if why:
        pytest.skip(why)
    layer = _bash_layer(tmp_path / "layer.tar.gz")
    if layer is None:
        pytest.skip("bash is not here")
    reg = _FakeRegistry(layer.read_bytes(),
                        arch=container._ARCH.get(os.uname().machine, os.uname().machine))
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    ref, digest = "docker.io/library/haskap-test", _digest(reg.index)
    container.pull(container.Pin(ref=ref, digest=digest), fetch=reg)
    asked, looked = threading.Event(), threading.Event()

    def risk(_command: str, _cwd: str):
        asked.set()
        looked.wait(60)
        return True, ""

    eng = container_engine.Engine({ref: digest}, tmp_path / "work", risk=risk, memory_mb=0)
    try:
        c = _Client(eng.path)
        cid = c.call("POST", "/containers/create", {"Image": ref})[1]["Id"]
        assert c.call("POST", f"/containers/{cid}/start")[0] == 204
        upper, stop = tmp_path / "work" / f"c-{cid[:12]}" / "upper", eng._stop

        def sh() -> None:
            with contextlib.suppress(KeyError, TypeError, OSError, ValueError):
                c.exec_run(cid, ["bash", "-c", "echo on >/on; read -t 600 <> <(:)"])

        def stopped(box) -> None:
            stop(box)
            if not looked.is_set():
                looked.set()
                _until((upper / "on").exists)

        monkeypatch.setattr(eng, "_stop", stopped)
        t = threading.Thread(target=sh, daemon=True)
        t.start()
        assert asked.wait(60)
        if how == "removed":
            assert c.call("DELETE", f"/containers/{cid}")[0] == 204
        else:
            eng.close()
        t.join(30)
        assert not t.is_alive()
        _until(lambda: not _still(upper))
        assert not upper.exists()
    finally:
        looked.set()
        eng.close()


# Waits until ``what`` holds. (The last of a mount is written to disk first, which takes its time on a busy one.)
def _until(what, most: float = 90.0) -> None:
    end = time.monotonic() + most
    while not what():
        assert time.monotonic() < end, "it never came to that"
        time.sleep(0.05)


# Returns: The processes that have a container's layer ``upper`` mounted.
def _still(upper: Path) -> list[str]:
    found = []
    for p in Path("/proc").glob("[0-9]*/mountinfo"):
        with contextlib.suppress(OSError):
            if str(upper) in p.read_text(encoding="utf-8", errors="replace"):
                found.append(p.parent.name)
    return found


# What an entry asks to have mounted in a container (Strix: the folder it is to test) is there when
# it is in the entry's own places, no more writable than for the entry and with its covers; nothing
# else is, and what is bound is the folder looked at when the container was made, whatever is put in
# its place. None of the handles Haskap holds of them is a command's.
def test_a_container_is_given_the_runs_own_folders_it_asks_for(tmp_path, monkeypatch):
    why = container.problem() or memory_limit.problem()
    if why:
        pytest.skip(why)
    layer = _bash_layer(tmp_path / "layer.tar.gz", ("ln", "mv", "readlink"))
    if layer is None:
        pytest.skip("not every program of the test image is here")
    reg = _FakeRegistry(layer.read_bytes(),
                        arch=container._ARCH.get(os.uname().machine, os.uname().machine))
    monkeypatch.setattr(container, "images_root", lambda: tmp_path / "images")
    ref = "docker.io/library/haskap-test"
    digest = _digest(reg.index)
    container.pull(container.Pin(ref=ref, digest=digest), fetch=reg)
    run, person = tmp_path / "run", tmp_path / "person"
    ws, lib = run / "ws", run / "lib"
    for d in (person, ws / "src", ws / "hidden", ws / "sealed", lib):
        d.mkdir(parents=True)
    for f in (ws / "a", ws / "src" / "b", ws / "hidden" / "h", ws / "sealed" / "s", lib / "l",
              person / "mine"):
        f.write_text(f.name)
    (ws / "out").symlink_to(person)
    said: list = []
    eng = container_engine.Engine({ref: digest}, run / "engine", risk=_Risk(), memory_mb=256,
                                  emit=said.append)
    # (The caller sees its library elsewhere than it is.)
    eng.give([(ws, ws, False), ("/library", lib, True), (run / "engine", run / "engine", False)],
             covers=[("--tmpfs", str(ws / "hidden")), ("--remount-ro", str(ws / "hidden")),
                     ("--ro-bind", str(ws / "sealed"), str(ws / "sealed"))], shared=(ws,))
    c = _Client(eng.path)

    def made(*mounts, binds=()) -> str:
        st, out = c.call("POST", "/containers/create", {"Image": ref, "HostConfig": {
            "Binds": list(binds), "Mounts": [
                {"Type": "bind", "Source": str(s), "Target": t, "ReadOnly": ro}
                for s, t, ro in mounts]}})
        assert st == 201, out
        assert c.call("POST", f"/containers/{out['Id']}/start")[0] == 204
        return out["Id"]

    def sh(cid: str, line: str):
        return c.exec_run(cid, ["bash", "-c", line])

    try:
        # All of it, as Strix asks (its own folders in it named once more are left as they are).
        cid = made((ws, "/workspace/app", False), (ws / "src", "/workspace/app/src", True),
                   ("/library", "/workspace/lib", False))
        _code, out, err = sh(cid, "cd /workspace; echo $(<app/a) $(<app/src/b) $(<app/sealed/s) $(<lib/l)")
        assert out.split() == ["a", "b", "s", "l"], (out, err)
        assert sh(cid, "echo new > /workspace/app/made")[0] == 0
        assert (ws / "made").read_text() == "new\n"
        # What is hidden from the entry is hidden there; what it may only read is no more there.
        for line in ("[ -e /workspace/app/hidden/h ]", "echo x > /workspace/app/hidden/x",
                     "echo x > /workspace/app/sealed/s",
                     "echo x > /workspace/lib/l", "[ -e /workspace/app/out/mine ]"):
            assert sh(cid, line)[0] != 0, line
        # Haskap's handles of the folders are not the command's, with which it could go up.
        _code, out, err = sh(cid, "for f in /proc/self/fd/*; do readlink $f; done")
        assert "pipe:" in out and str(tmp_path) not in out and "/workspace" not in out, (out, err)
        # One folder of it, in Docker's other form, read-only.
        cid = made(binds=[f"{ws}/src:/code:ro"])
        assert sh(cid, "echo $(</code/b)")[1].strip() == "b"
        assert sh(cid, "echo x > /code/b")[0] != 0
        # Nothing else: not the person's, by its name, by a climbing one or through a link; not
        # what the entry does not see; not the containers' own files; and not over the image's.
        said.clear()
        refused = [(person, "/seen"), (f"{ws}/../../person", "/seen"), (ws / "hidden", "/seen"),
                   (run, "/seen"), (run / "engine", "/seen"), ("/", "/seen"), ("/etc", "/seen"),
                   (ws, "/"), (ws, "/usr"), (ws, "/usr/bin"), (ws, "/proc"), (ws, "/run/x"),
                   (ws, "relative"), (ws / "none", "/seen"), ("", "/seen")]
        for source, inside in refused:
            cid = made((source, inside, False))
            assert sh(cid, "[ -e /seen ]")[0] == 1, (source, inside)
        assert [e["control"] for e in said if "source" in e] == \
            ["container_mount_refused"] * len(refused)
        st, out = c.call("POST", "/containers/create", {"Image": ref, "HostConfig": {
            "Binds": [f"{ws}/out:/seen"]}})
        assert st == 400, out
        # The folder looked at is the one bound: swapped for a link, the person's is not seen.
        cid = made((ws / "src", "/code", False))
        (ws / "src").rename(ws / "moved")
        (ws / "src").symlink_to(person)
        assert sh(cid, "echo $(</code/b); echo x > /code/new")[1].strip() == "b"
        assert (ws / "moved" / "new").is_file()
        # Removed, its handles are closed and it starts nothing.
        # (Another container above still holds the same folder.)
        def held() -> int:
            fds = [f"/proc/self/fd/{n}" for n in os.listdir("/proc/self/fd")]
            return sum(os.path.realpath(f) == str(ws / "moved") for f in fds)

        gone = eng._containers[cid]
        assert held() == 2 and len(gone.layout.held) == 1
        assert c.call("DELETE", f"/containers/{cid}")[0] == 204
        assert held() == 1 and gone.layout is None
    finally:
        eng.close()
    assert held() == 0
    assert [p.name for p in person.iterdir()] == ["mine"]
    assert (person / "mine").read_text() == "mine"


# On a machine the engine is told the same places and covers by what the run's jail there has for
# them, and none that jail does not have.
def test_an_engine_on_a_machine_is_given_the_places_of_the_jail_there():
    from types import SimpleNamespace

    from harness.entries import remote

    here = [("--ro-bind", "/kept/lib", "/library"), ("--bind", "/run1/ws", "/run1/ws"),
            ("--unshare-net",), ("--tmpfs", "/run1/ws/hidden"),
            ("--ro-bind", "/run1/ws/sealed", "/run1/ws/sealed")]
    there = [("--ro-bind", "/m/trees/ab", "/library"), ("--bind", "/m/run/ws", "/m/run/ws"),
             ("--unshare-net",), ("--tmpfs", "/m/run/ws/hidden"),
             ("--ro-bind", "/m/run/ws/sealed", "/m/run/ws/sealed")]
    launch = SimpleNamespace(entry_name="Strix", risk=None, keys=None, engine={
        "images": {}, "store": "strix", "given_covers": here[3:],
        "given": [("/library", "/kept/lib", True), ("/run1/ws", "/run1/ws", False),
                  ("/other", "/other", False)]},
        spec=SimpleNamespace(mounts=tuple(here), forward=None))
    machine = SimpleNamespace(probe=lambda: {"root": "/m"}, tree=str)
    got = remote._engine_request(machine, launch, remote._Plan(there, [], []), "/m/run")
    assert got["given"] == [["/library", "/m/trees/ab", True], ["/m/run/ws", "/m/run/ws", False]]
    assert got["given_covers"] == [list(g) for g in there[3:]] and "covers" not in got
