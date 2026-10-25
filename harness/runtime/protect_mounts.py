# harness/runtime/protect_mounts.py
# Purpose: Helper program that joins a sandbox's namespaces and mounts its protected inputs read-only.
# Used by: run as a separate process by harness.runtime.protected_fs (Service._helper; not imported).
# Runs on the host, started by the sandbox supervisor for one request:
# "python -I -S protect_mounts.py PID" with one JSON request on stdin, either
# {"op": "protect", "allowed": [...], "items": [[root, rel], ...]} or {"op": "release", "mounts": [...]}.
# Processes in the sandbox hold no capability in its mount namespace (bubblewrap drops
# them, and a nested bwrap is denied user namespaces by Ubuntu's AppArmor profile).
# This program, as the user who created the namespaces, joins the user namespace that
# owns the sandbox's mount namespace and then that mount namespace, and there binds
# every folder between a workspace and a protected path onto itself (a mount point
# cannot be renamed or removed: EBUSY) and bind-mounts the path itself read-only
# (writes, truncation, rename, removal, mode and time changes fail with EROFS or
# EBUSY for every program). Every other place in the sandbox that shows the same file
# (the same host folder mounted under a second spelling; compared by device and inode)
# is made read-only the same way. Mounts show what was already there; no access is added.
# Paths are resolved inside the sandbox; a workspace not beneath "allowed" and a path
# that resolves outside its workspace are skipped. The checks are done before the
# mounts, not atomically with them, so each item is checked again after its mounts
# against the mount table (_verify): a path changed in between (a folder swapped for a
# link) is an error, never reported as protected. release unmounts whatever paths it is given;
# limiting them to mounts this program made is the caller's job (protected_fs.Service).
# Standard library only, run with -I -S: it holds the user's full rights over the sandbox.

from __future__ import annotations

import ctypes
import errno
import fcntl
import json
import os
import re
import struct
import sys

_libc = ctypes.CDLL(None, use_errno=True)

NOT_OURS = "the workspace is not one of the sandbox's own places"

_NS_GET_USERNS = 0xB701
_MS_RDONLY, _MS_NOSUID, _MS_NODEV, _MS_NOEXEC = 1, 2, 4, 8
_MS_REMOUNT, _MS_BIND, _MS_REC = 32, 4096, 16384
_MS_NOATIME, _MS_NODIRATIME, _MS_RELATIME = 1024, 2048, 1 << 21
_MNT_DETACH, _UMOUNT_NOFOLLOW = 2, 8
_SYS_MOUNT_SETATTR = 442          # the same number on every architecture (>= 424)
_AT_FDCWD, _AT_RECURSIVE = -100, 0x8000
_MOUNT_ATTR_RDONLY = 0x1


# Returns (does not raise) an OSError for the last libc call's errno, its message prefixed by what.
def _err(what: str) -> OSError:
    e = ctypes.get_errno()
    return OSError(e, f"{what}: {os.strerror(e)}")


