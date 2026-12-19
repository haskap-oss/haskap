# harness/haskap_agents/workspace_driver.py
# Purpose: The confined worker of Haskap's workspace: it extracts an archive (ZIP, tar, tar.gz,
#   tar.xz, tar.bz2) safely into a fresh folder, or runs one shell command in the workspace,
#   and answers with one line. Standard library only; it is copied into its run's scratch
#   folder and started on Haskap's interpreter with -I -S -B by harness.runtime.confined_driver
#   (Landlock: it writes only the workspace and its scratch; seccomp: no network; the whole
#   tree stopped at the end).
# Used by: harness.haskap_agents.workspace (extract, run), through harness.runtime.
#   confined_driver; tests/haskap_agents/test_workspace.py.
#
# It reads one JSON request on stdin ({"op": "extract" | "run", ..., "limits": [CPU seconds,
# memory MB, largest file MB]}), sets those limits on itself first (they cannot be raised again,
# and every process it starts inherits them), and prints MARK followed by its JSON answer.
#
# Extracting: every entry's name is checked (no NUL, backslash, drive, absolute path or '..'),
# links, devices and pipes are left out (said by name), each file is created new (never through
# a link: O_EXCL | O_NOFOLLOW) in a folder made here, and the archive is refused whole, with the
# folder removed, when it holds more files or bytes than allowed, claims a ratio of a zip bomb,
# or holds more than it claims. Nothing in it is run.

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import PurePosixPath

MARK = "HASKAP_WS_RESULT "
# How much of a command's output the answer carries (each of stdout and stderr).
HEAD = 64 * 1024


class Refused(Exception):
    pass


# The mode a folder made here is given: 0700; none on Windows, where CPython (3.12.4 on) makes
# a 0700 folder with a protected access list of its own, which a program in an AppContainer
# may not make (access denied). There the folder inherits the list of the workspace it is
# made in, the person's own with this jail's grant.
_PRIVATE = {} if sys.platform == "win32" else {"mode": 0o700}


# Makes folder ``path``, private (_PRIVATE).
def _mkdir(path: str) -> None:
    os.mkdir(path, **_PRIVATE)


def _limit(cpu: int, memory_mb: int, file_mb: int) -> None:
    if sys.platform == "win32":
        # Windows has no rlimits: the jail's job object holds its memory and processes
        # (windows_sandbox.Limits); CPU time and file size are not limited there.
        return
    import resource

    for which, value in ((resource.RLIMIT_CPU, cpu), (resource.RLIMIT_AS, memory_mb * 1024 * 1024),
                         (resource.RLIMIT_FSIZE, file_mb * 1024 * 1024), (resource.RLIMIT_CORE, 0)):
        try:
            _soft, hard = resource.getrlimit(which)
            v = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(which, (v, v))
        except (ValueError, OSError):
            pass


# Returns: Why an entry name would leave the folder ("" when it is safe).
def unsafe(name: str) -> str:
    if "\x00" in name:
        return "its name holds a NUL byte"
    if "\\" in name:
        return "its name uses a backslash"
    if len(name) > 1 and name[1] == ":":
        return "its name names a drive"
    p = PurePosixPath(name)
    if p.is_absolute():
        return "it names a place outside the folder (an absolute path)"
    if ".." in p.parts:
        return "it climbs out of the folder with '..'"
    if not [x for x in p.parts if x not in ("", ".")]:
        return "it has no name"
    return ""


class _Out:
    def __init__(self, dest: str, max_files: int, max_bytes: int):
        self.dest, self.max_files, self.max_bytes = dest, max_files, max_bytes
        self.files = self.folders = self.bytes = 0
        self.skipped: list[dict] = []
        self.names: list[str] = []

    def skip(self, name: str, why: str) -> None:
        if len(self.skipped) < 200:
            self.skipped.append({"name": name[:300], "why": why})

    # Makes the folders of relative path ``rel`` (each one here, never through a link).
    def folder(self, rel: str) -> str:
        cur = self.dest
        for part in [x for x in PurePosixPath(rel).parts if x not in ("", ".")]:
            cur = os.path.join(cur, part)
            try:
                st = os.lstat(cur)
            except FileNotFoundError:
                _mkdir(cur)
                self.folders += 1
                continue
            if not stat.S_ISDIR(st.st_mode):
                raise Refused(f"{rel!r} would go through something that is not a folder")
        return cur

    # Writes ``stream`` as the file ``rel``, at most ``claimed`` bytes when that is known.
    def file(self, rel: str, stream, claimed: int | None) -> None:
        if self.files + 1 > self.max_files:
            raise Refused(f"it holds more than {self.max_files:,} files, more than Haskap "
                          "extracts at once")
        parts = [x for x in PurePosixPath(rel).parts if x not in ("", ".")]
        where = self.folder("/".join(parts[:-1])) if len(parts) > 1 else self.dest
        path = os.path.join(where, parts[-1])
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0),
                         0o600)
        except FileExistsError:
            self.skip(rel, "an entry of the same name came first")
            return
        wrote = 0
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                wrote += len(chunk)
                if claimed is not None and wrote > claimed:
                    raise Refused(f"{rel!r} holds more than it claims: a possible zip bomb")
                if self.bytes + wrote > self.max_bytes:
                    raise Refused(f"it unpacks to more than {self.max_bytes / 1024 ** 3:.1f} GB, "
                                  "more than Haskap extracts at once")
                out.write(chunk)
        self.files += 1
        self.bytes += wrote
        if len(self.names) < 60:
            self.names.append("/".join(parts))


