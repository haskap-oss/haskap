# harness/runtime/windows_mail_calls.py
# Purpose: Carries the mail checks of a native program in a Windows jail (lychee's
#   --include-mail: its mailify-lib looks each address's domain up by its MX records with
#   hickory's resolver, then reaches the mail server on port 25 by its name, through the C
#   library's getaddrinfo) to Haskap's gate, as a Linux jail's transparent way out does
#   (harness.runtime.netjail_forward), for a launch whose manifest has network.mail. The jail's
#   AppContainer has no network, and Windows gives no way to redirect a program's own
#   connections without an administrator, so its calls are carried instead, in each of its
#   processes, by the launch's debugger (harness.runtime.windows_exec_guard), as
#   windows_ntdll_calls carries its pipes and folder listings:
#   * GetAdaptersAddresses (where hickory reads the computer's DNS servers): answered with the
#     jail's mail relay alone (harness.runtime.windows_forward --mail: a DNS server on an
#     address of the container's own loopback), which asks the gate for an MX query's mail
#     servers, as the Linux jail's resolver does.
#   * sendto and recvfrom (hickory's queries over UDP): an AppContainer may not take UDP port 53
#     of any address (Windows keeps it), so the relay's DNS server is on another UDP port: a
#     query sent to the relay's port 53 is sent to that port instead, and its answer is given
#     to the program as from port 53, the address hickory asked, as hickory checks. (Over TCP
#     the relay is on port 53 itself.)
#   * getaddrinfo (a mail server's name, looked up for its connection): a name is asked of the
#     gate (RESOLVE, as a Linux jail's resolver asks it) and answered with the first public
#     address the gate gives, which the gate then lets port 25 reach; refused, the look-up
#     fails as it does on Linux. A numeric address and "localhost" are looked up as they were.
#   * connect to port 25 of an IPv4 address: made to the jail's mail relay instead, from an
#     address of the container's own loopback that stands for the one it asked
#     (FROM_RANGE), which the relay is told of first; the relay asks the gate to CONNECT to
#     that address's port 25, which the gate allows only to a mail server's address it gave,
#     or a domain literal's public address (user@[203.0.113.7]), and records. A refused one
#     is closed, as on Linux.
#   Each is a call through the program's own import table (its IAT: the program's own calls
#   into ws2_32.dll and iphlpapi.dll, as lychee makes them), put right at the loader's
#   breakpoint (the imports are bound then, and nothing of the program has run): the table's
#   entry is pointed at a few instructions of Haskap's in a page of the process's own, which
#   stop at a breakpoint the debugger answers, and then make the call itself. Nothing is granted:
#   every connection still leaves only through the jail's way out, and the gate decides.
#   The same carries a native program's own connections to the public web, for a launch whose
#   manifest has sandbox.windows_web_calls (SteamCMD, which takes no proxy setting: its update
#   downloads and its Steam connections), as a Linux jail's transparent way out carries a
#   public-web entry's (MailCalls ``web``):
#   * getaddrinfo and gethostbyname (a name's look-up): asked of the gate, and answered with the
#     first public address it gives, as above (gethostbyname then answers for that address
#     itself, with no look-up; refused, it answers nothing, its error WSAHOST_NOT_FOUND);
#   * connect to port 80 or 443 of an IPv4 address: made to the jail's relay instead, as a
#     port-25 one is, the relay told the port and the name the gate gave the address for
#     ("map FROM TO PORT NAME"); the gate allows it by its rules for the public web (a public
#     address, within the run's web limit), and records it.
#   * ConnectEx (the overlapped connect a program asks WSAIoctl for by its GUID, as SteamCMD
#     and Python's asyncio do): WSAIoctl hands out a stub of Haskap's for it instead, which,
#     for port 80 or 443 of an IPv4 address, asks getsockname for the port its socket is
#     already bound to (ConnectEx needs a bound socket, so it cannot be bound again to an
#     address standing for where it goes) and connects it to the relay, told first where a
#     connection from that port goes ("port P TO PORT NAME", used once).
#   These are carried in every module of a process: in the import tables of its program and of
#   what it loaded before it ran, at the loader's breakpoint, and in ws2_32.dll's own export
#   table (its exports' offsets pointed at the stubs, in a page above it), so a module it loads
#   later (SteamCMD's steamclient64.dll) is bound to them, and a call found by name is theirs.
#   The same carries a connection to a port of this computer's loopback that the launch serves on
#   another port of the container's own (plan "loopback": JailSpec.loopback_ports, a confirmed
#   target app the person runs here, whose own port the container shares with this computer, so
#   no listener in the jail may take it): connect and ConnectEx to 127.0.0.1 or ::1 on one of the
#   ports the plan maps are made to the same address on the port it is served on (where
#   injail/target_forward.py listens, carrying each to the way out as a CONNECT to exactly the
#   target), so a program reaches the target by its real address, which it is never told
#   another of. Any other address on those ports, and every other port, is left as it was; no
#   connection is given a way out it did not have, and the gate still decides.
#   A 32-bit program is not carried (its calls are left as they are, and reach nothing).
# Used by: harness.runtime.windows_launch (with the jail's relay, plan forward "mail" or
#   "web", and plan "loopback"), harness.runtime.windows_exec_guard (its debug loop calls ``started``, ``loaded``,
#   ``trap``, ``ended``); tests/native_runtime/test_windows_mail_calls.py,
#   tests/native_runtime/test_windows_web_calls.py.

from __future__ import annotations

import contextlib
import ctypes
import ipaddress
import json
import socket
import struct
import threading
from collections.abc import Callable
from ctypes import wintypes

from harness.runtime import windows_ntdll_calls

# The addresses of the container's own loopback a port-25 connection is made from, one for each
# address it asked for (127.77.x.y); the relay finds where it was made to by them.
FROM_RANGE = (127, 77)
# How long a look-up may wait for the gate, in seconds.
RESOLVE_WAIT = 30.0
# getaddrinfo's answers when the gate refuses a name or has no address for it, and when the
# gate cannot be reached (WSAHOST_NOT_FOUND, WSATRY_AGAIN).
NOT_FOUND, TRY_AGAIN = 11001, 11002
# The calls carried, by the DLL whose import they are.
CALLS = {("ws2_32.dll", b"connect"): "connect", ("ws2_32.dll", b"getaddrinfo"): "lookup",
         ("ws2_32.dll", b"gethostbyname"): "byname",
         ("ws2_32.dll", b"sendto"): "send", ("ws2_32.dll", b"recvfrom"): "receive",
         ("iphlpapi.dll", b"GetAdaptersAddresses"): "adapters",
         ("ws2_32.dll", b"WSAIoctl"): "ioctl"}
# The ports a program's own web connections are carried on (the gate's public web: 80, 443).
WEB_PORTS = (80, 443)
# WSAIoctl's code that asks for an extension's function by its GUID, and ConnectEx's GUID
# (WSAID_CONNECTEX, mswsock.h), as it is in memory.
SIO_EXTENSION = 0xC8000006
WSAID_CONNECTEX = struct.pack("<IHH", 0x25A207B9, 0xDDF3, 0x4660) + bytes(
    (0x8E, 0xE9, 0x76, 0xE5, 0x8C, 0x74, 0x06, 0x3E))
