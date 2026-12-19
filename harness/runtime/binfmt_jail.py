# harness/runtime/binfmt_jail.py
# Purpose: Standalone launcher (standard library only, run by the system Python with -I) that
#   lets a jail run another machine's unmodified programs (Google's x86-64 Android SDK on an
#   ARM computer) through a pinned QEMU user-mode emulator, with nothing of the computer
#   changed: it makes a user and mount namespace of its own (rootless: this user is root only
#   inside it), mounts a binfmt_misc of that namespace's own (Linux 6.7 and later: "sandboxed"
#   binfmt_misc, an instance per user namespace, which the namespaces made inside it use), and
#   registers each emulator named for its machine's ELF programs, the emulator opened at once
#   (flag F) so it need not be seen inside the jail, argv[0] kept (P) and the program handed
#   over open (O), as Debian's own qemu-user registrations do (usr/share/qemu/binfmt.d); then
#   makes one more user namespace inside, where this user is itself again (so the command holds
#   no capability), and replaces itself with the jail's command (bubblewrap, or the network
#   launcher before it). Inside the jail the registrations are not even seen (its /proc is its
#   own), so nothing there can change them.
#   Every program of that machine started in the jail, by whatever started it (a build tool's
#   own download in its cache among them), runs under the emulator; the computer's own
#   binfmt_misc is never written. On a kernel that cannot give a user namespace its own
#   binfmt_misc, it says so and the jail does not start (exit 125).
# Used by: harness.runtime.jail (a JailSpec with ``emulate``: the argv starts with this
#   script), harness.runtime.confine_check.jailed (checks what follows it).
#
#   python3 -I binfmt_jail.py MACHINE=EMULATOR [MACHINE=EMULATOR...] -- COMMAND [ARGS...]
#   (MACHINE: x86_64 or aarch64; EMULATOR: the emulator program's absolute path.)

import ctypes
import ctypes.util
import os
import sys

# Each machine's ELF header and mask, as Debian's qemu-user registers them
# (usr/share/qemu/binfmt.d/qemu-<machine>.conf of qemu-user 1:10.0.13+ds-0+deb13u1).
MAGIC = {
    "x86_64": (r"\x7f\x45\x4c\x46\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\x3e\x00",
               r"\xff\xff\xff\xff\xff\xfe\xfe\xfc\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff"),
    "aarch64": (r"\x7f\x45\x4c\x46\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\xb7\x00",
                r"\xff\xff\xff\xff\xff\xff\xff\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff"),
}
FLAGS = "POF"
# Where the namespace's own binfmt_misc is mounted (over the computer's, in this namespace only).
MOUNT_AT = "/proc/sys/fs/binfmt_misc"
MS_NOSUID, MS_NODEV, MS_NOEXEC = 2, 4, 8
TOO_OLD = ("this computer's kernel cannot give a sandbox its own binfmt_misc, which running "
           "another machine's programs needs (Linux 6.7 or later)")


def _fail(why: str) -> None:
    sys.stderr.write(f"haskap binfmt: {why}\n")
    sys.exit(125)


# Returns: The (machine, emulator) pairs of ``args`` (each MACHINE=EMULATOR).
def parse(args: list[str]) -> list[tuple[str, str]]:
    out = []
    for a in args:
        machine, _, emulator = a.partition("=")
        if machine not in MAGIC or not os.path.isabs(emulator):
            _fail(f"not MACHINE=EMULATOR (machine one of {', '.join(MAGIC)}): {a!r}")
        out.append((machine, emulator))
    return out


# The register line of ``machine``'s emulator ``emulator`` (binfmt_misc's own format).
def entry(machine: str, emulator: str) -> str:
    magic, mask = MAGIC[machine]
    return f":haskap-{machine}:M::{magic}:{mask}:{emulator}:{FLAGS}"


# Makes the user and mount namespace, this user mapped to its root (binfmt_misc's files are
# that root's, and only it may register).
def _namespaces() -> tuple[int, int]:
    uid, gid = os.getuid(), os.getgid()
    try:
        os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
    except (AttributeError, OSError) as exc:
        _fail(f"a user and mount namespace of its own could not be made ({exc})")
    for name, text in (("setgroups", "deny"), ("uid_map", f"0 {uid} 1"),
                       ("gid_map", f"0 {gid} 1")):
        with open(f"/proc/self/{name}", "w", encoding="utf-8") as f:
            f.write(text)
    return uid, gid


# Once registered: one more user namespace inside, where this user is itself again (its root
# outside), so the command started next holds no capability, here or over the registrations
# (binfmt_misc instances are looked up from the namespaces inside the one that mounted it).
def _drop(uid: int, gid: int) -> None:
    try:
        os.unshare(os.CLONE_NEWUSER)
    except OSError as exc:
        _fail(f"the sandbox's own user namespace could not be made ({exc})")
    for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} 0 1"),
                       ("gid_map", f"{gid} 0 1")):
        with open(f"/proc/self/{name}", "w", encoding="utf-8") as f:
            f.write(text)


def _mount() -> None:
    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong,
                           ctypes.c_void_p]
    if not os.path.isdir(MOUNT_AT):
        _fail(f"{TOO_OLD}: it has no {MOUNT_AT}")
    if libc.mount(b"binfmt_misc", MOUNT_AT.encode(), b"binfmt_misc",
                  MS_NOSUID | MS_NODEV | MS_NOEXEC, None) != 0:
        _fail(f"{TOO_OLD}: {os.strerror(ctypes.get_errno())}")


def main() -> None:
    if "--" not in sys.argv:
        _fail("usage: binfmt_jail.py MACHINE=EMULATOR... -- COMMAND [ARGS...]")
    at = sys.argv.index("--")
    pairs, command = parse(sys.argv[1:at]), sys.argv[at + 1:]
    if not pairs or not command:
        _fail("usage: binfmt_jail.py MACHINE=EMULATOR... -- COMMAND [ARGS...]")
    for _machine, emulator in pairs:
        if not os.path.isfile(emulator) or not os.access(emulator, os.X_OK):
            _fail(f"the emulator {emulator} is not an installed program")
    uid, gid = _namespaces()
    _mount()
    for machine, emulator in pairs:
        try:
            with open(os.path.join(MOUNT_AT, "register"), "w", encoding="utf-8") as f:
                f.write(entry(machine, emulator))
        except OSError as exc:
            _fail(f"{machine}'s emulator could not be registered: {exc}")
    _drop(uid, gid)
    try:
        os.execvp(command[0], command)
    except OSError as exc:
        _fail(f"{command[0]} could not be started: {exc}")


if __name__ == "__main__":
    main()
