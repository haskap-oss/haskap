# harness/runtime/windows_terminal.py
# Purpose: A terminal for one program of a Windows jail, where Linux has a pseudo-terminal: a
#   Windows pseudoconsole the launcher makes and starts the program on, what it prints passed to
#   the launcher's own output and what the launcher is sent typed into it (Terminal). Run as a
#   program in the jail (`windows_terminal.py PROGRAM ARGS...`), it turns the console's echo off
#   and runs PROGRAM there, so an answer is never shown in what it prints, as the Linux
#   pseudo-terminal's is. What a pseudoconsole sends is a screen's drawing; Words makes the
#   lines it shows of it. Program starts a program on a pseudoconsole of its own from any
#   process, as subprocess starts one on pipes.
# Used by: harness.runtime.windows_launch (Terminal), harness.runtime.windows_jail (the program
#   it starts), harness.entries.vendor_signin_session (Words), harness.extract.responses_agent
#   (Program; staged beside it into its jail, harness.host.extracted),
#   tests/native_runtime/test_windows_terminal.py. Standard library only.

from __future__ import annotations

import codecs
import ctypes
import os
import re
import subprocess
import sys
import threading

# The console's size: wide, so a sign-in's web address is never broken over two lines.
COLUMNS, ROWS = 400, 100
STD_INPUT_HANDLE = -10
ENABLE_ECHO_INPUT = 0x0004
# A whole control sequence: CSI (its parameters and its last letter), OSC, or a short one.
_CONTROL = re.compile(r"\x1b\[([0-?]*)[ -/]*([@-~])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
                      r"|\x1b[()][A-Z0-9]|\x1b[=>78DEHMc]")


class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


# Returns: kernel32, with the calls used here declared.
def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, pointer = ctypes.c_void_p, ctypes.c_void_p
    k.CreatePseudoConsole.argtypes = [COORD, handle, handle, ctypes.c_ulong, pointer]
    k.CreatePseudoConsole.restype = ctypes.c_long
    k.ClosePseudoConsole.argtypes = [handle]
    k.ClosePseudoConsole.restype = None
    k.GetStdHandle.argtypes = [ctypes.c_ulong]
    k.GetStdHandle.restype = handle
    k.GetConsoleMode.argtypes = [handle, pointer]
    k.SetConsoleMode.argtypes = [handle, ctypes.c_ulong]
    return k


# A pseudoconsole: ``handle`` is what the program is started on (windows_sandbox.start's
# ``console``). What is printed there is written to file descriptor ``out`` and what comes from
# file descriptor ``typed`` is typed into it, each on a thread of its own.
class Terminal:
    # Errors: OSError when Windows cannot make one.
    def __init__(self, typed: int = 0, out: int = 1):
        import msvcrt

        self._api = _kernel32()
        read_in, self._type = os.pipe()
        self._shown, write_out = os.pipe()
        made = ctypes.c_void_p()
        try:
            code = self._api.CreatePseudoConsole(
                COORD(COLUMNS, ROWS), msvcrt.get_osfhandle(read_in),
                msvcrt.get_osfhandle(write_out), 0, ctypes.byref(made))
        finally:
            # (The pseudoconsole keeps its own copies.)
            os.close(read_in)
            os.close(write_out)
        if code < 0:
            os.close(self._type)
            os.close(self._shown)
            raise OSError(f"Windows could not make a terminal (0x{code & 0xFFFFFFFF:08x})")
        self.handle = made.value
        self._printing = threading.Thread(target=_pass, args=(self._shown, out), daemon=True)
        self._printing.start()
        threading.Thread(target=_pass, args=(typed, self._type), daemon=True).start()

    # Ends the terminal once its program has ended: what it printed last is passed on first.
    def close(self) -> None:
        if self.handle is None:
            return
        handle, self.handle = self.handle, None
        self._api.ClosePseudoConsole(handle)
        self._printing.join(5)