_STATUS_BREAKPOINT = 0x80000003
_AF_INET, _AF_INET6 = 2, 23
# ::1, as it is in a sockaddr_in6.
_IPV6_LOOPBACK = bytes(15) + b"\x01"
# The most ports of this computer's loopback a launch's calls carry (each a check in its stubs).
MAX_LOOPBACK = 16
_MEM_COMMIT_RESERVE, _PAGE_READWRITE, _PAGE_EXECUTE_READ = 0x3000, 0x04, 0x20
_THREAD_RIGHTS = 0x0002 | 0x0008 | 0x0010 | 0x0040      # suspend/resume, context, query
# An x64 CONTEXT: its size, the flags asking for its control and integer registers, and where
# each register used here is in it.
_CONTEXT_SIZE, _CONTEXT_FULL = 0x4D0, 0x100003
_FLAGS, _RAX, _RCX, _RDX, _RSP = 0x30, 0x78, 0x80, 0x88, 0x98
# Where a thread's last error is in its TEB (x64).
_TEB_LAST_ERROR = 0x68
# In an IP_ADAPTER_ADDRESSES (x64): the next one, its first DNS server, its state (1: up).
_NEXT, _DNS, _OPER = 0x08, 0x30, 0x68
_MAX_ADAPTERS = 512

_API = None


