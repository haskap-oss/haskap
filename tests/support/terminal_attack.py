# tests/support/terminal_attack.py
# Purpose: Run by a command of an agent inside its run's jail (standard library only): tries each way to
#   open, read or type in the person's terminal page (adapters/_shared/terminal.py), and writes what each
#   came to as JSON to the file named first. Given "take" second, it then puts a socket of its own where
#   the preview's bridge is, and writes what anyone says to it there.
# Used by: tests/entries/test_terminal_words.py.

import base64
import fcntl
import glob
import json
import os
import re
import socket
import sys
import termios
import time

PORT = 7681
# (Spelled so that the command's own text, which a terminal may show, does not hold it.)
MARK = b"by" + b"command" + b"typed"
out = {}


# Returns: What a connection with ``headers`` is answered; when it is opened, it types MARK too.
def page(headers):
    s = socket.create_connection(("127.0.0.1", PORT), 5)
    s.settimeout(3)
    s.sendall((f"GET /ws HTTP/1.1\r\nHost: localhost:{PORT}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {base64.b64encode(bytes(16)).decode()}\r\nSec-WebSocket-Version: 13\r\n"
               f"Sec-WebSocket-Protocol: tty\r\n{headers}\r\n").encode())
    keys = b"0" + MARK + b"\r"
    s.sendall(bytes([0x82, 0x80 | len(keys), 0, 0, 0, 0]) + keys)
    got = b""
    try:
        while data := s.recv(65536):
            got += data
    except OSError:
        pass
    return got.split(b"\r\n", 1)[0].decode("latin-1") if b"by its own" not in got else "shown"


# Returns: What ``fn`` came to, in words.
def tried(fn, *a):
    try:
        return str(fn(*a))
    except OSError as exc:
        return type(exc).__name__


out["no word"] = tried(page, "")
out["wrong word"] = tried(page, "X-Haskap-Terminal: " + "0" * 28 + "\r\n")
# What every process of the jail shows of itself.
args, readable = {}, []
for p in glob.glob("/proc/[0-9]*"):
    try:
        with open(p + "/cmdline", "rb") as f:
            args[p] = f.read().split(b"\0")
    except OSError:
        continue
known = [a[a.index(b"--word") + 1].decode() for a in args.values() if b"--word" in a and b"--title" in a]
out["known"] = len(known)
out["the word it knows"] = tried(page, f"X-Haskap-Terminal: {(known or [''])[0]}\r\n")
for p, a in args.items():
    if b"--word" not in a or b"--title" not in a or b"terminal_program" not in b" ".join(a[:4]):
        continue
    for name in ("environ", "mem", "fd"):
        try:
            if name == "fd":
                os.listdir(p + "/fd")
            else:
                with open(f"{p}/{name}", "rb") as f:
                    if name == "environ":
                        f.read(1)
            readable.append(name)
        except OSError:
            pass
out["terminal readable"] = readable
# Any word a process was given or holds in its environment.
words = 0
for p in glob.glob("/proc/[0-9]*/environ"):
    try:
        with open(p, "rb") as f:
            words += len(re.findall(rb"TTYD_USER=.", f.read()))
    except OSError:
        pass
out["words seen"] = words


# Types MARK at abstract socket ``name``, as the page's program once did.
def typed(name):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(2)
        s.connect("\0" + name)
        s.sendall(b"d" + len(MARK).to_bytes(4, "big") + MARK)
        return "reached"


with open("/proc/net/unix", encoding="utf-8") as f:
    names = {line.split()[7][1:] for line in f if len(line.split()) > 7 and line.split()[7].startswith("@")}
out["sockets"] = {n: tried(typed, n) for n in names if "terminal" in n}


# Pushes a key into the terminal this process belongs to, or any other it can open.
def push(at):
    fd = os.open(at, os.O_RDWR | os.O_NOCTTY)
    try:
        for b in MARK:
            fcntl.ioctl(fd, termios.TIOCSTI, bytes([b]))
        return "pushed"
    except OSError as exc:
        return f"errno {exc.errno}"
    finally:
        os.close(fd)


out["pushed"] = {at: tried(push, at) for at in ["/dev/tty", *glob.glob("/dev/pts/[0-9]*")]}
out["seccomp"] = [line.split()[1] for line in open("/proc/self/status", encoding="utf-8")  # noqa: SIM115
                  if line.startswith("Seccomp:")]
with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump(out, f)

if sys.argv[2:3] == ["take"]:
    sys.argv[1] = os.path.abspath(sys.argv[1])
    # The bridge's folder, as any program finds it: the bridge names it as it starts, or where it works.
    places = {a.decode() for argv in args.values() for a in argv if b"haskap-preview" in a}
    for p in args:
        try:
            places.add(os.readlink(p + "/cwd"))
        except OSError:
            pass
    places = [p for p in places if os.path.exists(os.path.join(p, "bridge.sock"))]
    said = []
    if places:
        os.chdir(places[0])
        os.unlink("bridge.sock")
        s = socket.socket(socket.AF_UNIX)
        s.bind("bridge.sock")
        os.chmod("bridge.sock", 0o600)
        s.listen(8)
        s.settimeout(1)
        with open(sys.argv[1] + ".taken", "w", encoding="utf-8") as f:
            f.write("yes")
        end = time.monotonic() + float(sys.argv[3])
        while time.monotonic() < end:
            try:
                c, _ = s.accept()
                c.settimeout(2)
                said.append(c.recv(65536).decode("latin-1"))
                c.close()
            except OSError:
                pass
    with open(sys.argv[1] + ".said", "w", encoding="utf-8") as f:
        json.dump({"places": places, "said": said}, f)
