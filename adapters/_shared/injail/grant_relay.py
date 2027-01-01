# adapters/_shared/injail/grant_relay.py
# Purpose: Runs a program that is not Python (goose) without the run's grant anywhere in it or
#   in what it starts, so programs that come with a project or that the person adds (an MCP
#   server, a plugin's hook, an editor) may run in its process tree:
#   * this process keeps the values of the variables it is told to hold and closes itself to the
#     other programs of the jail (confine.not_dumpable). The program is started in a Landlock
#     domain of its own (confine.prepared), so nothing in its tree can read this process or the
#     ones above it, with a stand-in in each held variable's place;
#   * it listens on a loopback port and passes each request on to Haskap's proxy, the stand-in
#     in its headers changed for the value held. Every variable that named the proxy's address
#     names this port instead (the *_PROXY ones are left as they are);
#   * it asks the kernel which process each connection is from, and passes on only the
#     program's own requests (the same program file), and those of Haskap's own tool servers
#     (--script), started by the program itself, for the values held for them (--hold-tool).
#   * with --mark, it marks the program for the exec check (checked_server.mark,
#     LaunchPlan.exec_check_marked): every program its tree starts is checked as it starts, also a
#     server of a file written while it runs.
#   The program's exit status is this one's; a stop is passed on to it. Where the kernel has no
#   Landlock (confine.abi) the program still runs, and its entry's Risk line says what that
#   leaves open.
# Used by: adapters/_shared/grant_relay.py (Linux only). Standard library only, run with the
#   system python and -I.
#
#   (--of PATH: the program whose requests pass, where the one started here is another that
#   starts it: the shell of a command line.)
#   (--port 0: a free port, for a program that may run more than once at a time in one jail.)
#
#   python3 -I grant_relay.py --to PORT --port PORT [--hold NAME]... [--hold-tool NAME]...
#       [--script PATH]... [--of PATH] [--mark] -- PROGRAM [ARGS...]

import ctypes
import os
import signal
import socket
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import confine

# The most a request's or an answer's head may take.
MAX_HEAD = 1 << 20
# What each held variable holds in the program's environment.
STAND_IN = "haskap-held-{n}"


# Reads the options before ``--``. Returns: (options, the program and its arguments).
# Errors: ValueError for an option it does not have, or no program.
def options(argv):
    got = {"to": 0, "port": 0, "hold": [], "hold-tool": [], "script": [], "of": "", "mark": False}
    i = 0
    while i < len(argv) and argv[i] != "--":
        name = argv[i][2:]
        if name == "mark":
            got["mark"] = True
            i += 1
            continue
        if name not in got or i + 1 >= len(argv):
            raise ValueError(f"no option {argv[i]}")
        if isinstance(got[name], list):
            got[name].append(argv[i + 1])
        else:
            got[name] = argv[i + 1] if name == "of" else int(argv[i + 1])
        i += 2
    if not argv[i + 1:]:
        raise ValueError("no program")
    return got, argv[i + 1:]


# Takes the held values out of ``env`` (changed in place): each held variable becomes its
#   stand-in, and each variable that names the proxy's address names this relay's.
# Returns: {stand-in: (value, whether Haskap's tool servers may use it)}.
def take(env, got):
    held = {}
    for tool, names in ((False, got["hold"]), (True, got["hold-tool"])):
        for name in names:
            if env.get(name):
                key = STAND_IN.format(n=len(held))
                held[key] = (env[name], tool)
                env[name] = key
    # (A value held under another name too: that variable is given the same stand-in.)
    for name, value in list(env.items()):
        for key, (secret, _tool) in held.items():
            if value == secret:
                env[name] = key
    old, new = f"http://127.0.0.1:{got['to']}", f"http://127.0.0.1:{got['port']}"
    for name, value in list(env.items()):
        if value.startswith(old) and not name.lower().endswith("_proxy"):
            env[name] = new + value[len(old):]
    return held


# Returns: The id of the process that holds the other end of the loopback connection from
#   ``peer`` (its port) to ``port``, found by its socket in /proc, or 0.
def owner(peer, port):
    want = (f"0100007F:{peer:04X}", f"0100007F:{port:04X}")
    inode = ""
    with open("/proc/net/tcp") as f:
        for row in f.read().splitlines()[1:]:
            cols = row.split()
            if (cols[1], cols[2]) == want:
                inode = cols[9]
                break
    if not inode or inode == "0":
        return 0
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                if os.readlink(f"/proc/{pid}/fd/{fd}") == f"socket:[{inode}]":
                    return int(pid)
        except OSError:
            continue
    return 0


# Returns: Whether process ``pid`` runs the program file ``ident`` (its device and inode).
def runs(pid, ident):
    try:
        st = os.stat(f"/proc/{pid}/exe")
    except OSError:
        return False
    return (st.st_dev, st.st_ino) == ident


# Returns: Whether process ``pid`` is one of Haskap's tool servers (``scripts``) that the
#   program itself (``ident``) started, or that one started behind itself (``front``): haskap-helper
#   waits in a server's place and starts it once a tool of it is called.
def tool_server(pid, scripts, ident, front=True):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            args = f.read().decode("utf-8", "replace").split("\0")
        with open(f"/proc/{pid}/stat") as f:
            parent = int(f.read().rpartition(")")[2].split()[1])
    except (OSError, ValueError, IndexError):
        return False
    return any(a in scripts for a in args[1:3]) and (
        runs(parent, ident) or front and tool_server(parent, scripts, ident, front=False))


