# adapters/ai_scientist_v3_adapter/shim/haskap_evaluator.py
# Purpose: Starts AI-Scientist-v3's own evaluator runner (src/variants_pipeline/sandbox_runner.py,
#   unchanged) in its sandbox container on Haskap's container daemon. That runner starts as root
#   and gives up its rights before it runs a variant's code, by becoming this account's user
#   (os.setgroups, os.setgid, os.setuid). In the daemon this account is the only id and is
#   already its root (harness.runtime.podman_engine), so that change is refused there (EPERM,
#   EINVAL) and no variant could be scored. Here each of the three is still tried first; where
#   the id does not exist, the variant's process gives up every capability instead, which is what
#   the change of user is for: it keeps this account's one id and has no right left over the
#   runner (the container's first process) or over files its mounts seal. The container's
#   no-new-privileges keeps it from getting one back when it starts a program.
#   Standard library only (run with -I -S by the image's Python).
# Used by: adapters/ai_scientist_v3_adapter/shim/haskap_docker.py (put in front of the runner in
#   an evaluator container's command), tests/entries/test_ai_scientist_containers.py.
#
#   python3 -I -S haskap_evaluator.py SANDBOX_RUNNER [its arguments...]

from __future__ import annotations

import ctypes
import errno
import os
import runpy
import sys

# capset's header version 3 (64-bit capability sets, in two halves).
_CAP_VERSION_3 = 0x20080522


# Returns: Nothing. Every capability of this process is given up (effective, permitted and
#   inheritable), for good under no-new-privileges.
# Errors: OSError when the kernel refuses, so the variant's code is never run with them.
def give_up_rights(libc) -> None:
    header = (ctypes.c_uint32 * 2)(_CAP_VERSION_3, 0)
    none = (ctypes.c_uint32 * 6)()
    if libc.capset(header, none) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


# Returns: (setgroups, setgid, setuid) that do what os's own do, except where the id is not one
#   this user namespace has: then the groups and group stay as they are, and the change of user
#   gives up every capability (``give_up_rights``).
def one_id_calls(libc):
    real_groups, real_gid, real_uid = os.setgroups, os.setgid, os.setuid

    def setgroups(groups):
        try:
            real_groups(groups)
        except PermissionError:
            pass

    def setgid(gid):
        try:
            real_gid(gid)
        except OSError as exc:
            if exc.errno != errno.EINVAL:
                raise

    def setuid(uid):
        try:
            real_uid(uid)
        except OSError as exc:
            if exc.errno != errno.EINVAL:
                raise
            give_up_rights(libc)

    return setgroups, setgid, setuid


def main(argv: list[str]) -> int:
    # Loaded here, before the runner starts a process: its calls run between fork and exec.
    libc = ctypes.CDLL(None, use_errno=True)
    os.setgroups, os.setgid, os.setuid = one_id_calls(libc)
    sys.argv = list(argv)
    runpy.run_path(argv[0], run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
