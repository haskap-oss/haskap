# adapters/_shared/injail/script_cell.py
# Purpose: Closes the calling process for good to everything but computing and the files it
#   already has open, before it runs code a model wrote that no check of Haskap's has seen:
#   close_in() lets the process, and every thread of it, make only the system calls ALLOWED
#   names (a seccomp filter: memory, threads, time, waiting, reading and writing open files). It can
#   open no file, start no program and no process, make no connection and signal no process; each
#   such call fails with "Operation not permitted". Nothing can open it again.
#   What such code may still need from outside it asks for over a pipe it was given.
#   It is called once everything the code needs is imported: a module or file opened later is
#   refused like any other.
#   Linux on x86-64 and arm64 only; elsewhere it raises, so nothing runs unclosed.
# Used by: adapters/openhands_adapter/shim/haskap_oh_script.py; tests/entries/test_script_cell.py.
#   Standard library only (ctypes).

from __future__ import annotations

import ctypes
import errno
import platform
import struct
import sys

# The system calls allowed, by name: their number on x86-64 and on arm64 (None: it has none).
ALLOWED = {
    "read": (0, 63), "write": (1, 64), "close": (3, 57), "fstat": (5, 80), "poll": (7, None),
    "lseek": (8, 62), "mmap": (9, 222), "mprotect": (10, 226), "munmap": (11, 215),
    "brk": (12, 214), "rt_sigaction": (13, 134), "rt_sigprocmask": (14, 135),
    "rt_sigreturn": (15, 139), "readv": (19, 65), "writev": (20, 66), "select": (23, None),
    "sched_yield": (24, 124), "mremap": (25, 216), "madvise": (28, 233), "dup": (32, 23),
    "nanosleep": (35, 101), "getpid": (39, 172), "sendto": (44, 206), "recvfrom": (45, 207),
    "shutdown": (48, 210), "socketpair": (53, 199), "exit": (60, 93), "fcntl": (72, 25),
    "gettimeofday": (96, 169), "getrusage": (98, 165), "sysinfo": (99, 179), "getuid": (102, 174),
    "getgid": (104, 176), "geteuid": (107, 175), "getegid": (108, 177), "sigaltstack": (131, 132),
    "gettid": (186, 178), "futex": (202, 98), "sched_getaffinity": (204, 123),
    "restart_syscall": (219, 128), "clock_gettime": (228, 113), "clock_getres": (229, 114),
    "clock_nanosleep": (230, 115), "exit_group": (231, 94), "epoll_wait": (232, None),
    "epoll_ctl": (233, 21), "set_robust_list": (273, 99), "epoll_pwait": (281, 22),
    "eventfd2": (290, 19), "epoll_create1": (291, 20), "pipe2": (293, 59), "ppoll": (271, 73),
    "pselect6": (270, 72), "getrandom": (318, 278), "membarrier": (324, 283),
    "rseq": (334, 293), "epoll_pwait2": (441, 441),
}
# Starting a thread: allowed as clone() with CLONE_THREAD alone, so never a process; clone3(),
# whose flags a filter cannot read, says it is not there, and the C library uses clone().
_CLONE, _CLONE3, _CLONE_THREAD = (56, 220), (435, 435), 0x00010000
# ioctl(): only to make an open socket or pipe not wait (FIONBIO), as Python's event loop does.
_IOCTL, _FIONBIO = (16, 29), 0x5421
# (AUDIT_ARCH_X86_64 and AUDIT_ARCH_AARCH64, by platform.machine().)
_MACHINES = {"x86_64": (0, 0xC000003E), "aarch64": (1, 0xC00000B7)}
_SECCOMP = (317, 277)
_FILTER_MODE, _TSYNC = 1, 1
_PR_SET_NO_NEW_PRIVS = 38
_ALLOW, _ERRNO, _KILL = 0x7FFF0000, 0x00050000, 0x80000000
# Classic BPF: load a word of the call's data, jump if equal, jump if any bit is set, jump if at
# least, return.
_LD, _JEQ, _JSET, _JGE, _RET = 0x20, 0x15, 0x45, 0x35, 0x06
_NR, _ARCH, _ARG0, _ARG1 = 0, 4, 16, 24


# Returns: One filter instruction.
def _op(code: int, k: int, yes: int = 0, no: int = 0) -> bytes:
    return struct.pack("=HBBI", code, yes, no, k)


# Returns: The filter for machine ``which`` (0 x86-64, 1 arm64) of audit architecture ``arch``.
def program(which: int, arch: int) -> bytes:
    numbers = sorted(n[which] for n in ALLOWED.values() if n[which] is not None)
    ops = [_op(_LD, _ARCH), _op(_JEQ, arch, 1, 0), _op(_RET, _KILL), _op(_LD, _NR),
           # (x86-64's second set of numbers, the x32 ones.)
           _op(_JGE, 0x40000000, 0, 1), _op(_RET, _ERRNO | errno.EPERM)]
    for n in numbers:
        ops += [_op(_JEQ, n, 0, 1), _op(_RET, _ALLOW)]
    ops += [_op(_JEQ, _CLONE3[which], 0, 1), _op(_RET, _ERRNO | errno.ENOSYS),
            _op(_JEQ, _IOCTL[which], 0, 4), _op(_LD, _ARG1), _op(_JEQ, _FIONBIO, 0, 1),
            _op(_RET, _ALLOW), _op(_RET, _ERRNO | errno.EPERM),
            _op(_JEQ, _CLONE[which], 0, 3), _op(_LD, _ARG0), _op(_JSET, _CLONE_THREAD, 0, 1),
            _op(_RET, _ALLOW), _op(_RET, _ERRNO | errno.EPERM)]
    return b"".join(ops)


# Returns: Whether this computer can close a process in.
def available() -> bool:
    return sys.platform.startswith("linux") and platform.machine() in _MACHINES \
        and struct.calcsize("P") == 8


# Closes the calling process in (see the header).
# Errors: OSError when it cannot be: the caller must then run nothing.
def close_in() -> None:
    if not available():
        raise OSError(errno.ENOSYS, "a process can be closed in on Linux (x86-64, arm64) only")
    which, arch = _MACHINES[platform.machine()]
    code = program(which, arch)
    held = ctypes.create_string_buffer(code, len(code))
    fprog = ctypes.create_string_buffer(struct.pack("@HP", len(code) // 8, ctypes.addressof(held)))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
    # (TSYNC: every thread at once; it returns a thread's id when one could not be.)
    if libc.syscall(ctypes.c_long(_SECCOMP[which]), ctypes.c_uint(_FILTER_MODE),
                    ctypes.c_uint(_TSYNC), fprog) != 0:
        raise OSError(ctypes.get_errno() or errno.EPERM, "seccomp")