def _zip(path: str, out: _Out, max_ratio: float, ratio_floor: int) -> None:
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise Refused(f"it is not a readable ZIP archive ({exc})") from None
    with zf:
        infos = zf.infolist()
        files = [i for i in infos if not i.is_dir()]
        if len(files) > out.max_files:
            raise Refused(f"it holds {len(files):,} files, more than the {out.max_files:,} "
                          "Haskap extracts at once")
        declared = sum(i.file_size for i in files)
        if declared > out.max_bytes:
            raise Refused(f"it unpacks to {declared / 1024 ** 3:.1f} GB, more than the "
                          f"{out.max_bytes / 1024 ** 3:.1f} GB Haskap extracts at once")
        for i in files:
            if i.file_size >= ratio_floor and i.file_size / max(1, i.compress_size) > max_ratio:
                raise Refused(f"{i.filename!r} claims {i.file_size:,} bytes from "
                              f"{i.compress_size:,} compressed: a possible zip bomb")
        for i in infos:
            why = unsafe(i.filename)
            if why:
                out.skip(i.filename, why)
                continue
            mode = (i.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                out.skip(i.filename, "it is a link, and links are not extracted")
                continue
            if i.is_dir():
                out.folder(i.filename)
                continue
            if stat.S_IFMT(mode) and not stat.S_ISREG(mode):
                out.skip(i.filename, "it is not a plain file")
                continue
            if i.flag_bits & 0x1:
                out.skip(i.filename, "it is encrypted")
                continue
            try:
                with zf.open(i) as src:
                    out.file(i.filename, src, i.file_size)
            except NotImplementedError:
                out.skip(i.filename, "it uses a compression Haskap does not read")
            except (zipfile.BadZipFile, EOFError, ValueError) as exc:
                raise Refused(f"{i.filename!r} could not be read ({exc})") from None


def _tar(path: str, out: _Out, max_ratio: float, ratio_floor: int, compressed: bool) -> None:
    import tarfile

    try:
        tf = tarfile.open(path, "r:*")  # noqa: SIM115 - closed by the with below
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise Refused(f"it is not a readable tar archive ({exc})") from None
    size = max(1, os.path.getsize(path))
    seen = 0
    with tf:
        try:
            for m in tf:
                seen += 1
                if seen > out.max_files * 2:
                    raise Refused(f"it holds more than {out.max_files:,} files, more than "
                                  "Haskap extracts at once")
                why = unsafe(m.name)
                if why:
                    out.skip(m.name, why)
                    continue
                if m.issym() or m.islnk():
                    out.skip(m.name, "it is a link, and links are not extracted")
                    continue
                if m.isdir():
                    out.folder(m.name)
                    continue
                if not m.isreg():
                    out.skip(m.name, "it is a device, a pipe or another special file")
                    continue
                if out.bytes + m.size > out.max_bytes:
                    raise Refused(f"it unpacks to more than {out.max_bytes / 1024 ** 3:.1f} GB, "
                                  "more than Haskap extracts at once")
                src = tf.extractfile(m)
                if src is None:
                    out.skip(m.name, "it could not be read")
                    continue
                with src:
                    out.file(m.name, src, m.size)
                if compressed and out.bytes >= ratio_floor and out.bytes / size > max_ratio:
                    raise Refused(f"it unpacks to more than {max_ratio:.0f} times its own size: "
                                  "a possible zip bomb")
        except (tarfile.TarError, EOFError, OSError, ValueError) as exc:
            if isinstance(exc, OSError) and getattr(exc, "errno", 0) == 27:   # EFBIG
                raise Refused("a file in it is larger than Haskap extracts") from None
            raise Refused(f"it could not be read to the end ({exc})") from None


# Returns: "zip", "tar", "tar.gz", "tar.bz2", "tar.xz" from the archive's first bytes, or "".
def kind(path: str) -> str:
    with open(path, "rb") as f:
        head = f.read(512)
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "zip"
    if head.startswith(b"\x1f\x8b"):
        return "tar.gz"
    if head.startswith(b"BZh"):
        return "tar.bz2"
    if head.startswith(b"\xfd7zXZ\x00"):
        return "tar.xz"
    if len(head) >= 262 and head[257:262] == b"ustar":
        return "tar"
    return ""


def _rm(path: str) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)