# Returns s with mountinfo's octal escapes decoded (space, tab, newline and backslash are written as \ooo).
def _unescape(s: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


# Returns the set of mount points (field 5, unescaped) of every line in a mountinfo text.
def mount_points(mountinfo: str) -> set[str]:
    out = set()
    for line in mountinfo.splitlines():
        parts = line.split(" - ")[0].split()
        if len(parts) > 4:
            out.add(_unescape(parts[4]))
    return out


# Joins the sandbox whose init process is pid (a host pid): first the user namespace
# that owns its mount namespace (NS_GET_USERNS), then the mount namespace.
# Returns: The sandbox's mount points, read from /proc/<pid>/mountinfo before joining.
# Errors: OSError when /proc/<pid> cannot be opened, the ioctl fails, or setns is refused.
# Side effects: Changes this process's namespaces irreversibly and its cwd to "/".
#   setns into a user namespace needs a single-threaded process.
def enter(pid: int) -> set[str]:
    global _INFO_FD
    with open(f"/proc/{pid}/mountinfo", encoding="utf-8", errors="replace") as f:
        points = mount_points(f.read())
    # Kept for _mounted_now: once joined, /proc is the sandbox's, where this process
    # has no /proc/self.
    _INFO_FD = os.open(f"/proc/{pid}/mountinfo", os.O_RDONLY | os.O_CLOEXEC)
    mnt = os.open(f"/proc/{pid}/ns/mnt", os.O_RDONLY | os.O_CLOEXEC)
    try:
        owner = fcntl.ioctl(mnt, _NS_GET_USERNS)
        try:
            if _libc.setns(owner, 0) != 0:
                raise _err("joining the sandbox's user namespace")
        finally:
            os.close(owner)
        if _libc.setns(mnt, 0) != 0:
            raise _err("joining the sandbox's mount namespace")
    finally:
        os.close(mnt)
    os.chdir("/")
    return points


# A descriptor on the sandbox init's mountinfo, opened by enter.
_INFO_FD: int | None = None


# Returns the sandbox's mount table now, one (mount point, device "major:minor", the
# folder of its filesystem it shows, its own options) per mountinfo line (fields 5, 3, 4
# and 6, the paths unescaped), in the table's order (a mount over another comes later).
# Errors: OSError when enter has not run or the read fails.
def _mount_rows() -> list[tuple[str, str, str, str]]:
    if _INFO_FD is None:
        raise OSError(errno.EBADF, "the sandbox's mount table was not opened")
    os.lseek(_INFO_FD, 0, os.SEEK_SET)
    chunks = []
    while chunk := os.read(_INFO_FD, 1 << 16):
        chunks.append(chunk)
    out = []
    for line in b"".join(chunks).decode("utf-8", errors="replace").splitlines():
        parts = line.split(" - ")[0].split()
        if len(parts) > 5:
            out.append((_unescape(parts[4]), parts[2], _unescape(parts[3]), parts[5]))
    return out


# Returns the sandbox's mount table now: mount point -> that mount's own options ("ro" or
# "rw" first); for a point mounted more than once, the last line's (the mount on top).
# Errors: OSError through _mount_rows.
def _mounted_now() -> dict[str, str]:
    return {point: opts for point, _dev, _root, opts in _mount_rows()}


# Returns the other paths in the sandbox that show target itself (its device and inode):
# one host folder can be mounted at two places (harness.runtime.sandbox binds a writable
# place as written and as resolved, and the written spelling is made of plain folders
# where the link on its way is not shown), and a write through the other place would
# change target. For each mount of target's filesystem whose shown folder holds target's
# place in that filesystem (from target's own mount, made just before), the path beneath
# its mount point is kept when it is the same file and resolves to itself. Paths, not
# mounts, are compared last: a mount over part of the way shows something else there.
# Errors: OSError through _mount_rows and os.stat.
def _aliases(target: str) -> list[str]:
    rows = _mount_rows()
    own = [(dev, root) for point, dev, root, _opts in rows if point == target]
    if not own:
        return []
    dev, place = own[-1]
    st = os.stat(target)
    out: list[str] = []
    for point, d, root, _opts in rows:
        if d != dev or not _beneath(place, root):
            continue
        rel = place[len(root):].lstrip("/") if root != "/" else place.lstrip("/")
        alias = os.path.join(point, rel) if rel else point
        if alias == target or alias in out or os.path.realpath(alias) != alias:
            continue
        try:
            a = os.stat(alias)
        except OSError:
            continue
        if (a.st_dev, a.st_ino) == (st.st_dev, st.st_ino):
            out.append(alias)
    return out


# Checks after an item's mounts that it is protected where it was checked: given still
# resolves to target, target and every folder of chain are mount points in the mount table
# now, and target's mount is read-only. A mount point cannot be renamed or removed, so
# what holds here keeps holding.
# Errors: OSError (EBUSY) when any of it does not hold; through _mounted_now.
def _verify(given: str, target: str, chain: list[str]) -> None:
    table = _mounted_now()
    if (os.path.realpath(given) != target or any(f not in table for f in chain)
            or table.get(target, "").split(",")[0] != "ro"):
        raise OSError(errno.EBUSY, f"{given} changed while it was being made read-only")


# Whether path is root or lies beneath it, compared as strings (no resolution).
def _beneath(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


# Returns the mount(2) flags for the nosuid, nodev, noexec and atime settings path's mount
# has (from statvfs), so a read-only remount keeps them: the kernel refuses a remount in
# a user namespace that clears a locked flag.
# Errors: OSError through os.statvfs.
def _keep_flags(path: str) -> int:
    f = os.statvfs(path).f_flag
    out = 0
    for st, ms in ((os.ST_NOSUID, _MS_NOSUID), (os.ST_NODEV, _MS_NODEV),
                   (os.ST_NOEXEC, _MS_NOEXEC), (os.ST_NOATIME, _MS_NOATIME),
                   (os.ST_NODIRATIME, _MS_NODIRATIME), (os.ST_RELATIME, _MS_RELATIME)):
        if f & st:
            out |= ms
    return out


# Bind-mounts path onto itself (with MS_REC when recursive), following a symlink in path.
# Errors: OSError when mount(2) fails.
def _bind(path: str, *, recursive: bool) -> None:
    p = path.encode()
    if _libc.mount(p, p, None, _MS_BIND | (_MS_REC if recursive else 0), None) != 0:
        raise _err(f"binding {path}")


# Makes the mount at path read-only with mount_setattr (AT_RECURSIVE when recursive).
# On a kernel without mount_setattr (ENOSYS, before 5.12) it falls back to a read-only
# bind remount that keeps the mount's other flags; that fallback is not recursive, so
# a mount already inside a protected folder stays writable there.
# Errors: OSError when the change is refused.
def _read_only(path: str, *, recursive: bool) -> None:
    attr = struct.pack("=QQQQ", _MOUNT_ATTR_RDONLY, 0, 0, 0)
    buf = ctypes.create_string_buffer(attr, len(attr))
    r = _libc.syscall(_SYS_MOUNT_SETATTR, _AT_FDCWD, path.encode(),
                      _AT_RECURSIVE if recursive else 0, buf, ctypes.c_size_t(len(attr)))
    if r == 0:
        return
    if ctypes.get_errno() != 38:        # ENOSYS: a kernel before 5.12
        raise _err(f"making {path} read-only")
    flags = _MS_BIND | _MS_REMOUNT | _MS_RDONLY | _keep_flags(path)
    if _libc.mount(None, path.encode(), None, flags, None) != 0:
        raise _err(f"making {path} read-only")


# Protects each (root, rel) item: see _protect.
# Inputs: allowed are the sandbox's writable places (resolved here); points are its
#   current mount points, updated as mounts are made.
# Returns: {"protected": [[root, rel, target]...], "skipped": [[root, rel, why]...],
#   "mounts": [paths made, outermost first], "owners": [[path made, root]...] (the
#   workspace each mount was made for; the mounts at another place showing the same
#   file lie outside it)}, plus "error" when an OSError stopped it (the mounts made
#   before the failure are still listed, so they can be released).
def protect(items, allowed, points: set[str]) -> dict:
    allowed = [os.path.realpath(a) for a in allowed if a]
    made: list[str] = []
    owners: list[list[str]] = []
    done: list[list[str]] = []
    skipped: list[list[str]] = []
    try:
        _protect(items, allowed, points, made, done, skipped, owners)
    except OSError as exc:
        # What was mounted before the failure is reported, so it can be released.
        return {"error": str(exc)[:300], "protected": done, "skipped": skipped, "mounts": made,
                "owners": owners}
    return {"protected": done, "skipped": skipped, "mounts": made, "owners": owners}


# Makes target read-only where it is: binds every folder between base and target onto
# itself (unless one is a mount point already), then target read-only, and verifies it
# (_verify). A target already a read-only mount point is only verified.
# Side effects: Appends each mount made to made and points.
# Errors: OSError through _bind, _read_only, os.statvfs and _verify.
def _mount_read_only(given: str, target: str, base: str, points: set[str],
                     made: list[str]) -> None:
    # The folders between the workspace and the path, each a mount point
    # of its own: they can no longer be renamed or removed.
    chain, here = [], os.path.dirname(target)
    while here != base and _beneath(here, base):
        chain.append(here)
        here = os.path.dirname(here)
    for folder in reversed(chain):
        if folder not in points:
            _bind(folder, recursive=True)
            points.add(folder)
            made.append(folder)
    if target in points and os.statvfs(target).f_flag & os.ST_RDONLY:
        _verify(given, target, chain)
        return
    isdir = os.path.isdir(target)
    _bind(target, recursive=isdir)
    points.add(target)
    made.append(target)
    _read_only(target, recursive=isdir)
    _verify(given, target, chain)


# The work of protect: appends to made, done, skipped and owners as it goes, so the
# caller still knows what was mounted when an OSError stops it.
# Errors: OSError through _mount_read_only and _aliases.
# Side effects: Mounts in the joined mount namespace.
# An item is skipped when root is not absolute or rel is empty, when root does not
# resolve to a directory beneath allowed (NOT_OURS), when the path does not exist,
# when it resolves to the workspace itself or outside it, or when it is neither a
# file nor a folder. A target that is already a read-only mount point counts as done.
# Every other place that shows the same file (_aliases) is made read-only the same
# way, from its own mount point; an item is done only when all of them are.
def _protect(items, allowed, points, made, done, skipped, owners=None) -> None:
    owners = [] if owners is None else owners
    for root, rel in items:
        root, rel = str(root), str(rel).strip().strip("/")
        if not os.path.isabs(root) or not rel:
            skipped.append([root, rel, "not a workspace path"])
            continue
        real_root = os.path.realpath(root)
        if not os.path.isdir(real_root) or not any(_beneath(real_root, a) for a in allowed):
            skipped.append([root, rel, NOT_OURS])
            continue
        given = os.path.join(real_root, rel)
        if not os.path.lexists(given):
            skipped.append([root, rel, "not there"])
            continue
        target = os.path.realpath(given)
        if target == real_root or not _beneath(target, real_root):
            skipped.append([root, rel, "it leads outside the workspace"])
            continue
        if not (os.path.isfile(target) or os.path.isdir(target)):
            skipped.append([root, rel, "not a file or folder"])
            continue
        start = len(made)
        try:
            _mount_read_only(given, target, real_root, points, made)
            for alias in _aliases(target):
                # From the deepest mount point at or above the alias.
                base = max((p for p in points if _beneath(alias, p) and p != alias),
                           key=len, default="/")
                _mount_read_only(alias, alias, base, points, made)
        finally:
            owners += [[m, root] for m in made[start:]]
        done.append([root, rel, target])


# Unmounts each given path (MNT_DETACH, UMOUNT_NOFOLLOW), longest path first so inner
# mounts go before outer ones. It does not check that it made them.
# Returns: {"released": [paths], "left": [[path, error text]...]}.
def release(mounts) -> dict:
    gone, left = [], []
    for m in sorted({str(m) for m in mounts}, key=len, reverse=True):
        if _libc.umount2(m.encode(), _MNT_DETACH | _UMOUNT_NOFOLLOW) == 0:
            gone.append(m)
        else:
            left.append([m, os.strerror(ctypes.get_errno())])
    return {"released": gone, "left": left}


# The program: joins the sandbox of argv[0] (a host pid), does the JSON request read from
# stdin, and writes the JSON answer to stdout.
# Returns: 1 when the answer holds "error" (an unknown op, or an OSError, ValueError or
#   IndexError on the way, a list item of the wrong length included), else 0. Other
#   exceptions (a request that is not a JSON object, an item that cannot be unpacked,
#   such as a number) are not caught: a traceback and no answer.
def main(argv: list[str]) -> int:
    try:
        pid = int(argv[0])
        request = json.loads(sys.stdin.read() or "{}")
        points = enter(pid)
        if request.get("op") == "protect":
            out = protect(request.get("items") or [], request.get("allowed") or [], points)
        elif request.get("op") == "release":
            out = release(request.get("mounts") or [])
        else:
            out = {"error": "unknown request"}
    except (OSError, ValueError, IndexError) as exc:
        out = {"error": str(exc)[:300]}
    sys.stdout.write(json.dumps(out))
    return 1 if "error" in out else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