class _StartupInfo(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("lpReserved", ctypes.c_wchar_p),
                ("lpDesktop", ctypes.c_wchar_p), ("lpTitle", ctypes.c_wchar_p),
                ("dwX", ctypes.c_ulong), ("dwY", ctypes.c_ulong), ("dwXSize", ctypes.c_ulong),
                ("dwYSize", ctypes.c_ulong), ("dwXCountChars", ctypes.c_ulong),
                ("dwYCountChars", ctypes.c_ulong), ("dwFillAttribute", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("wShowWindow", ctypes.c_ushort),
                ("cbReserved2", ctypes.c_ushort), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", ctypes.c_void_p), ("hStdOutput", ctypes.c_void_p),
                ("hStdError", ctypes.c_void_p), ("lpAttributeList", ctypes.c_void_p)]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [("hProcess", ctypes.c_void_p), ("hThread", ctypes.c_void_p),
                ("dwProcessId", ctypes.c_ulong), ("dwThreadId", ctypes.c_ulong)]


# ``argv`` started in ``cwd`` with the environment ``env`` on a pseudoconsole of its own,
# ``columns`` by ``rows``: ``shown`` is the file descriptor its screen is read from (it ends once
# the program has), ``typed`` the one its keys are written to; pid, returncode, wait and kill as
# a subprocess.Popen's.
class Program:
    # Errors: OSError when Windows cannot make the terminal or start the program.
    def __init__(self, argv: list[str], *, cwd: str, env: dict[str, str], columns: int = 80,
                 rows: int = 24):
        import msvcrt

        self._api = k = _kernel32()
        pointer = ctypes.c_void_p
        k.InitializeProcThreadAttributeList.argtypes = [pointer, ctypes.c_ulong, ctypes.c_ulong,
                                                        ctypes.POINTER(ctypes.c_size_t)]
        k.UpdateProcThreadAttribute.argtypes = [pointer, ctypes.c_ulong, ctypes.c_size_t, pointer,
                                                ctypes.c_size_t, pointer, pointer]
        k.DeleteProcThreadAttributeList.argtypes = [pointer]
        k.DeleteProcThreadAttributeList.restype = None
        k.CreateProcessW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, pointer, pointer,
                                     ctypes.c_int, ctypes.c_ulong, pointer, ctypes.c_wchar_p,
                                     pointer, pointer]
        k.WaitForSingleObject.argtypes = [pointer, ctypes.c_ulong]
        k.WaitForSingleObject.restype = ctypes.c_ulong
        k.GetExitCodeProcess.argtypes = [pointer, pointer]
        k.TerminateProcess.argtypes = [pointer, ctypes.c_uint]
        k.CloseHandle.argtypes = [pointer]
        self.returncode: int | None = None
        read_in, self.typed = os.pipe()
        self.shown, write_out = os.pipe()
        console = ctypes.c_void_p()
        try:
            # PSEUDOCONSOLE_RESIZE_QUIRK, as the pinned Codex makes its own.
            code = k.CreatePseudoConsole(COORD(columns, rows), msvcrt.get_osfhandle(read_in),
                                         msvcrt.get_osfhandle(write_out), 2,
                                         ctypes.byref(console))
        finally:
            os.close(read_in)
            os.close(write_out)
        if code < 0:
            os.close(self.typed)
            os.close(self.shown)
            raise OSError(f"Windows could not make a terminal (0x{code & 0xFFFFFFFF:08x})")
        self._console = console.value
        try:
            self._process = self._start(argv, cwd, env)
        except OSError:
            # (Read first: closing a pseudoconsole waits for its screen to be read.)
            threading.Thread(target=_drain, args=(self.shown,), daemon=True).start()
            k.ClosePseudoConsole(self._console)
            os.close(self.typed)
            raise
        threading.Thread(target=self._ended, daemon=True).start()

    # Returns: The handle of ``argv`` started on the pseudoconsole.
    def _start(self, argv: list[str], cwd: str, env: dict[str, str]) -> int:
        k, size = self._api, ctypes.c_size_t()
        k.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        if not k.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            # PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE: its value is the handle itself.
            if not k.UpdateProcThreadAttribute(attributes, 0, 0x00020016, self._console,
                                               ctypes.sizeof(ctypes.c_void_p), None, None):
                raise ctypes.WinError(ctypes.get_last_error())
            start, made = _StartupInfo(), _ProcessInfo()
            start.cb = ctypes.sizeof(start)
            # STARTF_USESTDHANDLES with none given: this process's own pipes never become the
            # program's output in place of the console.
            start.dwFlags = 0x100
            start.lpAttributeList = ctypes.addressof(attributes)
            block = ctypes.create_unicode_buffer("".join(
                f"{name}={value}\0" for name, value in sorted(env.items(),
                                                              key=lambda kv: kv[0].upper())) + "\0")
            # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
            if not k.CreateProcessW(None, ctypes.create_unicode_buffer(
                    subprocess.list2cmdline(argv)), None, None, False, 0x00080400, block,
                    cwd, ctypes.byref(start), ctypes.byref(made)):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            k.DeleteProcThreadAttributeList(attributes)
        k.CloseHandle(made.hThread)
        self.pid = int(made.dwProcessId)
        return made.hProcess

    # Waits for the program, then ends its terminal, which ends ``shown`` after what it printed
    # last.
    def _ended(self) -> None:
        self.wait()
        self._api.ClosePseudoConsole(self._console)

    # Returns: The program's status, once it has ended.
    # Errors: subprocess.TimeoutExpired when it has not after ``timeout`` seconds.
    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            ms = 0xFFFFFFFF if timeout is None else int(timeout * 1000)
            if self._api.WaitForSingleObject(self._process, ms) == 0x102:
                raise subprocess.TimeoutExpired("a program on a terminal", timeout)
            code = ctypes.c_ulong()
            self._api.GetExitCodeProcess(self._process, ctypes.byref(code))
            self.returncode = code.value
        return self.returncode

    # Ends the program at once.
    def kill(self) -> None:
        if self.returncode is None:
            self._api.TerminateProcess(self._process, 1)