def extract(req: dict) -> dict:
    path, dest = str(req["archive"]), str(req["dest"])
    k = kind(path)
    if not k:
        return {"ok": False, "refused": "it is not an archive Haskap extracts (ZIP, tar, "
                                        "tar.gz, tar.xz or tar.bz2)"}
    _mkdir(dest)
    out = _Out(dest, int(req["max_files"]), int(req["max_bytes"]))
    try:
        if k == "zip":
            _zip(path, out, float(req["max_ratio"]), int(req["ratio_floor"]))
        else:
            _tar(path, out, float(req["max_ratio"]), int(req["ratio_floor"]), k != "tar")
    except Refused as exc:
        _rm(dest)
        return {"ok": False, "refused": str(exc)}
    except MemoryError:
        _rm(dest)
        return {"ok": False, "refused": "extracting it needed more memory than allowed"}
    except OSError as exc:
        _rm(dest)
        if getattr(exc, "errno", 0) == 27:
            return {"ok": False, "refused": "a file in it is larger than Haskap extracts"}
        return {"ok": False, "refused": f"it could not be extracted ({exc})"}
    return {"ok": True, "kind": k, "files": out.files, "folders": out.folders,
            "bytes": out.bytes, "skipped": out.skipped, "names": out.names}


def _head(path: str) -> tuple[str, int]:
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            data = f.read(HEAD)
    except OSError:
        return "", 0
    return data.decode("utf-8", "replace"), size


# Ends the command's process group. Windows has none: the shell itself is ended, and what it
#   started ends with this driver's jail, whose job ends every process in it when the driver does.
def _end_group(proc) -> None:
    if sys.platform == "win32":
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


def run(req: dict) -> dict:
    here = os.path.dirname(os.path.abspath(__file__))
    out_path, err_path = os.path.join(here, "stdout.txt"), os.path.join(here, "stderr.txt")
    seconds = float(req.get("seconds") or 60)
    env = dict(os.environ)
    env["PATH"] = str(req.get("path_env") or "/usr/bin:/bin")
    started = time.monotonic()
    timed_out = False
    with open(out_path, "wb") as o, open(err_path, "wb") as e:
        # (/bin/sh; on Windows BusyBox's sh, which the request names.)
        shell = [str(a) for a in (req.get("shell") or ["/bin/sh", "-c"])]
        proc = subprocess.Popen([*shell, str(req["command"])], cwd=str(req["cwd"]),
                                stdin=subprocess.DEVNULL, stdout=o, stderr=e, env=env,
                                start_new_session=True)
        try:
            proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            _end_group(proc)
            proc.wait()
    # Whatever it left running in its group goes too.
    _end_group(proc)
    stdout, out_bytes = _head(out_path)
    stderr, err_bytes = _head(err_path)
    saved = ""
    save_to = str(req.get("save_to") or "")
    if save_to and (out_bytes > int(req.get("inline") or 0) or err_bytes > int(req.get("inline") or 0)):
        import shutil

        os.makedirs(os.path.dirname(save_to), **_PRIVATE, exist_ok=True)
        fd = os.open(save_to, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0),
                     0o600)
        with os.fdopen(fd, "wb") as dst:
            for name, src in (("output", out_path), ("errors", err_path)):
                if os.path.getsize(src):
                    if name == "errors":
                        dst.write(b"\n\n--- what it printed as errors ---\n")
                    with open(src, "rb") as s:
                        shutil.copyfileobj(s, dst, 1024 * 1024)
        saved = save_to
    code = proc.returncode
    return {"ok": True, "code": code, "timed_out": timed_out,
            "signal": -code if code is not None and code < 0 else 0,
            "seconds": round(time.monotonic() - started, 2), "stdout": stdout,
            "stderr": stderr, "stdout_bytes": out_bytes, "stderr_bytes": err_bytes,
            "saved": saved}


def main() -> int:
    try:
        req = json.loads(sys.stdin.read() or "{}")
        cpu, memory_mb, file_mb = (list(req.get("limits") or []) + [120, 4096, 512])[:3]
        _limit(int(cpu), int(memory_mb), int(file_mb))
        if req.get("op") == "extract":
            out = extract(req)
        elif req.get("op") == "run":
            out = run(req)
        else:
            out = {"ok": False, "error": "unknown request"}
    except MemoryError:
        out = {"ok": False, "refused": "it needed more memory than allowed"}
    except Exception as exc:  # noqa: BLE001 - every request gets an answer
        out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    sys.stdout.write(MARK + json.dumps(out) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    raise SystemExit(main())