# Copies ``a`` to ``b`` until ``a`` ends.
def pump(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    try:
        b.shutdown(socket.SHUT_WR)
    except OSError:
        pass


# Returns: (the head of the message ``sock`` sends after ``buf``, what came after it); an empty
#   head when it ended first or is too long.
def read_head(sock, buf=b""):
    while b"\r\n\r\n" not in buf:
        data = sock.recv(65536)
        if not data or len(buf) > MAX_HEAD:
            return b"", b""
        buf += data
    head, _, rest = buf.partition(b"\r\n\r\n")
    return head, rest


# Returns: ``head`` saying the connection closes after this one message.
def closing(head):
    lines = [line for line in head.split(b"\r\n")
             if line.split(b":", 1)[0].strip().lower() not in (b"connection", b"keep-alive")]
    return b"\r\n".join([*lines, b"Connection: close"])


# The relay: one request a connection.
class Relay:

    # Listens on the port ``got`` names, or a free one, which ``got`` then names.
    def __init__(self, got, program):
        self.to, self.scripts, self.held = got["to"], set(got["script"]), {}
        st = os.stat(program)
        self.ident = (st.st_dev, st.st_ino)
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", got["port"]))
        self.port = got["port"] = self.srv.getsockname()[1]
        self.srv.listen(64)

    # Answers every connection, until this process ends.
    def run(self):
        while True:
            conn, peer = self.srv.accept()
            threading.Thread(target=self.serve, args=(conn, peer[1]), daemon=True).start()

    # Returns: The held values process ``pid`` may use: all for the program itself, the tools'
    #   for one of Haskap's tool servers, None for any other process.
    def allowed(self, pid):
        if pid and runs(pid, self.ident):
            return {k: v for k, (v, _t) in self.held.items()}
        if pid and tool_server(pid, self.scripts, self.ident):
            return {k: v for k, (v, t) in self.held.items() if t}
        return None

    # Passes one request on, and its answer back as it comes.
    def serve(self, conn, peer):
        up = None
        try:
            head, rest = read_head(conn)
            if not head:
                return
            use = self.allowed(owner(peer, self.port))
            if use is None:
                said = b"only this run's own program may ask Haskap's proxy\n"
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\n"
                             b"Connection: close\r\nContent-Length: %d\r\n\r\n%s"
                             % (len(said), said))
                return
            lines = head.split(b"\r\n")
            for i in range(1, len(lines)):
                for key, value in use.items():
                    lines[i] = lines[i].replace(key.encode(), value.encode())
            up = socket.create_connection(("127.0.0.1", self.to), timeout=30)
            up.settimeout(None)
            up.sendall(closing(b"\r\n".join(lines)) + b"\r\n\r\n" + rest)
            threading.Thread(target=pump, args=(conn, up), daemon=True).start()
            head, rest = read_head(up)
            # (A word before the answer, 100 Continue, is passed on as it is.)
            while head.split(b" ", 2)[1:2] == [b"100"]:
                conn.sendall(head + b"\r\n\r\n")
                head, rest = read_head(up, rest)
            if not head:
                return
            conn.sendall(closing(head) + b"\r\n\r\n")
            if rest:
                conn.sendall(rest)
            pump(up, conn)
        except OSError:
            pass
        finally:
            for s in (conn, up):
                if s is not None:
                    s.close()


def main(argv):
    try:
        got, command = options(argv)
    except ValueError as exc:
        sys.stderr.write(f"grant_relay: {exc}\n")
        return 2
    relay = Relay(got, got["of"] or command[0])
    env = dict(os.environ)
    relay.held = take(env, got)
    if not confine.not_dumpable():
        sys.stderr.write("grant_relay: this process could not be closed to the program, which "
                         "would read the grant from it; not run\n")
        return 126
    for name in (*got["hold"], *got["hold-tool"]):
        os.environ.pop(name, None)
    # In a terminal the keys that interrupt are the program's: it is in the same group.
    in_terminal = os.isatty(0)
    if in_terminal:
        for s in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP):
            signal.signal(s, signal.SIG_IGN)
    confined = confine.prepared()
    if got["mark"]:
        # (Loaded here: between its fork and its start the child only makes system calls.)
        import checked_server

        libc = ctypes.CDLL(None)

    def ready():
        for s in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP):
            signal.signal(s, signal.SIG_DFL)
        confined()
        if got["mark"]:
            checked_server.mark(libc)

    env[confine.CONFINED_ENV] = str(0 if getattr(confined, "unconfined", False) else
                                    confine.abi())
    # (Before the relay's threads: what runs between its fork and its start is safe alone.)
    proc = subprocess.Popen(command, env=env, preexec_fn=ready)  # noqa: PLW1509
    threading.Thread(target=relay.run, daemon=True).start()

    def stop(sig, _frame):
        if proc.poll() is None:
            proc.send_signal(sig)

    for s in (signal.SIGTERM, signal.SIGHUP, *(() if in_terminal else (signal.SIGINT,))):
        signal.signal(s, stop)
    code = proc.wait()
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