# Reads ``source`` until it ends, then closes it.
def _drain(source: int) -> None:
    try:
        while os.read(source, 4096):
            pass
    except OSError:
        pass
    os.close(source)


# Passes everything read from ``source`` on to ``target``, until either ends.
def _pass(source: int, target: int) -> None:
    try:
        while data := os.read(source, 4096):
            while data:
                data = data[os.write(target, data):]
    except OSError:
        pass


# What a pseudoconsole sends, as the text a person would read on its screen: a move to another
# row is a new line, a move along the row is spaces, and every other control sequence is left
# out. Fed as it comes: a character or a sequence cut in two waits for its other part.
class Words:
    def __init__(self):
        self._decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        self._kept = ""
        self._row = 1

    # Returns: The text of ``data``, the next bytes of it.
    def take(self, data: bytes) -> str:
        text = self._kept + self._decode(data)
        cut = text.rfind("\x1b")
        self._kept = ""
        if cut >= 0 and not _CONTROL.match(text, cut) and len(text) - cut < 4096:
            text, self._kept = text[:cut], text[cut:]
        out, at = [], 0
        for m in _CONTROL.finditer(text):
            out += [self._plain(text[at:m.start()]), self._moved(m.group(1) or "", m.group(2))]
            at = m.end()
        return "".join([*out, self._plain(text[at:])])

    # Returns: ``text`` as it is, its new lines counted.
    def _plain(self, text: str) -> str:
        self._row = min(ROWS, self._row + text.count("\n"))
        return text

    # Returns: What a control sequence ending in ``letter`` with ``given`` shows as.
    def _moved(self, given: str, letter: str | None) -> str:
        numbers = [int(n) if n.isdigit() else 1 for n in given.split(";")]
        if letter == "C":
            return " " * min(numbers[0], COLUMNS)
        if letter == "H" and numbers[0] != self._row:
            self._row = numbers[0]
            return "\n"
        return ""


# Runs ``argv`` on this process's console with its echo turned off.
# Returns: Its status; 65, saying why, when the echo could not be turned off.
def main(argv: list[str]) -> int:
    api = _kernel32()
    keys = api.GetStdHandle(STD_INPUT_HANDLE & 0xFFFFFFFF)
    mode = ctypes.c_ulong()
    if not api.GetConsoleMode(keys, ctypes.byref(mode)) or \
            not api.SetConsoleMode(keys, mode.value & ~ENABLE_ECHO_INPUT):
        print("Haskap could not make its terminal private; nothing was run.", file=sys.stderr)
        return 65
    return subprocess.call(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