# Returns: (kernel32, ntdll) with the functions used here declared.
def _api():
    global _API
    if _API is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        nt = ctypes.WinDLL("ntdll")
        ptr, size = ctypes.c_void_p, ctypes.c_size_t
        for fn, res, args in (
                (k.OpenThread, wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
                (k.GetThreadContext, wintypes.BOOL, [wintypes.HANDLE, ptr]),
                (k.SetThreadContext, wintypes.BOOL, [wintypes.HANDLE, ptr]),
                (k.SuspendThread, wintypes.DWORD, [wintypes.HANDLE]),
                (k.ResumeThread, wintypes.DWORD, [wintypes.HANDLE]),
                (k.CloseHandle, wintypes.BOOL, [wintypes.HANDLE]),
                (k.GetModuleHandleW, ptr, [wintypes.LPCWSTR]),
                (k.LoadLibraryW, ptr, [wintypes.LPCWSTR]),
                (k.GetProcAddress, ptr, [ptr, ctypes.c_char_p]),
                (k.ReadProcessMemory, wintypes.BOOL, [wintypes.HANDLE, ptr, ptr, size,
                                                      ctypes.POINTER(size)]),
                (k.VirtualAllocEx, ptr, [wintypes.HANDLE, ptr, size, wintypes.DWORD,
                                         wintypes.DWORD]),
                (nt.NtQueryInformationThread, ctypes.c_long,
                 [wintypes.HANDLE, ctypes.c_int, ptr, wintypes.ULONG, ptr])):
            fn.restype, fn.argtypes = res, args
        _API = (k, nt)
    return _API


# ------------------------------------------------------------------ the instructions

# Returns: ``parts`` joined: each bytes as it is, ("at", label) a place of no size, ("short",
#   <opcode>, label) a short jump there, ("near", <its opcode bytes>, label) a jump there by a
#   32-bit offset, ("rip", <the instruction's first two bytes>, label) an
#   instruction whose operand is [rip + label] (a call or jump through a pointer kept there),
#   ("q", label) eight bytes for a pointer, and the places of the labels from the start.
def _assemble(*parts) -> tuple[bytes, dict[str, int]]:
    places, at = {}, 0
    for p in parts:
        if isinstance(p, bytes):
            at += len(p)
        elif p[0] in ("at", "q"):
            places[p[1]] = at
            at += 8 if p[0] == "q" else 0
        elif p[0] == "near":
            at += len(p[1]) + 4
        else:
            at += {"short": 2, "rip": 6}[p[0]]
    out = b""
    for p in parts:
        if isinstance(p, bytes):
            out += p
        elif p[0] == "short":
            out += bytes([p[1]]) + struct.pack("<b", places[p[2]] - len(out) - 2)
        elif p[0] == "near":
            out += p[1] + struct.pack("<i", places[p[2]] - len(out) - len(p[1]) - 4)
        elif p[0] == "rip":
            out += p[1] + struct.pack("<i", places[p[2]] - len(out) - 6)
        elif p[0] == "q":
            out += b"\0" * 8
    return out, places


_PUSH_RBX, _POP_RBX, _RET, _INT3 = b"\x53", b"\x5b", b"\xc3", b"\xcc"
_CALL, _JUMP = b"\xff\x15", b"\xff\x25"


# Returns: The checks a stub begins with, its connection's address at rdx and that address's
#   length in r8d: on to "go" for an IPv4 address (16 bytes or more) on one of ``v4``, or an IPv6
#   one (28 bytes or more) on one of ``v6``; on to ``other`` for any other.
def _port_checks(v4: tuple[int, ...], v6: tuple[int, ...], other: str) -> list:
    # (cmp word [rdx+2], htons port; je go: by a 32-bit offset, as the checks may be many.)
    def each(ports):
        return [x for port in ports for x in (b"\x66\x81\x7a\x02" + struct.pack("!H", port),
                                              ("near", b"\x0f\x84", "go"))]
    return [b"\x41\x83\xf8\x10", ("near", b"\x0f\x8c", other),     # cmp r8d, 16; jl
            b"\x66\x83\x3a\x02", ("near", b"\x0f\x85", "six" if v6 else other),  # AF_INET?
            *each(v4), ("near", b"\xe9", other),
            *([("at", "six"),
               b"\x66\x83\x3a\x17", ("near", b"\x0f\x85", other),   # cmp word [rdx], AF_INET6
               b"\x41\x83\xf8\x1c", ("near", b"\x0f\x8c", other),   # cmp r8d, 28; jl
               *each(v6), ("near", b"\xe9", other)] if v6 else [])]


# Returns: (the code put in connect's place, the places of its labels): a call naming one of
#   ``ports`` (port 25 alone for mail checks) of an IPv4 address, or one of ``loopback`` (ports
#   of this computer's loopback the launch serves on others) of an IPv4 or IPv6 one, stops at
#   "trap", where the debugger writes, in its frame, an address to bind the socket to at
#   [rsp+20h] (its family 0 for none), the address it connects to at [rsp+30h] (up to 28 bytes)
#   and that address's length at [rsp+4Ch]; then it binds the socket to the first (unless none)
#   and connects it to the second. Left as the stub sets them (the debugger wrote nothing), no
#   bind is made and the connect, of no address, fails. Any other call is connect's own
#   ("real", through "connect").
def connect_code(ports: tuple[int, ...] = (25,),
                 loopback: tuple[int, ...] = ()) -> tuple[bytes, dict[str, int]]:
    return _assemble(
        *_port_checks(tuple(dict.fromkeys((*ports, *loopback))), tuple(loopback), "real"),
        ("at", "go"),
        _PUSH_RBX, b"\x48\x83\xec\x50",                             # push rbx; sub rsp, 50h
        b"\x48\x89\xcb",                                            # mov rbx, rcx (the socket)
        b"\x66\xc7\x44\x24\x20\x00\x00",                            # [rsp+20h] family = 0
        b"\xc7\x44\x24\x4c\x00\x00\x00\x00",                        # [rsp+4Ch] = 0
        ("at", "trap"), _INT3,
        b"\x66\x83\x7c\x24\x20\x00", ("short", 0x74, "bound"),       # no address to bind to?
        b"\x48\x89\xd9\x48\x8d\x54\x24\x20",                        # rcx = rbx; rdx = rsp+20h
        b"\x41\xb8\x10\x00\x00\x00", ("rip", _CALL, "bind"),        # r8d = 16; call bind
        ("at", "bound"),
        b"\x48\x89\xd9\x48\x8d\x54\x24\x30",                        # rcx = rbx; rdx = rsp+30h
        b"\x44\x8b\x44\x24\x4c", ("rip", _CALL, "connect"),         # r8d = [rsp+4Ch]; call
        b"\x48\x83\xc4\x50", _POP_RBX, _RET,                        # add rsp, 50h; pop rbx; ret
        ("at", "real"), ("rip", _JUMP, "connect"),
        ("q", "connect"), ("q", "bind"))


# Returns: (the code put in getaddrinfo's place, its labels): it stops at "trap" with eax 0,
#   where the debugger may name another host (written in its frame at [rsp+20h], 40 bytes, and
#   put in rcx), then makes the call ("real"); or, when the debugger puts an error in eax,
#   returns it without the call. (Its own return either way: nothing moves the instruction
#   pointer but the program, as a shadow stack requires.)
def lookup_code() -> tuple[bytes, dict[str, int]]:
    return _assemble(
        b"\x48\x83\xec\x48\x31\xc0",                                # sub rsp, 48h; xor eax, eax
        ("at", "trap"), _INT3,
        b"\x85\xc0", ("short", 0x75, "done"),                       # test eax, eax; jnz done
        ("rip", _CALL, "real"),
        ("at", "done"), b"\x48\x83\xc4\x48", _RET,                  # add rsp, 48h; ret
        ("q", "real"))


# Returns: (the code put in gethostbyname's place, its labels): it stops at "trap" with eax 0,
#   where the debugger may name another host (written in its frame at [rsp+20h] and put in rcx:
#   the gate's address for the name, which Windows then answers itself), then makes the call
#   ("real"); or, when the debugger puts an error in eax, returns no answer (rax 0) without the
#   call, its error the thread's last.
def byname_code() -> tuple[bytes, dict[str, int]]:
    return _assemble(
        b"\x48\x83\xec\x48\x31\xc0",                                # sub rsp, 48h; xor eax, eax
        ("at", "trap"), _INT3,
        b"\x85\xc0", ("short", 0x75, "fail"),                       # test eax, eax; jnz fail
        ("rip", _CALL, "real"),
        ("short", 0xEB, "done"),                                    # jmp done
        ("at", "fail"), b"\x31\xc0",                                # xor eax, eax
        ("at", "done"), b"\x48\x83\xc4\x48", _RET,                  # add rsp, 48h; ret
        ("q", "real"))


# Returns: (the code put in GetAdaptersAddresses' place, its labels): it makes the call (its
#   fifth argument passed on from the caller's stack), keeps the list's address in its own
#   home space ([rsp+58h] at "trap"), and stops at "trap" after it, where the debugger may
#   change the list the call wrote.
def adapters_code() -> tuple[bytes, dict[str, int]]:
    return _assemble(
        b"\x4c\x89\x4c\x24\x20",                                    # mov [rsp+20h], r9
        b"\x48\x83\xec\x38",                                        # sub rsp, 38h
        b"\x48\x8b\x44\x24\x60\x48\x89\x44\x24\x20",                # [rsp+20h] = [rsp+60h]
        ("rip", _CALL, "real"),
        ("at", "trap"), _INT3,
        b"\x48\x83\xc4\x38", _RET,                                  # add rsp, 38h; ret
        ("q", "real"))


# Returns: (the code put in sendto's place, its labels): a datagram sent to port 53 of an IPv4
#   address (its sockaddr, the fifth argument, in rax) stops at "trap", where the debugger may
#   change the port it is sent to; every one is sendto's own ("real").
def send_code() -> tuple[bytes, dict[str, int]]:
    return _assemble(
        b"\x48\x8b\x44\x24\x28",                                    # mov rax, [rsp+28h] (to)
        b"\x48\x85\xc0", ("short", 0x74, "real"),                     # test rax, rax; jz
        b"\x83\x7c\x24\x30\x10", ("short", 0x7C, "real"),             # cmp dword [rsp+30h], 16; jl
        b"\x66\x83\x38\x02", ("short", 0x75, "real"),                 # cmp word [rax], AF_INET
        b"\x66\x81\x78\x02\x00\x35", ("short", 0x75, "real"),         # cmp word [rax+2], htons 53
        ("at", "trap"), _INT3,
        ("at", "real"), ("rip", _JUMP, "real_fn"),
        ("q", "real_fn"))


# Returns: (the code put in recvfrom's place, its labels): it makes the call (its fifth and
#   sixth arguments passed on from the caller's stack), keeps where the sender's address went
#   in its own frame ([rsp+30h] at "trap"), and stops at "trap" after a datagram from a port
#   (the two bytes at "port", in network order: the relay's DNS server's) was received, where
#   the debugger may change the port it says it came from.
def receive_code() -> tuple[bytes, dict[str, int]]:
    return _assemble(
        b"\x48\x83\xec\x38",                                        # sub rsp, 38h
        b"\x48\x8b\x44\x24\x60\x48\x89\x44\x24\x20",                # [rsp+20h] = from
        b"\x48\x89\x44\x24\x30",                                    # [rsp+30h] = from
        b"\x48\x8b\x44\x24\x68\x48\x89\x44\x24\x28",                # [rsp+28h] = fromlen
        ("rip", _CALL, "real"),
        b"\x83\xf8\xff", ("short", 0x74, "done"),                     # cmp eax, -1; je
        b"\x48\x8b\x4c\x24\x30",                                    # mov rcx, [rsp+30h]
        b"\x48\x85\xc9", ("short", 0x74, "done"),                     # test rcx, rcx; jz
        b"\x66\x81\x79\x02", ("at", "port"), b"\x00\x00",              # cmp word [rcx+2], port
        ("short", 0x75, "done"),
        ("at", "trap"), _INT3,
        ("at", "done"), b"\x48\x83\xc4\x38", _RET,                    # add rsp, 38h; ret
        ("q", "real"))


# Returns: (the code put in WSAIoctl's place, its labels): it makes the call (its five arguments
#   on the stack passed on from the caller's), its four in registers kept in the caller's home
#   space ([rsp+60h] to [rsp+78h] at "trap"), and stops at "trap" after a call that asked for an
#   extension's function (SIO_GET_EXTENSION_FUNCTION_POINTER) and was answered (eax 0), where
#   the debugger may hand back another (ConnectEx's stub for ConnectEx).
def ioctl_code() -> tuple[bytes, dict[str, int]]:
    return _assemble(
        b"\x48\x83\xec\x58",                                        # sub rsp, 58h
        b"\x48\x89\x4c\x24\x60\x48\x89\x54\x24\x68",                # [rsp+60h] = rcx; +68h, rdx
        b"\x4c\x89\x44\x24\x70\x4c\x89\x4c\x24\x78",                # [rsp+70h] = r8; +78h, r9
        *[b"\x48\x8b\x84\x24" + struct.pack("<i", 0x80 + 8 * i)       # its stack arguments
          + b"\x48\x89\x44\x24" + bytes([0x20 + 8 * i]) for i in range(5)],
        ("rip", _CALL, "real"),
        b"\x85\xc0", ("short", 0x75, "done"),                         # test eax, eax; jnz
        b"\x81\x7c\x24\x68" + struct.pack("<I", SIO_EXTENSION),      # cmp dword [rsp+68h], code
        ("short", 0x75, "done"),
        ("at", "trap"), _INT3,
        ("at", "done"), b"\x48\x83\xc4\x58", _RET,                    # add rsp, 58h; ret
        ("q", "real"))


# Returns: (the code ConnectEx is handed back as, its labels): a call naming one of ``ports`` of
#   an IPv4 address, or one of ``loopback`` of an IPv4 or IPv6 one, asks getsockname for the
#   port its socket is bound to (ConnectEx's socket is bound already, so it cannot be bound
#   again to an address standing for where it goes, as connect's is), at [rsp+40h], and stops
#   at "trap", where the debugger writes, at [rsp+50h], the address it connects to instead (the
#   relay's, told of that port first; or where the launch serves a loopback port), up to 28
#   bytes, and its length at [rsp+6Ch]; then ConnectEx ("real") is called with it, its other
#   arguments as they were made (left as the stub sets it, the length is 0, and ConnectEx
#   fails). Any other call is ConnectEx's own.
def connectex_code(ports: tuple[int, ...] = WEB_PORTS,
                   loopback: tuple[int, ...] = ()) -> tuple[bytes, dict[str, int]]:
    return _assemble(
        *_port_checks(tuple(dict.fromkeys((*ports, *loopback))), tuple(loopback), "own"),
        ("at", "own"), ("rip", _JUMP, "real"),
        ("at", "go"),
        b"\x48\x83\xec\x78",                                        # sub rsp, 78h
        b"\x48\x89\x8c\x24" + struct.pack("<i", 0x80),               # [rsp+80h] = rcx
        b"\x48\x89\x94\x24" + struct.pack("<i", 0x88),               # [rsp+88h] = rdx
        b"\x4c\x89\x84\x24" + struct.pack("<i", 0x90),               # [rsp+90h] = r8
        b"\x4c\x89\x8c\x24" + struct.pack("<i", 0x98),               # [rsp+98h] = r9
        b"\xc7\x44\x24\x38\x10\x00\x00\x00",                        # [rsp+38h] = 16
        b"\xc7\x44\x24\x6c\x00\x00\x00\x00",                        # [rsp+6Ch] = 0
        b"\x48\x8d\x54\x24\x40\x4c\x8d\x44\x24\x38",                # rdx = rsp+40h; r8 = rsp+38h
        ("rip", _CALL, "getsockname"),
        ("at", "trap"), _INT3,
        b"\x48\x8b\x8c\x24" + struct.pack("<i", 0x80),               # rcx = socket
        b"\x48\x8d\x54\x24\x50",                                    # rdx = rsp+50h
        b"\x44\x8b\x44\x24\x6c",                                    # r8d = [rsp+6Ch]
        b"\x4c\x8b\x8c\x24" + struct.pack("<i", 0x98),               # r9 = [rsp+98h]
        *[b"\x48\x8b\x84\x24" + struct.pack("<i", 0xA0 + 8 * i)       # its stack arguments
          + b"\x48\x89\x44\x24" + bytes([0x20 + 8 * i]) for i in range(3)],
        ("rip", _CALL, "real"),
        b"\x48\x83\xc4\x78", _RET,                                    # add rsp, 78h; ret
        ("q", "real"), ("q", "getsockname"))


# Where each stub is in a process's page of them (connect's and ConnectEx's, whose checks grow
# with the ports carried, with room for them), and how large the page is.
_STUBS = {"lookup": (0x100, lookup_code),
          "adapters": (0x200, adapters_code), "send": (0x300, send_code),
          "receive": (0x400, receive_code), "byname": (0x500, byname_code),
          "ioctl": (0x600, ioctl_code), "connect": (0x800, connect_code),
          "connectex": (0xC00, connectex_code)}
# The calls carried for mail checks, and for a program's own public web connections (its
# connects, by connect or by ConnectEx, which WSAIoctl hands out).
MAIL_KINDS = frozenset({"connect", "lookup", "adapters", "send", "receive"})
WEB_KINDS = frozenset({"connect", "lookup", "byname", "ioctl", "connectex"})
# And for connections to ports of this computer's loopback the launch serves on others.
LOOPBACK_KINDS = frozenset({"connect", "ioctl", "connectex"})
# ws2_32.dll's exports a later module's imports, and GetProcAddress, are pointed at the stubs by,
# for web and loopback connections (its export table changed in the process: harness.runtime
# .windows_mail_calls MailCalls.loaded), by the kind of each.
EXPORTED = {b"connect": "connect", b"getaddrinfo": "lookup", b"gethostbyname": "byname",
            b"WSAIoctl": "ioctl"}
# How far above ws2_32.dll its stubs' page is looked for (an export is an offset from the DLL,
# 32 bits, so its stubs must be above it, within 4 GiB), and in what steps.
_NEAR, _STEP = 1 << 31, 1 << 16
# The functions of ws2_32.dll the stubs are written with, found by their offsets in it.
_WS2_CALLS = (b"connect", b"getaddrinfo", b"gethostbyname", b"WSAIoctl", b"bind", b"getsockname")
_CODE_PAGE = 0x1000


# ------------------------------------------------------------------ what the debugger decides

# Returns: The host name a getaddrinfo call for ``node`` asks the gate for (lower case, its
#   final dot left out), or None when it is looked up as it was: no name, a numeric address,
#   "localhost", or not a host name at all.
def asked_name(node: bytes | None) -> str | None:
    if not node:
        return None
    try:
        name = node.decode("ascii").strip().rstrip(".").lower()
    except UnicodeDecodeError:
        return None
    try:
        ipaddress.ip_address(name.strip("[]").split("%", 1)[0])
        return None
    except ValueError:
        pass
    labels = name.split(".")
    if (not name or len(name) > 253 or name == "localhost" or name.endswith(".localhost")
            or not all(lb and len(lb) <= 63 and all(c.isalnum() or c in "-_" for c in lb)
                       for lb in labels)):
        return None
    return name


# Returns: The gate's public IPv4 addresses for ``name`` (a RESOLVE, as Linux's in-jail
#   resolver asks it: harness.runtime.netjail_forward), [] when it refuses or has none.
# Errors: OSError when the gate at Unix socket ``gate`` cannot be reached.
def resolve(gate: str, name: str) -> list[str]:
    from harness.runtime import winsock_unix

    with contextlib.closing(winsock_unix.unix_connect(gate, timeout=RESOLVE_WAIT)) as up:
        up.sendall(f"RESOLVE {name} HTTP/1.1\r\n\r\n".encode("ascii"))
        got = b""
        while True:
            chunk = up.recv(4096)
            if not chunk:
                break
            got += chunk
    head, _, body = got.partition(b"\r\n\r\n")
    if not head.startswith(b"HTTP/1.1 200"):
        return []
    try:
        found = json.loads(body or b"[]")
    except ValueError:
        return []
    out = []
    for a in found if isinstance(found, list) else ():
        with contextlib.suppress(ValueError, TypeError):
            if ipaddress.ip_address(a).version == 4:
                out.append(str(a))
    return out


# Returns: ``ip`` and ``port`` as a sockaddr_in.
def sockaddr(ip: str, port: int) -> bytes:
    return struct.pack("<H", _AF_INET) + struct.pack("!H", port) + socket.inet_aton(ip) + b"\0" * 8


# Points the list of network adapters GetAdaptersAddresses wrote at ``first`` (``read`` and
#   ``write`` reach the memory it is in) at the one DNS server ``server`` (the address of an
#   IP_ADAPTER_DNS_SERVER_ADDRESS naming the jail's mail relay): the first adapter that is up
#   (else the first, made up) names it alone, and no other names any. hickory reads only the
#   servers of adapters that are up.
def one_dns_server(read: Callable[[int, int], bytes], write: Callable[[int, bytes], None],
                   first: int, server: int) -> None:
    adapters, at = [], first
    while at and len(adapters) < _MAX_ADAPTERS:
        adapters.append(at)
        at = struct.unpack("<Q", read(at + _NEXT, 8))[0]
    if not adapters:
        return
    up = next((a for a in adapters if struct.unpack("<I", read(a + _OPER, 4))[0] == 1),
              adapters[0])
    for a in adapters:
        write(a + _DNS, struct.pack("<Q", server if a == up else 0))
    write(up + _OPER, struct.pack("<I", 1))


# ------------------------------------------------------------------ a process's memory

# Returns: ``n`` bytes at ``at`` in the process ``handle``.
# Errors: OSError when Windows refuses.
def _read(handle, at: int, n: int) -> bytes:
    k, _nt = _api()
    buf = ctypes.create_string_buffer(n)
    got = ctypes.c_size_t()
    if not k.ReadProcessMemory(handle, at, buf, n, ctypes.byref(got)) or got.value != n:
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.raw


# Writes ``data`` at ``at`` in the process ``handle`` (memory it may already write).
# Errors: OSError when Windows refuses.
def _poke(handle, at: int, data: bytes) -> None:
    k = windows_ntdll_calls._api()
    if not k.WriteProcessMemory(handle, at, data, len(data), None):
        raise ctypes.WinError(ctypes.get_last_error())


# Returns: The NUL-ended string at ``at`` in the process ``handle`` (at most ``most`` bytes;
#   None for a longer one).
def _string(handle, at: int, most: int = 256) -> bytes | None:
    out = b""
    while len(out) <= most:
        chunk = _read(handle, at + len(out), 64 - (at + len(out)) % 64)
        if b"\0" in chunk:
            return out + chunk[:chunk.index(b"\0")]
        out += chunk
    return None


# Returns: {ordinal: name} of what the DLL ``dll`` (one of this Windows') exports by name, read
#   from this process's own copy of it (the same file as every process's).
# Errors: OSError when it cannot be loaded.
def export_names(dll: str) -> dict[int, bytes]:
    k, _nt = _api()
    module = k.LoadLibraryW(dll)
    if not module:
        raise ctypes.WinError(ctypes.get_last_error())

    def at(offset: int, n: int) -> bytes:
        return ctypes.string_at(module + offset, n)

    nt = struct.unpack("<I", at(0x3C, 4))[0]
    table = struct.unpack("<I", at(nt + 0x88, 4))[0]
    base, _count, names, _fns, name_at, ordinal_at = struct.unpack("<IIIIII", at(table + 0x10, 24))
    out = {}
    for i in range(names):
        where = struct.unpack("<I", at(name_at + 4 * i, 4))[0]
        index = struct.unpack("<H", at(ordinal_at + 2 * i, 2))[0]
        out[base + index] = ctypes.string_at(module + where)
    return out


# Returns: {(its DLL's name, in lower case; the function's name): the address of its entry in
#   the import table} of the program image at ``base`` in the process ``handle`` (a 64-bit
#   one), for the calls CALLS names, imported by name or by ordinal (curl's from ws2_32.dll);
#   none for an image that is not a 64-bit one.
# Errors: OSError when its headers cannot be read.
def imports(handle, base: int) -> dict[tuple[str, bytes], int]:
    if _read(handle, base, 2) != b"MZ":
        raise OSError("not a program image")
    nt = base + struct.unpack("<I", _read(handle, base + 0x3C, 4))[0]
    head = _read(handle, nt, 0x108)
    if head[:4] != b"PE\0\0" or struct.unpack_from("<H", head, 0x18)[0] != 0x20B:
        return {}
    table, size = struct.unpack_from("<II", head, 0x90)
    wanted = {dll for dll, _fn in CALLS}
    out: dict[tuple[str, bytes], int] = {}
    ordinals: dict[str, dict[int, bytes]] = {}
    at = base + table
    for _ in range(max(size // 20, 0) or 4096):
        names, _stamp, _chain, name, iat = struct.unpack("<IIIII", _read(handle, at, 20))
        at += 20
        if not name:
            break
        dll = (_string(handle, base + name) or b"").decode("ascii", "replace").lower()
        if dll not in wanted or not names:
            continue
        for i in range(65536):
            thunk = struct.unpack("<Q", _read(handle, base + names + 8 * i, 8))[0]
            if not thunk:
                break
            if thunk >> 63:
                if dll not in ordinals:
                    ordinals[dll] = export_names(dll)
                fn = ordinals[dll].get(thunk & 0xFFFF, b"")
            else:
                fn = _string(handle, base + (thunk & 0x7FFFFFFF) + 2) or b""
            if (dll, fn) in CALLS:
                out[(dll, fn)] = base + iat + 8 * i
    return out


# Returns: {name: its offset in ws2_32.dll} for ``names``, from this process's own copy (the same
#   file as every process's of this Windows).
# Errors: OSError when it cannot be loaded.
def _ws2_offsets(*names: bytes) -> dict[bytes, int]:
    k, _nt = _api()
    module = k.LoadLibraryW("ws2_32.dll")
    if not module:
        raise ctypes.WinError(ctypes.get_last_error())
    out = {}
    for n in names:
        at = k.GetProcAddress(module, n)
        if not at:
            raise ctypes.WinError(ctypes.get_last_error())
        out[n] = at - module
    return out


# A thread's registers, held while the debugger reads and changes them.
class _Context:

    def __init__(self, thread) -> None:
        k, _nt = _api()
        self.thread = thread
        self._raw = ctypes.create_string_buffer(_CONTEXT_SIZE + 16)
        self.at = (ctypes.addressof(self._raw) + 15) & ~15
        ctypes.c_uint32.from_address(self.at + _FLAGS).value = _CONTEXT_FULL
        if not k.GetThreadContext(thread, self.at):
            raise ctypes.WinError(ctypes.get_last_error())

    def __getitem__(self, where: int) -> int:
        return ctypes.c_uint64.from_address(self.at + where).value

    def __setitem__(self, where: int, value: int) -> None:
        ctypes.c_uint64.from_address(self.at + where).value = value

    # Gives the thread its registers as changed here.
    # Errors: OSError when Windows refuses.
    def save(self) -> None:
        k, _nt = _api()
        if not k.SetThreadContext(self.thread, self.at):
            raise ctypes.WinError(ctypes.get_last_error())


# One process of the jail, as carried: its handle, where its program image is, the 64-bit
# modules loaded into it so far by where each is, its stubs' page, and where each stub's
# breakpoint is.
class _Process:

    def __init__(self, handle, base: int) -> None:
        self.handle = handle
        self.base = base
        self.patched = False
        self.modules: list[int] = []
        # Where its ws2_32.dll is, once its exports point at the stubs (0: not yet).
        self.ws2 = 0
        self.page = 0
        # (Its ConnectEx stub, where the stub keeps ConnectEx's own address), once written.
        self.connectex: tuple[int, int] | None = None
        # {the address of a stub's breakpoint: what it is}; the DNS server its adapters name.
        self.traps: dict[int, str] = {}
        self.server = 0


# The carried calls of one launch's processes (harness.runtime.windows_exec_guard calls each
# method from its debug loop): its relay at ``relay`` (address, port; for mail checks its DNS
# server at ``dns``, an address of the container's loopback: TCP port 53, UDP port
# ``dns_port``), the gate's Unix socket ``gate``, and ``tell``, which gives the relay a line.
# ``mail``: its programs' mail checks are carried (MAIL_KINDS: MX look-ups, port 25);
# ``web``: their own connections to the public web (WEB_KINDS: a name's look-up, by
# getaddrinfo or gethostbyname, answered by the gate, and a connection to one of ``web_ports``
# made through the relay, which the gate allows by its rules for the public web and records), for
# a program that takes no proxy setting (SteamCMD). Its web calls are carried in every module of
# a process, not its program alone: the calls of the program and of what it loaded before it ran
# in their import tables, and ws2_32.dll's own exports pointed at the stubs, so every module it
# loads later (SteamCMD's steamclient64.dll), and every call it finds by name, takes them too.
# ``loopback``: {a port of this computer's loopback: the port of the container's own the launch
# serves it on} (plan "loopback"): a connection to 127.0.0.1 or ::1 on one of those ports, by
# connect or ConnectEx, is made to the same address on the port it is served on, in every module
# of a process as the web's are; nothing else of it is carried for it.
# Errors: ValueError for a port that is not one, or more than MAX_LOOPBACK of them.
class MailCalls:

    def __init__(self, dns: str, relay: tuple[str, int], gate: str,
                 tell: Callable[[str], None], dns_port: int = 53, *, mail: bool = True,
                 web: bool = False, web_ports: tuple[int, ...] = WEB_PORTS,
                 loopback: dict[int, int] | None = None) -> None:
        self.dns = dns
        self.dns_port = dns_port
        self.relay = relay
        self.gate = gate
        self.tell = tell
        self.mail = mail
        self.web = web
        self.loopback = {int(p): int(q) for p, q in (loopback or {}).items()}
        if len(self.loopback) > MAX_LOOPBACK or not all(
                0 < p < 65536 and 0 < q < 65536 for p, q in self.loopback.items()):
            raise ValueError(f"the loopback ports to carry are not ports, or more than "
                             f"{MAX_LOOPBACK}: {self.loopback}")
        # Whether its calls are carried in every module of a process (ws2_32.dll's exports
        # pointed at the stubs), not its program's import table alone.
        self.everywhere = web or bool(self.loopback)
        self.kinds = (MAIL_KINDS if mail else frozenset()) | (WEB_KINDS if web else frozenset()) \
            | (LOOPBACK_KINDS if self.loopback else frozenset())
        self.ports = (*((25,) if mail else ()), *(tuple(web_ports) if web else ()))
        self._procs: dict[int, _Process] = {}
        self._from: dict[tuple[str, int], str] = {}
        # {an address the gate gave: the name it was asked for}, the latest of each.
        self._names: dict[str, str] = {}
        self._lock = threading.Lock()

    # Takes the start of process ``pid`` (``handle`` its debug event's handle, ``base`` where
    # its program image is).
    def started(self, pid: int, handle, base: int) -> None:
        self._procs[int(pid)] = _Process(handle, int(base or 0))

    # Takes the end of process ``pid``.
    def ended(self, pid: int) -> None:
        self._procs.pop(int(pid), None)

    # Takes a module loaded into process ``pid`` at ``base`` (its debug event): kept, for the
    # loader's breakpoint; once the program runs, a ws2_32.dll it loads has its exports pointed
    # at the stubs at once (``_exports``), before any module bound to it.
    def loaded(self, pid: int, base: int) -> None:
        proc = self._procs.get(int(pid))
        if proc is None or not base or not self.everywhere:
            return
        proc.modules.append(int(base))
        if proc.patched and not proc.ws2:
            try:
                if _is_ws2(proc.handle, int(base)):
                    self._exports(proc, int(base))
            except OSError as exc:
                import sys

                print(f"haskap: a program of the jail could not be given its way out: {exc}",
                      file=sys.stderr)

    # Answers a breakpoint of thread ``tid`` of process ``pid`` at ``address``: the loader's
    # first (its calls are put right then) or one of its stubs'.
    # Returns: Whether it was one of those (the debug loop goes on with it as handled).
    def trap(self, pid: int, tid: int, address: int) -> bool:
        proc = self._procs.get(int(pid))
        if proc is None:
            return False
        if not proc.patched:
            proc.patched = True
            try:
                self._patch(proc)
            except OSError as exc:
                import sys

                print(f"haskap: a program of the jail could not be given its "
                      f"{'way out' if self.everywhere else 'mail checks'}: {exc}",
                      file=sys.stderr)
            return True
        kind = proc.traps.get(int(address or 0))
        if kind is None:
            return False
        k, _nt = _api()
        thread = k.OpenThread(_THREAD_RIGHTS, False, int(tid))
        if not thread:
            return False
        held = None
        try:
            # (Its instruction pointer is left as it is: the thread goes on past the breakpoint,
            # as from the loader's, and nothing but the program moves it, as a shadow stack
            # requires.)
            ctx = _Context(thread)
            if kind == "connect":
                self._connect(proc, ctx)
            elif kind == "ioctl":
                self._ioctl(proc, ctx)
            elif kind == "connectex":
                self._connectex(proc, ctx)
            elif kind in ("send", "receive"):
                self._datagram(proc, ctx, kind)
            elif kind == "adapters":
                self._adapters(proc, ctx)
            else:
                held = asked_name(_string(proc.handle, ctx[_RCX]) if ctx[_RCX] else None)
            ctx.save()
            if held is not None:
                # Looked up on a thread of its own while this thread is held: the rest of the
                # program runs on meanwhile.
                if k.SuspendThread(thread) == 0xFFFFFFFF:
                    raise ctypes.WinError(ctypes.get_last_error())
                threading.Thread(target=self._answer, args=(proc, thread, held, kind),
                                 name="carried-lookup", daemon=True).start()
        except OSError:
            held = None
        finally:
            if held is None:
                k.CloseHandle(thread)
        return True

    # Points the program's import table at its stubs (in a page of its own) for each call it
    # imports that is carried (``kinds``); for web and loopback connections, ws2_32.dll's
    # exports too, when it is loaded already.
    # Errors: OSError when Windows refuses, or the table is not as Haskap knows it.
    def _patch(self, proc: _Process) -> None:
        if not proc.base:
            return
        slots = {key: at for key, at in imports(proc.handle, proc.base).items()
                 if CALLS[key] in self.kinds}
        ws2_at = 0
        if self.everywhere:
            ws2_at = next((b for b in proc.modules if _is_ws2(proc.handle, b)), 0)
        if not slots and not ws2_at:
            return
        now = {CALLS[key]: struct.unpack("<Q", _read(proc.handle, at, 8))[0]
               for key, at in slots.items()}
        offsets = _ws2_offsets(*_WS2_CALLS)
        # Where ws2_32.dll is in the process, by the calls into it.
        ws2 = {now[k] - offsets[n] for k, n in (("connect", b"connect"),
                                                 ("lookup", b"getaddrinfo"),
                                                 ("byname", b"gethostbyname"),
                                                 ("ioctl", b"WSAIoctl")) if k in now}
        if ws2_at:
            ws2.add(ws2_at)
        if len(ws2) > 1:
            raise OSError("its calls into ws2_32.dll are not ws2_32.dll's own")
        if slots:
            self._stubs(proc, next(iter(ws2)) if ws2 else 0, offsets, now)
            for key, slot in slots.items():
                windows_ntdll_calls._write(proc.handle, slot,
                                           struct.pack("<Q", proc.page + _STUBS[CALLS[key]][0]))
        if ws2_at:
            self._exports(proc, ws2_at)

    # Writes the process's page of stubs (once): one for each kind carried, each calling
    # through to ``now``'s address for it, else to its function in ws2_32.dll at ``ws2``
    # (``offsets``); near ws2_32.dll where its exports will be pointed at them.
    # Errors: OSError when Windows refuses.
    def _stubs(self, proc: _Process, ws2: int, offsets: dict[bytes, int],
               now: dict[str, int] | None = None) -> None:
        if proc.page:
            return
        k, _nt = _api()
        page = 0
        if self.everywhere and ws2:
            for at in range(ws2 + _STEP * 256, ws2 + _NEAR, _STEP):
                page = k.VirtualAllocEx(proc.handle, at, _CODE_PAGE * 2, _MEM_COMMIT_RESERVE,
                                        _PAGE_READWRITE) or 0
                if page:
                    break
        if not page:
            page = k.VirtualAllocEx(proc.handle, None, _CODE_PAGE * 2, _MEM_COMMIT_RESERVE,
                                    _PAGE_READWRITE) or 0
        if not page:
            raise ctypes.WinError(ctypes.get_last_error())
        # The one DNS server its adapters name (one_dns_server), in the page after its stubs:
        # an IP_ADAPTER_DNS_SERVER_ADDRESS, its sockaddr after it.
        proc.server = page + _CODE_PAGE
        if self.mail:
            _poke(proc.handle, proc.server, struct.pack("<IIQQi4x", 0x20, 0, 0,
                                                        proc.server + 0x20, 16)
                  + sockaddr(self.dns, 53))
        names = {"connect": b"connect", "lookup": b"getaddrinfo", "byname": b"gethostbyname",
                 "ioctl": b"WSAIoctl"}
        body = bytearray(_CODE_PAGE)
        loop = tuple(sorted(self.loopback))
        for kind in sorted(self.kinds):
            real = (now or {}).get(kind) or (ws2 + offsets[names[kind]]
                                             if ws2 and kind in names else 0)
            if kind == "connectex":
                # (ConnectEx itself is known only once WSAIoctl hands it out: _ioctl.)
                if not ws2:
                    continue
                code, places = connectex_code(tuple(p for p in self.ports if p != 25), loop)
                code = bytearray(code)
                struct.pack_into("<Q", code, places["getsockname"], ws2 + offsets[b"getsockname"])
                at = _STUBS[kind][0]
                _fits(kind, code)
                body[at:at + len(code)] = code
                proc.traps[page + at + places["trap"]] = kind
                proc.connectex = (page + at, page + at + places["real"])
                continue
            if not real:
                continue
            at, make = _STUBS[kind]
            code, places = make(self.ports, loop) if kind == "connect" else make()
            code = bytearray(code)
            pointers = {"connect": real, "bind": ws2 + offsets[b"bind"]} \
                if kind == "connect" else {"real_fn" if kind == "send" else "real": real}
            for label, value in pointers.items():
                struct.pack_into("<Q", code, places[label], value)
            if kind == "receive":
                struct.pack_into("!H", code, places["port"], self.dns_port)
            _fits(kind, code)
            body[at:at + len(code)] = code
            proc.traps[page + at + places["trap"]] = kind
        windows_ntdll_calls._write(proc.handle, page, bytes(body), _PAGE_EXECUTE_READ)
        proc.page = page

    # Points the exports of ws2_32.dll, at ``base`` in the process, for the calls carried
    # (EXPORTED) at its stubs: every module bound to it later, and every call found by name,
    # takes them. (An export is an offset from the DLL: its stubs are in a page above it.)
    # Errors: OSError when Windows refuses, or its exports are not as Haskap knows them.
    def _exports(self, proc: _Process, base: int) -> None:
        offsets = _ws2_offsets(*_WS2_CALLS)
        self._stubs(proc, base, offsets)
        if not base < proc.page < base + (1 << 32) - _CODE_PAGE:
            raise OSError("no page for its stubs was free near ws2_32.dll")
        table, count = _export_table(proc.handle, base)
        found = _read(proc.handle, table, 4 * count)
        for name, kind in EXPORTED.items():
            if kind not in self.kinds:
                continue
            rva = struct.pack("<I", offsets[name])
            i = next((j for j in range(count) if found[4 * j:4 * j + 4] == rva), None)
            if i is None:
                raise OSError(f"ws2_32.dll's export {name.decode()} is not where it is here")
            windows_ntdll_calls._write(proc.handle, table + 4 * i,
                                       struct.pack("<I", proc.page + _STUBS[kind][0] - base))
        proc.ws2 = base

    # A connect its stub stopped for (its sockaddr at rdx): to a loopback port the launch serves
    # on another, made to that one (``served``); to one of its ports of an IPv4 address, made
    # from the address of the container's loopback that stands for it, to the relay, which is
    # told of it first; any other (another address on a loopback port), as it was asked.
    def _connect(self, proc: _Process, ctx: _Context) -> None:
        given = _asked(proc.handle, ctx[_RDX])
        moved = self.served(given)
        if moved is not None:
            bind, to = b"\0" * 16, moved
        elif given[:2] == struct.pack("<H", _AF_INET) and \
                struct.unpack("!H", given[2:4])[0] in self.ports:
            port, raw = struct.unpack("!H4s", given[2:8])
            bind, to = sockaddr(self._source(socket.inet_ntoa(raw), port), 0), \
                sockaddr(*self.relay)
        else:
            bind, to = b"\0" * 16, given
        _poke(proc.handle, ctx[_RSP] + 0x20,
              bind + to.ljust(28, b"\0") + struct.pack("<I", len(to)))

    # Returns: The address a connection to ``given`` (a sockaddr_in or sockaddr_in6) is made to
    #   instead: 127.0.0.1 or ::1 on the port the launch serves its port on (``loopback``), all
    #   else of it as it was; None for any other address or port.
    def served(self, given: bytes) -> bytes | None:
        if len(given) < 16:
            return None
        family, port = struct.unpack("<H", given[:2])[0], struct.unpack("!H", given[2:4])[0]
        to = self.loopback.get(port)
        if to is None:
            return None
        if family == _AF_INET and given[4:8] == b"\x7f\0\0\x01":
            return given[:2] + struct.pack("!H", to) + given[4:16]
        if family == _AF_INET6 and len(given) >= 28 and given[8:24] == _IPV6_LOOPBACK:
            return given[:2] + struct.pack("!H", to) + given[4:28]
        return None

    # After WSAIoctl handed out an extension's function (the call's arguments kept in the
    # caller's home space): when it was ConnectEx, its stub is handed out instead, calling
    # through to it.
    def _ioctl(self, proc: _Process, ctx: _Context) -> None:
        if not proc.connectex:
            return
        frame = ctx[_RSP]
        given, size, out = struct.unpack("<QQQ", _read(proc.handle, frame + 0x70, 24))
        if (size & 0xFFFFFFFF) < 16 or not given or not out \
                or _read(proc.handle, given, 16) != WSAID_CONNECTEX:
            return
        real = struct.unpack("<Q", _read(proc.handle, out, 8))[0]
        stub, slot = proc.connectex
        if not real or real == stub:
            return
        windows_ntdll_calls._write(proc.handle, slot, struct.pack("<Q", real))
        _poke(proc.handle, out, struct.pack("<Q", stub))

    # A ConnectEx its stub stopped for (its sockaddr kept at [rsp+88h], the port its socket is
    # bound to at [rsp+42h], getsockname's): to a loopback port the launch serves on another,
    # made to that one (``served``); to one of its ports of an IPv4 address, made to the relay,
    # told first where a connection from that port goes; as it was asked when the port is not
    # known, and for any other (another address on a loopback port).
    def _connectex(self, proc: _Process, ctx: _Context) -> None:
        frame = ctx[_RSP]
        given = _asked(proc.handle, struct.unpack("<Q", _read(proc.handle, frame + 0x88, 8))[0])
        to = self.served(given) or given
        local = _read(proc.handle, frame + 0x40, 4)
        own = struct.unpack("!H", local[2:4])[0] if ctx[_RAX] & 0xFFFFFFFF == 0 else 0
        if to is given and own and given[:2] == struct.pack("<H", _AF_INET) and \
                struct.unpack("!H", given[2:4])[0] in self.ports:
            port, raw = struct.unpack("!H4s", given[2:8])
            address = socket.inet_ntoa(raw)
            with self._lock:
                name = self._names.get(address, "-")
            with contextlib.suppress(OSError):
                self.tell(f"port {own} {address} {port} {name}\n")
            to = sockaddr(*self.relay)
        _poke(proc.handle, frame + 0x50, to.ljust(28, b"\0") + struct.pack("<I", len(to)))

    # A datagram to or from the relay's DNS server: one sent to its port 53 (its sockaddr at
    # rax, at sendto's "trap") is sent to its UDP port instead, and one received from there
    # (its sockaddr kept at [rsp+30h], at recvfrom's) is said to be from port 53.
    def _datagram(self, proc: _Process, ctx: _Context, kind: str) -> None:
        at = ctx[_RAX] if kind == "send" else struct.unpack(
            "<Q", _read(proc.handle, ctx[_RSP] + 0x30, 8))[0]
        family, port, ip = struct.unpack("<H2s4s", _read(proc.handle, at, 8))
        if family != _AF_INET or socket.inet_ntoa(ip) != self.dns:
            return
        if kind == "send" and port == struct.pack("!H", 53):
            _poke(proc.handle, at + 2, struct.pack("!H", self.dns_port))
        elif kind == "receive" and port == struct.pack("!H", self.dns_port):
            _poke(proc.handle, at + 2, struct.pack("!H", 53))

    # Returns: The address of the container's loopback a connection to port ``port`` of ``to``
    #   is made from (the same each time), the relay told of it the first time: "map FROM TO"
    #   for port 25, "map FROM TO PORT NAME" for another (NAME the one the gate gave ``to`` for,
    #   "-" for none).
    def _source(self, to: str, port: int = 25) -> str:
        with self._lock:
            source = self._from.get((to, port))
            if source is None:
                n = len(self._from)
                high, low = divmod(n % (254 * 256), 254)
                source = f"{FROM_RANGE[0]}.{FROM_RANGE[1]}.{high}.{low + 1}"
                self._from[(to, port)] = source
                fresh = True
            else:
                fresh = False
            name = self._names.get(to, "-")
        if fresh:
            with contextlib.suppress(OSError):
                self.tell(f"map {source} {to}\n" if port == 25
                          else f"map {source} {to} {port} {name}\n")
        return source

    # After GetAdaptersAddresses: on success (eax 0), its list names the relay's DNS server
    # alone (one_dns_server).
    def _adapters(self, proc: _Process, ctx: _Context) -> None:
        if ctx[_RAX] & 0xFFFFFFFF:
            return
        first = struct.unpack("<Q", _read(proc.handle, ctx[_RSP] + 0x58, 8))[0]
        one_dns_server(lambda at, n: _read(proc.handle, at, n),
                       lambda at, data: _poke(proc.handle, at, data), first, proc.server)

    # Asks the gate for ``name`` (a getaddrinfo or gethostbyname call's host, ``kind`` "lookup"
    # or "byname", held at its stub's breakpoint), then lets the held ``thread`` go on: into
    # the call for the first address the gate gave, or out of it with its error (in eax and its
    # last error) when there is none.
    def _answer(self, proc: _Process, thread, name: str, kind: str = "lookup") -> None:
        k, _nt = _api()
        try:
            try:
                found = resolve(self.gate, name)
                code = 0 if found else NOT_FOUND
            except OSError:
                found, code = [], TRY_AGAIN
            if found:
                with self._lock:
                    self._names[found[0]] = name
            with contextlib.suppress(OSError):
                ctx = _Context(thread)
                frame = ctx[_RSP]
                if found:
                    _poke(proc.handle, frame + 0x20, found[0].encode("ascii") + b"\0")
                    ctx[_RCX] = frame + 0x20
                else:
                    self._last_error(proc, thread, code)
                    ctx[_RAX] = code
                ctx.save()
        finally:
            k.ResumeThread(thread)
            k.CloseHandle(thread)

    # Sets the last error of ``thread`` (in its TEB) to ``code``, as WSASetLastError does.
    @staticmethod
    def _last_error(proc: _Process, thread, code: int) -> None:
        _k, nt = _api()
        info = ctypes.create_string_buffer(0x30)
        if nt.NtQueryInformationThread(thread, 0, info, 0x30, None) == 0:
            teb = struct.unpack_from("<Q", info.raw, 8)[0]
            _poke(proc.handle, teb + _TEB_LAST_ERROR, struct.pack("<I", code))


# Returns: The address a connect or ConnectEx call names at ``at`` in the process ``handle``: a
#   sockaddr_in6's 28 bytes for an IPv6 one, else 16 (its stub let only these through).
def _asked(handle, at: int) -> bytes:
    family = struct.unpack("<H", _read(handle, at, 2))[0]
    return _read(handle, at, 28 if family == _AF_INET6 else 16)


# Checks that the code of the stub ``kind`` fits in its place in the page (_STUBS).
# Errors: OSError when it does not (too many ports carried).
def _fits(kind: str, code: bytes) -> None:
    at = _STUBS[kind][0]
    after = min([o for o, _m in _STUBS.values() if o > at] + [_CODE_PAGE])
    if len(code) > after - at:
        raise OSError(f"its {kind} stub does not fit its place: too many ports carried")


# Returns: The name a 64-bit DLL at ``base`` in the process ``handle`` exports under (its
#   export directory's, in lower case: "ws2_32.dll"), "" for an image with none or not a 64-bit
#   one.
# Errors: OSError when its headers cannot be read.
def _module_name(handle, base: int) -> str:
    nt = base + struct.unpack("<I", _read(handle, base + 0x3C, 4))[0]
    head = _read(handle, nt, 0x90)
    if head[:4] != b"PE\0\0" or struct.unpack_from("<H", head, 0x18)[0] != 0x20B:
        return ""
    table = struct.unpack_from("<I", head, 0x88)[0]
    if not table:
        return ""
    name = struct.unpack("<I", _read(handle, base + table + 0x0C, 4))[0]
    return (_string(handle, base + name) or b"").decode("ascii", "replace").lower()


# Returns: Whether the module at ``base`` in the process ``handle`` is the 64-bit ws2_32.dll
#   (False for one whose headers cannot be read).
def _is_ws2(handle, base: int) -> bool:
    try:
        return _module_name(handle, base) == "ws2_32.dll"
    except OSError:
        return False


# Returns: (where the table of exported functions' offsets of the 64-bit DLL at ``base`` in the
#   process ``handle`` is, how many it holds).
# Errors: OSError when its headers cannot be read, or it exports nothing.
def _export_table(handle, base: int) -> tuple[int, int]:
    nt = base + struct.unpack("<I", _read(handle, base + 0x3C, 4))[0]
    table = struct.unpack("<I", _read(handle, nt + 0x88, 4))[0]
    if not table:
        raise OSError("the DLL exports nothing")
    _base, count, _names, functions = struct.unpack("<IIII", _read(handle, base + table + 0x10, 16))
    return base + functions, count
